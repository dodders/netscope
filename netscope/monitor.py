"""Network performance monitor: throughput, latency/jitter/loss and Wi-Fi link info.

Everything here is unprivileged and uses only psutil plus common CLI tools
(`ping`, `iw`, `nmcli`) when they are present.
"""
from __future__ import annotations

import re
import shutil
import socket
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Optional

import psutil

HISTORY = 120  # seconds of history kept for the graphs


# --------------------------------------------------------------------------- helpers
def default_route() -> tuple[Optional[str], Optional[str]]:
    """Return (iface, gateway_ip) of the default IPv4 route."""
    try:
        with open("/proc/net/route") as f:
            next(f)
            for line in f:
                p = line.split()
                if p[1] == "00000000" and int(p[3], 16) & 2:
                    gw = socket.inet_ntoa(int(p[2], 16).to_bytes(4, "little"))
                    return p[0], gw
    except OSError:
        pass
    return None, None


def list_interfaces() -> list[str]:
    stats = psutil.net_if_stats()
    return [n for n, s in sorted(stats.items()) if s.isup and n != "lo"]


def is_wireless(iface: str) -> bool:
    import os
    return os.path.isdir(f"/sys/class/net/{iface}/wireless") or os.path.isdir(
        f"/sys/class/net/{iface}/phy80211"
    )


def freq_to_channel(freq: int) -> int:
    if freq == 2484:
        return 14
    if 2400 <= freq < 2500:
        return (freq - 2407) // 5
    if 5000 <= freq < 5900:
        return (freq - 5000) // 5
    if 5925 <= freq < 7200:
        return (freq - 5950) // 5
    return 0


def band_of(freq: int) -> str:
    if freq < 3000:
        return "2.4 GHz"
    if freq < 5900:
        return "5 GHz"
    return "6 GHz"


def signal_quality(dbm: Optional[float]) -> str:
    if dbm is None:
        return "—"
    if dbm >= -50:
        return "Excellent"
    if dbm >= -60:
        return "Good"
    if dbm >= -70:
        return "Fair"
    return "Poor"


def fmt_rate(bps: float) -> str:
    """Bytes/second -> human string."""
    units = ["B/s", "KB/s", "MB/s", "GB/s"]
    v = float(bps)
    for u in units:
        if v < 1000 or u == units[-1]:
            return f"{v:.0f} {u}" if u == "B/s" else f"{v:.1f} {u}"
        v /= 1000


def fmt_bytes(n: float) -> str:
    units = ["B", "KB", "MB", "GB", "TB"]
    v = float(n)
    for u in units:
        if v < 1000 or u == units[-1]:
            return f"{v:.0f} {u}" if u == "B" else f"{v:.1f} {u}"
        v /= 1000


# --------------------------------------------------------------------------- data
@dataclass
class WifiInfo:
    ssid: str = ""
    bssid: str = ""
    freq: int = 0
    signal: Optional[float] = None  # dBm
    tx_rate: Optional[float] = None  # Mbit/s
    rx_rate: Optional[float] = None

    @property
    def channel(self) -> int:
        return freq_to_channel(self.freq)


@dataclass
class ScanResult:
    ssid: str
    channel: int
    signal: int  # percent from nmcli
    security: str
    in_use: bool


@dataclass
class State:
    iface: str = ""
    gateway: Optional[str] = None
    down: float = 0.0  # bytes/s
    up: float = 0.0
    total_down: int = 0  # since app start
    total_up: int = 0
    gw_latency: Optional[float] = None  # ms
    net_latency: Optional[float] = None
    jitter: Optional[float] = None
    loss: float = 0.0  # percent
    wifi: Optional[WifiInfo] = None
    scan: list[ScanResult] = field(default_factory=list)


