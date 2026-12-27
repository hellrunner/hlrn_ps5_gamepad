"""Procedural HD-haptic clips (3 kHz, stereo, float -1..1). Pure Python, no numpy, generated lazily and cached.

The voice coils of the DualSense answer best to 40-250 Hz, so every clip is built from short enveloped bursts,
decaying sines, pitch sweeps and filtered noise (texture, not a steady tone). Channel 0 = left grip, 1 = right.
Deterministic: each generator has its own fixed random seed.

  UI_CLIPS   - (name, label) of the 10 clips shown on the Tests page, in order
  get_clip(name) -> Clip (also the helper clips: auto_shot, click, bow_creak, bow_twang, engine_idle, engine_rev)
"""
import math
import random
from dataclasses import dataclass
from typing import Callable, Dict, List, Sequence, Tuple

RATE = 3000
MAX_SECONDS = 4.0
TWO_PI = 2.0 * math.pi


@dataclass(frozen=True)
class Clip:
    name: str
    label: str
    left: Tuple[float, ...]
    right: Tuple[float, ...]
    loop: bool = False      # seamless when repeated (helper loops for live-controlled effects)

    @property
    def duration(self) -> float:
        return len(self.left) / RATE

    def __len__(self) -> int:
        return len(self.left)


# ---------------------------------------------------------------- primitives
def _n(sec: float) -> int:
    return int(round(sec * RATE))


def _dsine(freq: float, dur: float, tau: float, f_end: float = None, attack: float = 0.0008) -> List[float]:
    """Decaying sine (optionally sweeping freq -> f_end), exp(-t/tau) envelope, tiny attack to avoid a hard step."""
    n = _n(dur)
    f_end = freq if f_end is None else f_end
    out, ph = [], 0.0
    att = max(1, _n(attack))
    for i in range(n):
        f = freq + (f_end - freq) * i / max(1, n - 1)
        ph += TWO_PI * f / RATE
        out.append(math.sin(ph) * math.exp(-i / RATE / tau) * min(1.0, (i + 1) / att))
    return out


def _lowpass(x: Sequence[float], fc: float) -> List[float]:
    a = 1.0 - math.exp(-TWO_PI * fc / RATE)
    y, out = 0.0, []
    for v in x:
        y += a * (v - y)
        out.append(y)
    return out


def _noise(rng: random.Random, n: int) -> List[float]:
    return [rng.uniform(-1.0, 1.0) for _ in range(n)]


def _noise_burst(rng: random.Random, dur: float, fc: float, tau: float) -> List[float]:
    """Low-passed noise with exponential decay (a "thud" / "tick" body)."""
    n = _n(dur)
    x = _lowpass(_noise(rng, n), fc)
    return [v * math.exp(-i / RATE / tau) * 2.5 for i, v in enumerate(x)]


def _band_noise(rng: random.Random, n: int, lo: float, hi: float) -> List[float]:
    """Band-limited noise (difference of two one-pole low-passes), roughly unit-ish amplitude."""
    x = _noise(rng, n)
    a, b = _lowpass(x, hi), _lowpass(x, lo)
    return [(p - q) * 3.0 for p, q in zip(a, b)]


def _add(dst: List[float], start: int, src: Sequence[float], gain: float = 1.0, circular: bool = False) -> None:
    n = len(dst)
    for i, v in enumerate(src):
        j = start + i
        if circular:
            j %= n
        elif j < 0 or j >= n:
            continue
        dst[j] += v * gain


def _finish(name: str, label: str, left: List[float], right: List[float], peak: float = 0.95,
            loop: bool = False, fade_out: float = 0.006) -> Clip:
    """Normalise both channels together to `peak`, fade the end (not for loops), clip to +-1."""
    m = max(max((abs(v) for v in left), default=0.0), max((abs(v) for v in right), default=0.0)) or 1.0
    k = peak / m
    n = len(left)
    f = 0 if loop else min(n, _n(fade_out))

    def conv(ch):
        out = []
        for i, v in enumerate(ch):
            v *= k
            if f and i >= n - f:
                v *= (n - 1 - i) / f
            out.append(max(-1.0, min(1.0, v)))
        return tuple(out)
    clip = Clip(name, label, conv(left), conv(right), loop)
    assert 0 < clip.duration <= MAX_SECONDS, (name, clip.duration)
    return clip


