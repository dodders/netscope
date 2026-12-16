"""Qt UI: tray icon + main window (Overview / Processes / Wi-Fi / System / Temperature)."""
from __future__ import annotations

import math
import os
from collections import defaultdict
from typing import Optional, Sequence

from PySide6.QtCore import QPointF, QRectF, QSettings, Qt, QTimer
from PySide6.QtGui import (QAction, QColor, QFont, QIcon, QPainter, QPainterPath,
                           QPen, QPixmap)
from PySide6.QtWidgets import (QApplication, QComboBox, QFrame, QGridLayout, QHBoxLayout,
                               QHeaderView, QLabel, QMainWindow, QMenu, QSystemTrayIcon,
                               QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout,
                               QWidget)

from .monitor import (Monitor, State, band_of, fmt_bytes, fmt_rate, list_interfaces,
                      signal_quality, is_wireless)
from .procnet import UNKNOWN, ProcessTraffic
from .sensors import Sensors
from .sysstat import SysStats
from .theme import THEMES, apply_theme, load_theme, save_theme

DOWN = QColor("#2a9d8f")
UP = QColor("#e76f51")
LAT = QColor("#6c8ebf")
CPU = QColor("#8e6cbf")
MEM = QColor("#d4a017")
SWAP = QColor("#c0392b")
TEMP = QColor("#e9724c")
FAN = QColor("#3a86c8")


# --------------------------------------------------------------------------- widgets
class Graph(QWidget):
    """Tiny dependency-free line/area chart with auto-scaling."""

    def __init__(self, series: Sequence[tuple[str, QColor]], fmt, min_max=1.0, parent=None, fixed_max=None):
        super().__init__(parent)
        self.series = list(series)
        self.fmt = fmt
        self.min_max = min_max
        self.fixed_max = fixed_max
        self.data: list[Sequence[Optional[float]]] = [[] for _ in series]
        self.setMinimumHeight(130)

    def set_data(self, *data) -> None:
        self.data = list(data)
        self.update()

    @staticmethod
    def _nice(v: float) -> float:
        e = 10 ** math.floor(math.log10(v))
        for m in (1, 2, 5, 10):
            if v <= m * e:
                return m * e
        return 10 * e

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        pal = self.palette()
        fg = pal.color(pal.ColorRole.WindowText)
        grid = QColor(fg)
        grid.setAlpha(40)
        left, top, right, bottom = 62, 8, 8, 20
        r = QRectF(left, top, self.width() - left - right, self.height() - top - bottom)
        vmax = max([self.min_max] + [v for s in self.data for v in s if v is not None])
        vmax = self.fixed_max or self._nice(vmax * 1.1)

        p.setFont(QFont(self.font().family(), 8))
        for i in range(5):
            y = r.bottom() - r.height() * i / 4
            p.setPen(QPen(grid, 1))
            p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
            p.setPen(fg)
            p.drawText(QRectF(0, y - 8, left - 6, 16), Qt.AlignRight | Qt.AlignVCenter,
                       self.fmt(vmax * i / 4))
        p.setPen(fg)
        p.drawText(QRectF(r.left(), r.bottom() + 3, 80, 14), Qt.AlignLeft, "60 s ago")
        p.drawText(QRectF(r.right() - 40, r.bottom() + 3, 40, 14), Qt.AlignRight, "now")

        n = 60  # points shown
        for (name, color), series in zip(self.series, self.data):
            pts = list(series)[-n:]
            if len(pts) < 2:
                continue
            step = r.width() / (n - 1)
            x0 = r.right() - step * (len(pts) - 1)
            path = QPainterPath()
            started = False
            last_x = x0
            for i, v in enumerate(pts):
                if v is None:  # gap (e.g. dropped ping)
                    started = False
                    continue
                x = x0 + i * step
                y = r.bottom() - r.height() * min(v / vmax, 1.0)
                if not started:
                    path.moveTo(x, y)
                    started = True
                else:
                    path.lineTo(x, y)
                last_x = x
            p.setPen(QPen(color, 2))
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)
            if name != "Latency":
                fill = QPainterPath(path)
                fill.lineTo(last_x, r.bottom())
                fill.lineTo(x0, r.bottom())
                c = QColor(color)
                c.setAlpha(45)
                p.setPen(Qt.NoPen)
                p.setBrush(c)
                p.drawPath(fill)


