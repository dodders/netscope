"""Per-process bandwidth accounting.

The sniffing and socket-to-process matching happen in `netscope-capture`, a small Rust
program (see helper/) which is the only part that needs extra privileges. This module
runs it and turns its cumulative byte counts into rates.
"""
from __future__ import annotations

import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

UNKNOWN = -1  # pseudo-pid for traffic we could not attribute

INSTALLED = Path("/usr/local/libexec/netscope-capture")
BUILT = Path(__file__).resolve().parent.parent / "helper/target/release/netscope-capture"


@dataclass
class ProcRate:
    pid: int
    name: str
    down: float  # bytes/s
    up: float
    total_down: int
    total_up: int


class ProcessTraffic:
    def __init__(self, iface: str, helper: Optional[Path] = None):
        self.error: Optional[str] = None
        self._proc: Optional[subprocess.Popen] = None
        self._lock = threading.Lock()
        # latest report: (arrival time, {pid: (rx, tx, name)})
        self._latest: tuple[float, dict[int, tuple[int, int, str]]] = (time.monotonic(), {})
        self._prev = self._latest
        self._rates: dict[int, tuple[float, float]] = {}
        self._closed = False

        helper = helper or (INSTALLED if INSTALLED.exists() else BUILT)
        try:
            self._proc = subprocess.Popen(
                [str(helper), iface], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace")
        except FileNotFoundError:
            self.error = "not-installed"
            return
        except PermissionError:
            self.error = "no-permission"
            return
        except OSError as e:
            self.error = str(e)
            return
        status = self._proc.stdout.readline().strip()
        if status != "ok":
            self.error = status.removeprefix("error ") or "helper exited"
            self.close()
            return
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        report: dict[int, tuple[int, int, str]] = {}
        try:
            for line in self._proc.stdout:
                if line == ".\n":
                    with self._lock:
                        self._latest = (time.monotonic(), report)
                    report = {}
                    continue
                pid, rx, tx, name = line.rstrip("\n").split("\t", 3)
                report[int(pid)] = (int(rx), int(tx), name)
        except (OSError, ValueError):
            pass
        if not self._closed:
            self.error = "helper stopped unexpectedly"

    def sample(self) -> list[ProcRate]:
        """Per-process rates from the latest report. Call ~1/s from the UI."""
        with self._lock:
            latest = self._latest
        if latest is not self._prev:
            (t0, old), (t1, new) = self._prev, latest
            dt = max(t1 - t0, 1e-3)
            self._rates = {}
            for pid, (rx, tx, _) in new.items():
                prx, ptx, _ = old.get(pid, (0, 0, ""))
                # "unknown" can shrink when bytes are re-attributed
                self._rates[pid] = (max(rx - prx, 0) / dt, max(tx - ptx, 0) / dt)
            self._prev = latest
        elif time.monotonic() - latest[0] > 3:
            self._rates = {}
        return [ProcRate(pid, name, *self._rates.get(pid, (0.0, 0.0)), rx, tx)
                for pid, (rx, tx, name) in latest[1].items()]

    def close(self) -> None:
        self._closed = True
        if not self._proc:
            return
        try:
            self._proc.stdin.close()  # the helper exits on EOF
            self._proc.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            self._proc.kill()
            self._proc.wait()
