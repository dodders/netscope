"""CPU temperature and fan speed from /sys/class/hwmon."""
from __future__ import annotations

from collections import deque
from pathlib import Path
from typing import Optional

# hwmon drivers that report the CPU's own temperature (Intel, AMD, ARM boards)
CPU_DRIVERS = ("coretemp", "k10temp", "zenpower", "cpu_thermal")


def _read(path: Path) -> Optional[str]:
    try:
        return path.read_text().strip()
    except OSError:  # missing, or a sensor that errors when its device is asleep
        return None


def _inputs(chip: Path, kind: str) -> list[tuple[str, int]]:
    """(label, raw value) for each readable <kind>N_input of one chip, in channel order."""
    found = []
    for path in chip.glob(f"{kind}*_input"):
        n = path.name[len(kind):-len("_input")]
        raw = _read(path)
        if n.isdigit() and raw is not None:
            label = _read(chip / f"{kind}{n}_label") or f"{kind} {n}"
            found.append((int(n), label, int(raw)))
    return [(label, value) for _, label, value in sorted(found)]


class Sensors:
    def __init__(self, history: int = 60, root: str = "/sys/class/hwmon"):
        self.root = Path(root)
        self.hist_temp: deque[Optional[float]] = deque(maxlen=history)
        self.hist_fan: deque[Optional[float]] = deque(maxlen=history)
        self.cpu: Optional[float] = None  # °C, package (or the hottest reading without one)
        self.cores: list[tuple[str, float]] = []  # (label, °C)
        self.fans: list[tuple[str, int]] = []  # (label, RPM); empty if the kernel exposes none

    def sample(self) -> None:
        temps: list[tuple[str, float]] = []
        fans: list[tuple[str, int]] = []
        for chip in sorted(self.root.glob("hwmon*")):
            if _read(chip / "name") in CPU_DRIVERS:
                temps += [(label, v / 1000) for label, v in _inputs(chip, "temp")]
            fans += _inputs(chip, "fan")  # usually on a motherboard or laptop chip
        # "Package id N" on Intel, "Tctl"/"Tdie" on AMD
        whole = [v for label, v in temps if label.startswith(("Package", "Tdie", "Tctl"))]
        self.cpu = max(whole or [v for _, v in temps], default=None)
        self.cores = [(label, v) for label, v in temps if label.startswith(("Core", "Tccd"))]
        self.fans = fans
        self.hist_temp.append(self.cpu)
        self.hist_fan.append(max((rpm for _, rpm in fans), default=None))