class Card(QFrame):
    def __init__(self, title: str):
        super().__init__()
        self.setFrameShape(QFrame.StyledPanel)
        lay = QVBoxLayout(self)
        lay.setSpacing(2)
        t = QLabel(title)
        t.setStyleSheet("color: gray; font-size: 11px;")
        self.value = QLabel("—")
        f = self.value.font()
        f.setPointSize(f.pointSize() + 5)
        f.setBold(True)
        self.value.setFont(f)
        self.sub = QLabel("")
        self.sub.setStyleSheet("color: gray; font-size: 11px;")
        for w in (t, self.value, self.sub):
            lay.addWidget(w)

    def set(self, value: str, sub: str = "", color: Optional[str] = None) -> None:
        self.value.setText(value)
        self.sub.setText(sub)
        self.value.setStyleSheet(f"color: {color};" if color else "")


class NumItem(QTableWidgetItem):
    """Table item that sorts numerically but displays text."""

    def __init__(self, text: str, key: float):
        super().__init__(text)
        self.key = key
        self.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)

    def __lt__(self, other):
        return self.key < getattr(other, "key", 0)


# --------------------------------------------------------------------------- main window
class MainWindow(QMainWindow):
    def __init__(self, monitor: Monitor, traffic: ProcessTraffic, have_tray: bool):
        super().__init__()
        self._settings = QSettings("netscope", "netscope")
        self._geometry = self._settings.value("geometry")  # None on first run
        self.mon, self.traffic, self.have_tray = monitor, traffic, have_tray
        self.setWindowTitle("NetScope")
        self.resize(900, 640)

        root = QWidget()
        self.setCentralWidget(root)
        v = QVBoxLayout(root)

        top = QHBoxLayout()
        top.addWidget(QLabel("Interface:"))
        self.iface_box = QComboBox()
        self.iface_box.currentTextChanged.connect(self._iface_changed)
        top.addWidget(self.iface_box)
        self.status = QLabel("")
        self.status.setStyleSheet("color: gray;")
        top.addWidget(self.status, 1)
        top.addWidget(QLabel("Theme:"))
        self.theme_box = QComboBox()
        self.theme_box.addItems(THEMES)
        self.theme_box.setCurrentText(load_theme())
        self.theme_box.currentTextChanged.connect(self._theme_changed)
        top.addWidget(self.theme_box)
        v.addLayout(top)

        tabs = QTabWidget()
        v.addWidget(tabs)
        tabs.addTab(self._build_overview(), "Overview")
        tabs.addTab(self._build_processes(), "Processes")
        tabs.addTab(self._build_wifi(), "Wi-Fi")
        tabs.addTab(self._build_system(), "System")
        tabs.addTab(self._build_temperature(), "Temperature")
        self._fill_ifaces()

    # ---- tabs
    def _build_overview(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        grid = QGridLayout()
        self.c_down, self.c_up = Card("Download"), Card("Upload")
        self.c_lat, self.c_jit, self.c_loss = Card("Internet latency"), Card("Jitter"), Card("Packet loss")
        self.c_gw, self.c_link = Card("Router latency"), Card("Wi-Fi link")
        cards = [self.c_down, self.c_up, self.c_lat, self.c_jit, self.c_loss, self.c_gw]
        for i, c in enumerate(cards):
            grid.addWidget(c, i // 3, i % 3)
        v.addLayout(grid)
        v.addWidget(self.c_link)

        lbl = QLabel("Throughput  (<span style='color:#2a9d8f'>■</span> down  "
                     "<span style='color:#e76f51'>■</span> up)")
        v.addWidget(lbl)
        self.g_tp = Graph([("Down", DOWN), ("Up", UP)], fmt_rate, min_max=10_000)
        v.addWidget(self.g_tp, 1)
        v.addWidget(QLabel("Latency to 1.1.1.1"))
        self.g_lat = Graph([("Latency", LAT)], lambda x: f"{x:.0f} ms", min_max=50)
        v.addWidget(self.g_lat, 1)
        return w

    def _build_processes(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        self.proc_note = QLabel("")
        self.proc_note.setWordWrap(True)
        self.proc_note.setVisible(False)
        v.addWidget(self.proc_note)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["Process", "PIDs", "Down", "Up", "Session ↓", "Session ↑"])
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.verticalHeader().setVisible(False)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(2, Qt.DescendingOrder)
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(0, QHeaderView.Stretch)
        for i in range(1, 6):
            h.setSectionResizeMode(i, QHeaderView.ResizeToContents)
        v.addWidget(self.table)
        return w

    def _build_wifi(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        self.wifi_note = QLabel("")
        self.wifi_note.setWordWrap(True)
        v.addWidget(self.wifi_note)
        v.addWidget(QLabel("Nearby networks"))
        self.scan_table = QTableWidget(0, 5)
        self.scan_table.setHorizontalHeaderLabels(["SSID", "Channel", "Signal", "Security", "Networks on channel"])
        self.scan_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.scan_table.verticalHeader().setVisible(False)
        h = self.scan_table.horizontalHeader()
        h.setSectionResizeMode(0, QHeaderView.Stretch)
        for i in range(1, 5):
            h.setSectionResizeMode(i, QHeaderView.ResizeToContents)
        v.addWidget(self.scan_table)
        return w

    def _build_system(self) -> QWidget:
        self.sys: Optional[SysStats] = None  # only exists while the tab is on screen
        w = self.system_tab = QWidget()
        v = QVBoxLayout(w)
        cards = QHBoxLayout()
        self.c_cpu, self.c_mem, self.c_swap = Card("CPU"), Card("Memory"), Card("Swap")
        for c in (self.c_cpu, self.c_mem, self.c_swap):
            cards.addWidget(c, 1)
        v.addLayout(cards)

        pct = lambda x: f"{x:.0f} %"
        v.addWidget(QLabel("CPU (all cores)"))
        self.g_cpu = Graph([("CPU", CPU)], pct, fixed_max=100)
        v.addWidget(self.g_cpu, 1)
        v.addWidget(QLabel("Memory  (<span style='color:#d4a017'>■</span> RAM  "
                           "<span style='color:#c0392b'>■</span> swap)"))
        self.g_mem = Graph([("RAM", MEM), ("Swap", SWAP)], pct, fixed_max=100)
        v.addWidget(self.g_mem, 1)
        return w

    def _build_temperature(self) -> QWidget:
        self.sensors: Optional[Sensors] = None  # only exists while the tab is on screen
        w = self.temp_tab = QWidget()
        v = QVBoxLayout(w)
        cards = QHBoxLayout()
        self.c_temp, self.c_core, self.c_fan = Card("CPU temperature"), Card("Hottest core"), Card("Fan")
        for c in (self.c_temp, self.c_core, self.c_fan):
            cards.addWidget(c, 1)
        v.addLayout(cards)
        self.core_list = QLabel("")
        self.core_list.setStyleSheet("color: gray;")
        self.core_list.setWordWrap(True)
        v.addWidget(self.core_list)

        v.addWidget(QLabel("CPU temperature"))
        self.g_temp = Graph([("CPU", TEMP)], lambda x: f"{x:.0f} °C", fixed_max=100)
        v.addWidget(self.g_temp, 1)
        self.fan_label = QLabel("Fan speed")
        v.addWidget(self.fan_label)
        self.g_fan = Graph([("Fan", FAN)], lambda x: f"{x:.0f} rpm", min_max=1000)
        v.addWidget(self.g_fan, 1)
        self.fan_label.setVisible(False)  # shown once a fan sensor is found
        self.g_fan.setVisible(False)
        v.addStretch()
        return w

    # ---- interface selection
    def _fill_ifaces(self) -> None:
        self.iface_box.blockSignals(True)
        self.iface_box.clear()
        self.iface_box.addItems(list_interfaces())
        self.iface_box.setCurrentText(self.mon.iface)
        self.iface_box.blockSignals(False)

    def _iface_changed(self, name: str) -> None:
        if name and name != self.mon.iface:
            self.mon.set_iface(name)
            self.traffic.close()
            self.traffic = ProcessTraffic(name)
            self.table.setRowCount(0)

    def _theme_changed(self, name: str) -> None:
        apply_theme(name)
        save_theme(name)

    # ---- periodic refresh
    def refresh(self, s: State) -> None:
        self.status.setText(f"Gateway {s.gateway or '—'}   ·   session: ↓ {fmt_bytes(s.total_down)}  ↑ {fmt_bytes(s.total_up)}")
        self.c_down.set(fmt_rate(s.down), "", "#2a9d8f")
        self.c_up.set(fmt_rate(s.up), "", "#e76f51")
        self.c_lat.set(_ms(s.net_latency), "to 1.1.1.1", _lat_color(s.net_latency))
        self.c_gw.set(_ms(s.gw_latency), s.gateway or "no gateway", _lat_color(s.gw_latency, 5, 20))
        self.c_jit.set(_ms(s.jitter), "variation between pings")
        self.c_loss.set(f"{s.loss:.0f} %", "last 30 probes", "#c0392b" if s.loss > 2 else None)
        w = s.wifi
        if w and (w.ssid or w.signal is not None):
            parts = [f"{w.ssid or 'Wi-Fi'}"]
            if w.freq:
                parts.append(f"{band_of(w.freq)} ch {w.channel}")
            if w.tx_rate:
                parts.append(f"{w.tx_rate:.0f} Mbit/s tx")
            if w.rx_rate:
                parts.append(f"{w.rx_rate:.0f} Mbit/s rx")
            sig = f"{w.signal:.0f} dBm ({signal_quality(w.signal)})" if w.signal is not None else "—"
            self.c_link.set(sig, "  ·  ".join(parts))
            self.c_link.setVisible(True)
        else:
            self.c_link.setVisible(False)

        self.g_tp.set_data(self.mon.hist_down, self.mon.hist_up)
        self.g_lat.set_data(self.mon.hist_lat)
        self._refresh_processes()
        self._refresh_wifi(s)
        self._refresh_system()
        self._refresh_temperature()
        # also saved as we go, so it survives a logout or kill with the window open
        if self.isVisible() and not self.isMinimized():
            self.remember_geometry()

    def _refresh_system(self) -> None:
        if not self.system_tab.isVisible() or self.isMinimized():
            if self.sys:  # drop the history so it can't resume with a hidden gap in it
                self.sys = None
                for c in (self.c_cpu, self.c_mem, self.c_swap):
                    c.set("—")
                self.g_cpu.set_data([])
                self.g_mem.set_data([], [])
            return
        if self.sys is None:
            self.sys = SysStats()  # baseline; CPU use needs two readings
            return
        y = self.sys
        y.sample()
        self.c_cpu.set(f"{y.cpu:.0f} %", f"load {y.load[0]:.2f}  ·  {y.cores} threads", CPU.name())
        self.c_mem.set(f"{y.mem_pct:.0f} %",
                       f"{fmt_bytes(y.mem_used)} of {fmt_bytes(y.mem_total)}", MEM.name())
        if y.swap_total:
            self.c_swap.set(f"{y.swap_pct:.0f} %",
                            f"{fmt_bytes(y.swap_used)} of {fmt_bytes(y.swap_total)}")
        else:
            self.c_swap.set("—", "no swap")
        self.g_cpu.set_data(y.hist_cpu)
        self.g_mem.set_data(y.hist_mem, y.hist_swap)

    def _refresh_temperature(self) -> None:
        if not self.temp_tab.isVisible() or self.isMinimized():
            if self.sensors:  # as on the System tab, don't resume with a hidden gap
                self.sensors = None
                for c in (self.c_temp, self.c_core, self.c_fan):
                    c.set("—")
                self.core_list.setText("")
                self.g_temp.set_data([])
                self.g_fan.set_data([])
            return
        if self.sensors is None:
            self.sensors = Sensors()
        t = self.sensors
        t.sample()
        if t.cpu is None:
            self.c_temp.set("—", "no CPU sensor found")
        else:
            self.c_temp.set(f"{t.cpu:.0f} °C", "", _temp_color(t.cpu))
        if t.cores:
            label, hottest = max(t.cores, key=lambda c: c[1])
            self.c_core.set(f"{hottest:.0f} °C", label, _temp_color(hottest))
        else:
            self.c_core.set("—", "no per-core sensors")
        self.core_list.setText("   ·   ".join(f"{label}: {v:.0f} °C" for label, v in t.cores))
        if t.fans:
            self.c_fan.set(f"{max(rpm for _, rpm in t.fans)} rpm",
                           "  ·  ".join(f"{label}: {rpm}" for label, rpm in t.fans))
        else:
            self.c_fan.set("—", "not reported by this computer")
        self.fan_label.setVisible(bool(t.fans))
        self.g_fan.setVisible(bool(t.fans))
        self.g_temp.set_data(t.hist_temp)
        self.g_fan.set_data(t.hist_fan)

    def _refresh_processes(self) -> None:
        if self.traffic.error:
            msg = ("The capture helper is not set up, so per-process traffic is unavailable. "
                   "Run <code>scripts/grant-capture.sh</code> once, then restart NetScope."
                   if self.traffic.error in ("no-permission", "not-installed")
                   else f"Packet capture failed: {self.traffic.error}")
            self.proc_note.setText(msg)
            self.proc_note.setVisible(True)
            return
        self.proc_note.setVisible(False)

        agg: dict[str, dict] = defaultdict(lambda: dict(pids=set(), down=0.0, up=0.0, td=0, tu=0))
        for r in self.traffic.sample():
            a = agg[r.name]
            if r.pid != UNKNOWN:
                a["pids"].add(r.pid)
            a["down"] += r.down
            a["up"] += r.up
            a["td"] += r.total_down
            a["tu"] += r.total_up
        self._acc = getattr(self, "_acc", {})
        # keep rows for processes seen this session, even when idle
        for name, a in agg.items():
            self._acc[name] = a
        sorting = self.table.isSortingEnabled()
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(self._acc))
        for row, (name, a) in enumerate(self._acc.items()):
            self.table.setItem(row, 0, QTableWidgetItem(name))
            self.table.setItem(row, 1, NumItem(str(len(a["pids"])) if a["pids"] else "—", len(a["pids"])))
            self.table.setItem(row, 2, NumItem(fmt_rate(a["down"]), a["down"]))
            self.table.setItem(row, 3, NumItem(fmt_rate(a["up"]), a["up"]))
            self.table.setItem(row, 4, NumItem(fmt_bytes(a["td"]), a["td"]))
            self.table.setItem(row, 5, NumItem(fmt_bytes(a["tu"]), a["tu"]))
        self.table.setSortingEnabled(sorting)

    def _refresh_wifi(self, s: State) -> None:
        if not is_wireless(self.mon.iface):
            self.wifi_note.setText(f"{self.mon.iface} is not a wireless interface.")
            self.scan_table.setRowCount(0)
            return
        self.wifi_note.setText("" if s.scan else
                               "No scan results (needs NetworkManager's <code>nmcli</code>).")
        per_channel: dict[int, int] = defaultdict(int)
        for r in s.scan:
            per_channel[r.channel] += 1
        self.scan_table.setRowCount(len(s.scan))
        for i, r in enumerate(s.scan):
            vals = [("▶ " if r.in_use else "") + r.ssid, str(r.channel), f"{r.signal} %",
                    r.security, str(per_channel[r.channel])]
            for j, t in enumerate(vals):
                it = QTableWidgetItem(t)
                if r.in_use:
                    f = it.font()
                    f.setBold(True)
                    it.setFont(f)
                self.scan_table.setItem(i, j, it)

    def hideEvent(self, e):
        if not e.spontaneous():  # hidden by us, not minimized by the window manager
            self.remember_geometry()
        super().hideEvent(e)

    def remember_geometry(self) -> None:
        geometry = self.saveGeometry()
        if geometry != self._geometry:
            self._geometry = geometry
            self._settings.setValue("geometry", geometry)

    def reopen(self) -> None:
        """Show the window where it was last, including in a previous run."""
        if self._geometry is not None:
            self.restoreGeometry(self._geometry)
        self.show()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, e):
        if self.have_tray:
            e.ignore()
            self.hide()  # keep running in the tray
        else:
            e.accept()
            QApplication.quit()


def _ms(v: Optional[float]) -> str:
    return "—" if v is None else f"{v:.1f} ms"


def _temp_color(v: float) -> str:
    return "#2a9d8f" if v < 70 else ("#e9a23b" if v < 85 else "#c0392b")


def _lat_color(v: Optional[float], good: float = 40, bad: float = 120) -> Optional[str]:
    if v is None:
        return None
    return "#2a9d8f" if v < good else ("#e9a23b" if v < bad else "#c0392b")


# --------------------------------------------------------------------------- tray + app
def _frac(rate: float) -> float:
    """Map bytes/s to 0..1 on a log scale (1 B/s .. 100 MB/s)."""
    return min(math.log10(1 + rate) / 8.0, 1.0)


def make_tray_icon(down: float, up: float) -> QIcon:
    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    for x, rate, color in ((6, down, DOWN), (36, up, UP)):
        p.setBrush(QColor(255, 255, 255, 50))
        p.drawRoundedRect(x, 4, 22, 56, 5, 5)
        h = max(6, 56 * _frac(rate))
        p.setBrush(color)
        p.drawRoundedRect(QRectF(x, 60 - h, 22, h), 5, 5)
    p.end()
    return QIcon(pm)


class App:
    def __init__(self, iface: Optional[str] = None):
        # Wayland doesn't let apps position their windows, so prefer XWayland to be able
        # to reopen where we were. Falls back to Wayland if the xcb plugin can't load.
        if os.environ.get("WAYLAND_DISPLAY") and os.environ.get("DISPLAY"):
            os.environ.setdefault("QT_QPA_PLATFORM", "xcb;wayland")
        self.qapp = QApplication.instance() or QApplication([])
        self.qapp.setApplicationName("NetScope")
        self.qapp.setDesktopFileName("netscope")
        self.qapp.setQuitOnLastWindowClosed(False)
        apply_theme(load_theme())
        self.mon = Monitor(iface)
        self.traffic = ProcessTraffic(self.mon.iface)
        self.have_tray = QSystemTrayIcon.isSystemTrayAvailable()
        self.win = MainWindow(self.mon, self.traffic, self.have_tray)

        self.tray = QSystemTrayIcon(make_tray_icon(0, 0))
        menu = QMenu()
        show = QAction("Show NetScope", menu)
        show.triggered.connect(self.toggle_window)
        quit_ = QAction("Quit", menu)
        quit_.triggered.connect(self.quit)
        menu.addAction(show)
        menu.addSeparator()
        menu.addAction(quit_)
        self._menu = menu
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda r: self.toggle_window() if r == QSystemTrayIcon.Trigger else None)
        if self.have_tray:
            self.tray.show()

        self.timer = QTimer()
        self.timer.timeout.connect(self.tick)
        self.timer.start(1000)

    def tick(self) -> None:
        s = self.mon.tick()
        self.win.refresh(s)
        lat = f"{s.net_latency:.0f} ms" if s.net_latency is not None else "offline"
        self.tray.setIcon(make_tray_icon(s.down, s.up))
        self.tray.setToolTip(f"NetScope — {s.iface}\n↓ {fmt_rate(s.down)}   ↑ {fmt_rate(s.up)}\nLatency {lat}")

    def toggle_window(self) -> None:
        if self.win.isVisible():
            self.win.hide()
        else:
            self.win.reopen()

    def quit(self) -> None:
        if self.win.isVisible() and not self.win.isMinimized():
            self.win.remember_geometry()
        self.mon.stop()
        self.win.traffic.close()
        self.qapp.quit()

    def run(self, start_hidden: bool = False) -> int:
        if not (start_hidden and self.have_tray):
            self.win.reopen()
        return self.qapp.exec()