def _both(name: str, label: str, mono: List[float], **kw) -> Clip:
    return _finish(name, label, list(mono), list(mono), **kw)


# ---------------------------------------------------------------- clips
def _steps() -> Clip:
    """Six heavy footsteps (heel + toe slap), alternating left / right grip."""
    rng = random.Random(11)
    n = _n(3.2)
    L, R = [0.0] * n, [0.0] * n
    for k in range(6):
        t0 = _n(0.12 + 0.5 * k)
        amp = rng.uniform(0.8, 1.0)
        m = [0.0] * n
        _add(m, t0, _dsine(68 + rng.uniform(-7, 7), 0.16, 0.045, 46), amp)           # heel thump
        _add(m, t0, _dsine(125, 0.06, 0.018), 0.5 * amp)
        _add(m, t0, _noise_burst(rng, 0.03, 170, 0.008), 0.45 * amp)                   # scuff
        _add(m, t0 + _n(0.13), _dsine(92 + rng.uniform(-8, 8), 0.07, 0.022), 0.33 * amp)   # toe slap
        main, other = (L, R) if k % 2 == 0 else (R, L)
        _add(main, 0, m)
        _add(other, 0, m, 0.18)
    return _finish("steps", "Шаги", L, R, 0.9)


def _rain() -> Clip:
    """Droplets on an umbrella: random tiny taps (3-12 ms, 170-260 Hz), random amplitude and side, faint patter."""
    rng = random.Random(5)
    n = _n(3.9)
    L, R = [0.0] * n, [0.0] * n
    t = 0.05
    while t < 3.8:
        t += min(0.25, rng.expovariate(24.0)) + 0.004
        dur = rng.uniform(0.004, 0.012)
        f = rng.uniform(170, 260)
        amp = 0.1 + 0.8 * rng.random() ** 2.6
        tap = _dsine(f, dur, dur / 3.0, f * 0.8)
        p = rng.random() * math.pi / 2
        _add(L, _n(t), tap, amp * math.cos(p))
        _add(R, _n(t), tap, amp * math.sin(p))
    bed = _band_noise(rng, n, 110, 230)
    for i in range(n):
        wob = 0.6 + 0.4 * math.sin(TWO_PI * 1.7 * i / RATE)
        L[i] += 0.05 * bed[i] * wob
        R[i] += 0.05 * bed[(i + 700) % n] * (1.2 - wob)
    return _finish("rain", "Дождь по зонту", L, R, 0.85)


def _heartbeat() -> Clip:
    """Three lub-dub beats, 1 s apart: a deep thump and a softer, shorter one 0.3 s later."""
    n = _n(3.0)
    m = [0.0] * n
    for b in range(3):
        t0 = _n(0.1 + 1.0 * b)
        _add(m, t0, _dsine(62, 0.16, 0.05, 40), 1.0)
        _add(m, t0, _dsine(98, 0.05, 0.014), 0.35)
        t1 = t0 + _n(0.30)
        _add(m, t1, _dsine(76, 0.11, 0.035, 50), 0.62)
        _add(m, t1, _dsine(110, 0.04, 0.012), 0.2)
    return _both("heartbeat", "Сердцебиение", m, peak=0.95)


