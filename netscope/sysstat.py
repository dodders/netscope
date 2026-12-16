"""CPU and memory utilisation from /proc."""
from __future__ import annotations

import os
from collections import deque


class SysStats:
    def __init__(self, history: int = 60):
        self.hist_cpu: deque[float] = deque(maxlen=history)
        self.hist_mem: deque[float] = deque(maxlen=history)
        self.hist_swap: deque[float] = deque(maxlen=history)
        self.cpu = 0.0
        self.cores = os.cpu_count() or 1
        self.load = (0.0, 0.0, 0.0)
        self.mem_used = self.mem_total = 0  # bytes
        self.swap_used = self.swap_total = 0
        self._last = self._cpu_times()

    @staticmethod
    def _cpu_times() -> tuple[int, int]:
        """(busy, total) jiffies since boot, summed over all cores."""
        with open("/proc/stat") as f:
            # user nice system idle iowait irq softirq steal; guest time is already in user
            v = [int(x) for x in f.readline().split()[1:9]]
        total = sum(v)
        return total - v[3] - v[4], total

    def sample(self) -> None:
        busy, total = self._cpu_times()
        d_total = total - self._last[1]
        if d_total > 0:
            self.cpu = max(0.0, min(100.0, 100.0 * (busy - self._last[0]) / d_total))
            self._last = busy, total
            self.hist_cpu.append(self.cpu)
        self.load = os.getloadavg()

        with open("/proc/meminfo") as f:
            m = {k: int(v.split()[0]) * 1024 for k, v in (line.split(":", 1) for line in f)}
        self.mem_total = m["MemTotal"]
        self.mem_used = self.mem_total - m["MemAvailable"]  # excludes reclaimable cache
        self.swap_total = m["SwapTotal"]
        self.swap_used = self.swap_total - m["SwapFree"]
        self.hist_mem.append(self.mem_pct)
        self.hist_swap.append(self.swap_pct)

    @property
    def mem_pct(self) -> float:
        return 100.0 * self.mem_used / self.mem_total if self.mem_total else 0.0

    @property
    def swap_pct(self) -> float:
        return 100.0 * self.swap_used / self.swap_total if self.swap_total else 0.0