# --------------------------------------------------------------------------- monitor
class Monitor:
    PROBE_TARGET = "1.1.1.1"

    def __init__(self, iface: Optional[str] = None):
        self.iface = iface or default_route()[0] or (list_interfaces() or ["lo"])[0]
        self.gateway = default_route()[1]
        self.hist_down: deque[float] = deque(maxlen=HISTORY)
        self.hist_up: deque[float] = deque(maxlen=HISTORY)
        self.hist_lat: deque[Optional[float]] = deque(maxlen=HISTORY)
        self._lock = threading.Lock()
        self._state = State(iface=self.iface, gateway=self.gateway)
        self._stop = threading.Event()
        self._last: Optional[tuple[float, int, int]] = None
        self._base: Optional[tuple[int, int]] = None
        self._probe_results: deque[Optional[float]] = deque(maxlen=30)
        self._threads = [
            threading.Thread(target=self._latency_loop, daemon=True),
            threading.Thread(target=self._wifi_loop, daemon=True),
            threading.Thread(target=self._scan_loop, daemon=True),
        ]
        self.have_ping = shutil.which("ping") is not None
        for t in self._threads:
            t.start()

    # ---- public
    def set_iface(self, iface: str) -> None:
        with self._lock:
            self.iface = iface
            self._last = None
            self._base = None
            self.hist_down.clear()
            self.hist_up.clear()
            self._state.iface = iface
            self._state.wifi = None
            self._state.scan = []

    def stop(self) -> None:
        self._stop.set()

    def tick(self) -> State:
        """Sample throughput. Call about once per second from the UI timer."""
        now = time.monotonic()
        io = psutil.net_io_counters(pernic=True).get(self.iface)
        with self._lock:
            st = self._state
            self.gateway = default_route()[1]
            st.gateway = self.gateway
            if io is not None:
                rx, tx = io.bytes_recv, io.bytes_sent
                if self._base is None:
                    self._base = (rx, tx)
                if self._last is not None:
                    dt = max(now - self._last[0], 1e-3)
                    st.down = max(rx - self._last[1], 0) / dt
                    st.up = max(tx - self._last[2], 0) / dt
                self._last = (now, rx, tx)
                st.total_down = rx - self._base[0]
                st.total_up = tx - self._base[1]
            self.hist_down.append(st.down)
            self.hist_up.append(st.up)
            self.hist_lat.append(st.net_latency)
            return self.snapshot_locked()

    def snapshot(self) -> State:
        with self._lock:
            return self.snapshot_locked()

    def snapshot_locked(self) -> State:
        from copy import copy
        return copy(self._state)

    # ---- probes
    def _ping(self, host: str) -> Optional[float]:
        if self.have_ping:
            try:
                out = subprocess.run(
                    ["ping", "-n", "-c", "1", "-W", "1", host],
                    capture_output=True, text=True, timeout=3,
                ).stdout
                m = re.search(r"time[=<]([\d.]+)\s*ms", out)
                return float(m.group(1)) if m else None
            except (OSError, subprocess.SubprocessError):
                return None
        # fallback: TCP connect time (no gateway support)
        try:
            t0 = time.perf_counter()
            with socket.create_connection((host, 443), timeout=1):
                pass
            return (time.perf_counter() - t0) * 1000
        except OSError:
            return None

    def _latency_loop(self) -> None:
        recent: deque[float] = deque(maxlen=20)
        while not self._stop.is_set():
            gw = self.gateway
            gw_ms = self._ping(gw) if gw and self.have_ping else None
            net_ms = self._ping(self.PROBE_TARGET)
            self._probe_results.append(net_ms)
            if net_ms is not None:
                recent.append(net_ms)
            jitter = None
            if len(recent) >= 2:
                r = list(recent)
                jitter = sum(abs(a - b) for a, b in zip(r, r[1:])) / (len(r) - 1)
            lost = sum(1 for x in self._probe_results if x is None)
            with self._lock:
                self._state.gw_latency = gw_ms
                self._state.net_latency = net_ms
                self._state.jitter = jitter
                self._state.loss = (100.0 * lost / len(self._probe_results)
                                    if len(self._probe_results) >= 3 else 0.0)
            self._stop.wait(1.0)

    def _wifi_loop(self) -> None:
        while not self._stop.is_set():
            info = read_wifi(self.iface) if is_wireless(self.iface) else None
            with self._lock:
                self._state.wifi = info
            self._stop.wait(2.0)

    def _scan_loop(self) -> None:
        while not self._stop.is_set():
            if is_wireless(self.iface):
                res = scan_nearby()
                with self._lock:
                    self._state.scan = res
            self._stop.wait(15.0)


# --------------------------------------------------------------------------- wifi
def read_wifi(iface: str) -> Optional[WifiInfo]:
    iw = shutil.which("iw")
    if iw:
        try:
            out = subprocess.run([iw, "dev", iface, "link"], capture_output=True,
                                 text=True, timeout=3).stdout
        except (OSError, subprocess.SubprocessError):
            out = ""
        if out and "Not connected" not in out:
            w = WifiInfo()
            if m := re.search(r"Connected to ([0-9a-f:]{17})", out, re.I):
                w.bssid = m.group(1)
            if m := re.search(r"SSID: (.*)", out):
                w.ssid = m.group(1).strip()
            if m := re.search(r"freq: (\d+)", out):
                w.freq = int(m.group(1))
            if m := re.search(r"signal: (-?\d+)", out):
                w.signal = float(m.group(1))
            if m := re.search(r"tx bitrate: ([\d.]+)", out):
                w.tx_rate = float(m.group(1))
            if m := re.search(r"rx bitrate: ([\d.]+)", out):
                w.rx_rate = float(m.group(1))
            return w
    # fallback: /proc/net/wireless gives link quality + level
    try:
        with open("/proc/net/wireless") as f:
            for line in f.readlines()[2:]:
                if line.strip().startswith(iface + ":"):
                    p = line.split()
                    level = float(p[3].rstrip("."))
                    return WifiInfo(signal=level if level < 0 else level - 256)
    except (OSError, ValueError, IndexError):
        pass
    return None


def scan_nearby() -> list[ScanResult]:
    nm = shutil.which("nmcli")
    if not nm:
        return []
    try:
        out = subprocess.run(
            [nm, "-t", "-e", "yes", "-f", "IN-USE,SSID,CHAN,SIGNAL,SECURITY",
             "dev", "wifi", "list"],
            capture_output=True, text=True, timeout=10,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    res = []
    for line in out.splitlines():
        parts = re.split(r"(?<!\\):", line)
        if len(parts) < 5:
            continue
        unesc = lambda s: s.replace("\\:", ":").replace("\\\\", "\\")
        try:
            res.append(ScanResult(
                ssid=unesc(parts[1]) or "<hidden>", channel=int(parts[2] or 0),
                signal=int(parts[3] or 0), security=unesc(parts[4]) or "Open",
                in_use=parts[0].strip() == "*"))
        except ValueError:
            continue
    return sorted(res, key=lambda r: -r.signal)