def _rolling_ball() -> Clip:
    """A ball rolling from the left grip to the right: rumbling band noise, turning-rate wobble, little bumps."""
    rng = random.Random(23)
    dur = 3.9
    n = _n(dur)
    rum = _band_noise(rng, n, 55, 170)
    mono = [0.0] * n
    for i in range(n):
        t = i / RATE
        p = t / dur
        rot = 1.0 + 0.55 * math.sin(TWO_PI * (8.0 + 3.0 * p) * t) + 0.25 * math.sin(TWO_PI * 3.7 * t + 1.3)
        mono[i] = rum[i] * max(0.15, rot) * 0.5 + 0.22 * math.sin(TWO_PI * 46 * t) * (0.7 + 0.3 * math.sin(TWO_PI * 0.9 * t))
    t = 0.2
    while t < dur - 0.2:
        t += rng.uniform(0.15, 0.45)
        _add(mono, _n(t), _dsine(rng.uniform(85, 130), 0.05, 0.015), rng.uniform(0.25, 0.55))
    L, R = [0.0] * n, [0.0] * n
    edge = _n(0.25)
    for i in range(n):
        env = min(1.0, i / edge, (n - 1 - i) / edge)
        th = math.pi / 2 * i / (n - 1)
        L[i] = mono[i] * env * math.cos(th)
        R[i] = mono[i] * env * math.sin(th)
    return _finish("ball_roll", "Катящийся шарик", L, R, 0.9)


def _impact_parts(rng: random.Random, n: int) -> List[float]:
    m = [0.0] * n
    _add(m, 0, _noise_burst(rng, 0.015, 280, 0.004), 0.9)                 # contact
    _add(m, 0, _dsine(96, 0.5, 0.09, 58), 1.0)                            # body
    _add(m, 0, _dsine(168, 0.5, 0.12), 0.3)                               # ring
    return m


def _ball_hit() -> Clip:
    """One ball impact: sharp contact transient, body thump, ringing tail (~0.5 s)."""
    rng = random.Random(31)
    return _both("ball_hit", "Удар мяча", _impact_parts(rng, _n(0.85)), peak=0.97)


def _bow_creak_pulses(rng, n, t_start, t_end, rate0, rate1, a0, a1, circular=False):
    m = [0.0] * n
    t = t_start
    while t < t_end:
        p = (t - t_start) / max(1e-9, t_end - t_start)
        rate = rate0 + (rate1 - rate0) * p
        amp = (a0 + (a1 - a0) * p) * rng.uniform(0.7, 1.1)
        _add(m, _n(t), _dsine(rng.uniform(140, 230), 0.014, 0.004), amp, circular)
        t += (1.0 / rate) * rng.uniform(0.6, 1.4)
    return m


def _twang_parts(n: int, start: int, m: List[float], rng: random.Random):
    _add(m, start, _noise_burst(rng, 0.012, 300, 0.003), 0.8)
    _add(m, start, _dsine(215, 0.5, 0.11, 105), 1.0)
    ring = _dsine(98, 0.9, 0.25)
    _add(m, start, [v * (1.0 + 0.6 * math.sin(TWO_PI * 22 * i / RATE)) for i, v in enumerate(ring)], 0.55)


def _bowstring() -> Clip:
    """Creak that grows over ~2.2 s (stick-slip pulses getting denser and stronger + rising strain), then a twang."""
    rng = random.Random(41)
    n = _n(3.5)
    m = _bow_creak_pulses(rng, n, 0.1, 2.3, 7.0, 35.0, 0.12, 0.8)
    for i in range(_n(0.1), _n(2.3)):
        p = (i / RATE - 0.1) / 2.2
        m[i] += (0.05 + 0.3 * p * p) * math.sin(TWO_PI * (70 + 45 * p) * i / RATE) * (0.85 + 0.15 * math.sin(i * 0.011))
    _twang_parts(n, _n(2.55), m, rng)
    return _both("bowstring", "Тетива", m, peak=0.95)


def _bow_creak() -> Clip:
    """1 s seamless loop of steady stick-slip creaking (the test scales its gain with the trigger travel)."""
    rng = random.Random(43)
    n = _n(1.0)
    m = _bow_creak_pulses(rng, n, 0.0, 1.0, 20.0, 20.0, 0.7, 0.7, circular=True)
    for i in range(n):
        m[i] += 0.28 * math.sin(TWO_PI * 90 * i / RATE) * (0.8 + 0.2 * math.sin(TWO_PI * 3 * i / RATE))
    return _both("bow_creak", "Скрип тетивы", m, peak=0.9, loop=True)


