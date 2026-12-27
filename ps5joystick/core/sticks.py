"""Stick maths (pure): optional calibration of the forwarded input + diagnostics helpers.

Calibration is OFF by default; when disabled apply_stick() returns the bytes unchanged (byte-exact).
Raw axis: 0..255, nominal centre 128 (0x80). Normalised for diagnostics: (v - 127.5) / 127.5 -> -1..1.
"""
import math
from dataclasses import dataclass
from typing import Iterable, List, Optional, Sequence, Tuple

NOMINAL_CENTER = 128
SECTORS = 32


def normalize(v: int) -> float:
    """Raw 0..255 -> -1..1 (centre at 127.5), for display/diagnostics."""
    return (v - 127.5) / 127.5


@dataclass(frozen=True)
class StickCal:
    enabled: bool = False
    center_x: int = NOMINAL_CENTER
    center_y: int = NOMINAL_CENTER
    deadzone_pct: float = 0.0     # inner deadzone, 0..50 (% of full deflection)
    range_pct: float = 100.0      # outer range: deflection (%) that already counts as full, 50..100
    radial: bool = False          # True: circular deadzone/clamp on the vector; False: per axis


def _to_unit(v: int, c: int) -> float:
    """Raw -> -1..1 relative to centre c; each side scaled so the physical end stops reach +-1."""
    d = v - c
    if d >= 0:
        return d / max(255 - c, 1)
    return d / max(c, 1)


def _from_unit(n: float) -> int:
    """-1..1 -> raw around the fixed output centre 128 (positive side 127 steps, negative 128)."""
    n = max(-1.0, min(1.0, n))
    v = NOMINAL_CENTER + (n * 127.0 if n >= 0 else n * 128.0)
    return max(0, min(255, int(round(v))))


def apply_stick(x: int, y: int, cal: StickCal) -> Tuple[int, int]:
    """Apply calibration to one stick; identity when cal.enabled is False."""
    if not cal.enabled:
        return x, y
    nx, ny = _to_unit(x, cal.center_x), _to_unit(y, cal.center_y)
    gain = 100.0 / max(cal.range_pct, 1.0)
    nx, ny = nx * gain, ny * gain
    dz = max(0.0, min(0.95, cal.deadzone_pct / 100.0))
    if cal.radial:
        r = math.hypot(nx, ny)
        if r > 1.0:
            nx, ny, r = nx / r, ny / r, 1.0
        if r <= dz:
            nx = ny = 0.0
        elif dz > 0 and r > 0:
            k = ((r - dz) / (1.0 - dz)) / r
            nx, ny = nx * k, ny * k
    else:
        def axis(n):
            n = max(-1.0, min(1.0, n))
            a = abs(n)
            if a <= dz:
                return 0.0
            return math.copysign((a - dz) / (1.0 - dz), n)
        nx, ny = axis(nx), axis(ny)
    return _from_unit(nx), _from_unit(ny)


def apply_input_report(usb_report: bytes, left: StickCal, right: StickCal) -> bytes:
    """USB input 0x01: calibrate bytes 1-4 (LX LY RX RY). Same object back if both are disabled."""
    if not (left.enabled or right.enabled) or len(usb_report) < 5:
        return usb_report
    out = bytearray(usb_report)
    out[1], out[2] = apply_stick(out[1], out[2], left)
    out[3], out[4] = apply_stick(out[3], out[4], right)
    return bytes(out)


def center_from_samples(samples: Iterable[Tuple[int, int]]) -> Optional[Tuple[int, int]]:
    """Mean raw (x, y) of the samples (stick untouched) -> new centre; None for no samples."""
    xs = ys = n = 0
    for x, y in samples:
        xs, ys, n = xs + x, ys + y, n + 1
    if not n:
        return None
    return int(round(xs / n)), int(round(ys / n))


# ---------------------------------------------------------------- diagnostics helpers
@dataclass(frozen=True)
class RestInfo:
    resting: bool
    offset_x: float       # mean - 128 (raw units)
    offset_y: float
    jitter_x: int         # peak-to-peak over the window (raw units)
    jitter_y: int
    noise_x: float        # standard deviation
    noise_y: float
    count: int


def rest_info(samples: Sequence[Tuple[int, int]], still_limit: int = 6) -> Optional[RestInfo]:
    """Centre offset / jitter of the given recent samples (x, y raw). `resting` when peak-to-peak <= still_limit."""
    n = len(samples)
    if n < 2:
        return None
    xs, ys = [s[0] for s in samples], [s[1] for s in samples]
    mx, my = sum(xs) / n, sum(ys) / n
    px, py = max(xs) - min(xs), max(ys) - min(ys)
    sx = math.sqrt(sum((v - mx) ** 2 for v in xs) / n)
    sy = math.sqrt(sum((v - my) ** 2 for v in ys) / n)
    return RestInfo(px <= still_limit and py <= still_limit, mx - NOMINAL_CENTER, my - NOMINAL_CENTER, px, py, sx, sy, n)


class CircleTest:
    """Collects the outline the stick reaches: max radius per angular sector (32), min/max per axis."""

    EDGE = 0.5  # samples below this normalised radius are ignored for the outline

    def __init__(self):
        self.reset()

    def reset(self):
        self.sector_max: List[float] = [0.0] * SECTORS
        self.min_x = self.min_y = 255
        self.max_x = self.max_y = 0

    def add(self, x: int, y: int):
        self.min_x, self.max_x = min(self.min_x, x), max(self.max_x, x)
        self.min_y, self.max_y = min(self.min_y, y), max(self.max_y, y)
        nx, ny = normalize(x), normalize(y)
        r = math.hypot(nx, ny)
        if r < self.EDGE:
            return
        s = int((math.atan2(ny, nx) % (2 * math.pi)) / (2 * math.pi) * SECTORS) % SECTORS
        if r > self.sector_max[s]:
            self.sector_max[s] = r

    @property
    def covered(self) -> int:
        return sum(1 for r in self.sector_max if r > 0)

    @property
    def avg_radius(self) -> Optional[float]:
        rs = [r for r in self.sector_max if r > 0]
        return sum(rs) / len(rs) if rs else None

    @property
    def circularity_error_pct(self) -> Optional[float]:
        """Mean |r - avg| / avg over covered sectors, in %. 0 = perfect circle. Needs >= 8 covered sectors."""
        rs = [r for r in self.sector_max if r > 0]
        if len(rs) < 8:
            return None
        avg = sum(rs) / len(rs)
        return sum(abs(r - avg) for r in rs) / len(rs) / avg * 100.0

    def outline(self) -> List[Tuple[float, float]]:
        """Points (normalised x, y) of the reached outline at sector centres (covered sectors only)."""
        pts = []
        for s, r in enumerate(self.sector_max):
            if r > 0:
                a = (s + 0.5) / SECTORS * 2 * math.pi
                pts.append((r * math.cos(a), r * math.sin(a)))
        return pts


class AxisRange:
    """Min/max reached by a 0..255 value (L2/R2 travel)."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.lo, self.hi = 255, 0

    def add(self, v: int):
        self.lo, self.hi = min(self.lo, v), max(self.hi, v)