def _bow_twang() -> Clip:
    rng = random.Random(44)
    n = _n(0.95)
    m = [0.0] * n
    _twang_parts(n, 0, m, rng)
    return _both("bow_twang", "Звон тетивы", m, peak=0.97)


def _shot_mono(rng: random.Random, n: int, start: int, m: List[float], amp: float, big: bool):
    if big:   # pistol: sharp crack + ~120 ms low thump
        _add(m, start, _noise_burst(rng, 0.02, 450, 0.002), 0.9 * amp)
        _add(m, start, _dsine(210, 0.04, 0.01), 0.7 * amp)
        _add(m, start, _dsine(80, 0.22, 0.045, 52), 1.0 * amp)
        _add(m, start, _dsine(125, 0.08, 0.02), 0.5 * amp)
    else:     # one rapid-fire shot, must be gone within ~90 ms
        _add(m, start, _noise_burst(rng, 0.014, 450, 0.0025), 0.9 * amp)
        _add(m, start, _dsine(rng.uniform(88, 102), 0.085, 0.02, 62), 1.0 * amp)
        _add(m, start, _dsine(190, 0.02, 0.006), 0.6 * amp)


def _pistol() -> Clip:
    rng = random.Random(51)
    m = [0.0] * _n(0.3)
    _shot_mono(rng, len(m), 0, m, 1.0, True)
    return _both("pistol", "Выстрел пистолета", m, peak=0.98)


def _auto_shot() -> Clip:
    rng = random.Random(52)
    m = [0.0] * _n(0.09)
    _shot_mono(rng, len(m), 0, m, 1.0, False)
    return _both("auto_shot", "Выстрел автомата", m, peak=0.98, fade_out=0.004)


def _auto_burst() -> Clip:
    """Eight rapid shots, 10 per second, each a little different (the per-shot clip repeated with variation)."""
    rng = random.Random(53)
    n = _n(0.9)
    m = [0.0] * n
    for k in range(8):
        _shot_mono(rng, n, _n(0.04 + 0.1 * k), m, rng.uniform(0.82, 1.0) if k else 1.0, False)
    return _both("auto_burst", "Очередь автомата", m, peak=0.98)


def _explosion() -> Clip:
    """Crack, then a big low rumble that decays over ~3 s with debris taps."""
    rng = random.Random(61)
    n = _n(3.6)
    m = [0.0] * n
    _add(m, 0, _noise_burst(rng, 0.04, 320, 0.01), 0.8)
    _add(m, 0, _dsine(85, 1.6, 0.35, 32), 1.0)
    _add(m, 0, _dsine(130, 0.4, 0.1), 0.5)
    rum = _lowpass(_noise(rng, n), 95)
    for i in range(n):
        t = i / RATE
        m[i] += rum[i] * 7.0 * math.exp(-t / 0.9) * (1.0 + 0.3 * math.sin(TWO_PI * 14 * t)) * min(1.0, i / _n(0.02))
    t = 0.35
    while t < 3.3:
        t += rng.expovariate(14.0 * math.exp(-t / 1.2) + 1.0)
        _add(m, _n(t), _dsine(rng.uniform(90, 200), 0.03, 0.008), 0.3 * math.exp(-t / 1.5) * rng.uniform(0.5, 1.0))
    return _both("explosion", "Взрыв", m, peak=0.98)


def _engine_loop(rate: int, f0: float, f1: float, pattern: Sequence[float], harm: float, tau: float) -> List[float]:
    n = _n(1.0)
    m = [0.0] * n
    step = n // rate                      # rate divides RATE: exact period, seamless
    for k in range(rate):
        a = pattern[k % len(pattern)]
        _add(m, k * step, _dsine(f0, 0.07, tau, f1), a, circular=True)
        _add(m, k * step, _dsine(f0 * 2, 0.035, tau / 2), harm * a, circular=True)
    return m


def _engine_idle() -> Clip:
    """1 s loop: slow uneven cylinder thumps (24/s), ~50 Hz."""
    return _both("engine_idle", "Холостой ход", _engine_loop(24, 52, 40, (1.0, 0.7, 0.9, 0.6), 0.5, 0.02),
                 peak=0.85, loop=True)


def _engine_rev() -> Clip:
    """1 s loop: fast harsher thumps (50/s), ~80 Hz."""
    return _both("engine_rev", "Высокие обороты", _engine_loop(50, 80, 62, (1.0, 0.8, 0.95, 0.75), 0.55, 0.012),
                 peak=0.95, loop=True)


def _engine() -> Clip:
    """3 s of idle rumble with a slow wobble and soft edges."""
    idle = _engine_idle()
    n = 3 * len(idle)
    m = [0.0] * n
    edge = _n(0.15)
    for i in range(n):
        wob = 0.9 + 0.1 * math.sin(TWO_PI * 0.7 * i / RATE)
        m[i] = idle.left[i % len(idle)] * wob * min(1.0, i / edge, (n - 1 - i) / edge)
    return _both("engine", "Двигатель", m, peak=0.9)


def _click() -> Clip:
    rng = random.Random(71)
    m = [0.0] * _n(0.06)
    _add(m, 0, _noise_burst(rng, 0.01, 550, 0.0012), 1.0)
    _add(m, 0, _dsine(185, 0.025, 0.007), 0.85)
    _add(m, 0, _dsine(95, 0.04, 0.012), 0.4)
    return _both("click", "Щелчок", m, peak=0.9, fade_out=0.004)


# ---------------------------------------------------------------- registry
_BUILDERS: Dict[str, Callable[[], Clip]] = {
    "steps": _steps, "rain": _rain, "heartbeat": _heartbeat, "ball_roll": _rolling_ball, "ball_hit": _ball_hit,
    "bowstring": _bowstring, "pistol": _pistol, "auto_burst": _auto_burst, "explosion": _explosion,
    "engine": _engine,
    # helpers used by the trigger tests
    "auto_shot": _auto_shot, "click": _click, "bow_creak": _bow_creak, "bow_twang": _bow_twang,
    "engine_idle": _engine_idle, "engine_rev": _engine_rev,
}

# (name, label) shown on the Tests page
UI_CLIPS: List[Tuple[str, str]] = [
    ("steps", "Шаги"), ("rain", "Дождь по зонту"), ("heartbeat", "Сердцебиение"), ("ball_roll", "Катящийся шарик"),
    ("ball_hit", "Удар мяча"), ("bowstring", "Тетива"), ("pistol", "Выстрел пистолета"),
    ("auto_burst", "Очередь автомата"), ("explosion", "Взрыв"), ("engine", "Двигатель"),
]
CLIP_HINTS: Dict[str, str] = {
    "steps": "тяжёлые шаги, левая и правая рука по очереди",
    "rain": "случайные капли по зонту, разные по силе",
    "heartbeat": "три удара «тук-тук»",
    "ball_roll": "рокот слева направо с неровностями",
    "ball_hit": "резкий удар и затухающий отзвук",
    "bowstring": "скрип нарастает, в конце звон",
    "pistol": "резкий хлопок и низкий толчок ~120 мс",
    "auto_burst": "8 выстрелов, 10 в секунду",
    "explosion": "глубокий гул с затуханием и обломками",
    "engine": "низкий неровный холостой ход",
}

_cache: Dict[str, Clip] = {}


def get_clip(name: str) -> Clip:
    """Clip by name (built on first use, then cached). KeyError for an unknown name."""
    c = _cache.get(name)
    if c is None:
        c = _cache[name] = _BUILDERS[name]()
    return c


def clip_names() -> List[str]:
    return list(_BUILDERS)
