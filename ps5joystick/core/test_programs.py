"""Library of test programs (trigger effects, rumble, lights). Pure: each fn(t) -> OutputPatch.

Rumble here is classic motor emulation (compatible vibration). HD haptics (core/haptics_engine.py) are played by the
"hd_*" programs and, optionally, added to the trigger tests (pistol / auto fire / click / bow / gas) through the
`haptics` handle given to build_program(); the trigger effects themselves are not changed.
"""
import math
from typing import Callable, Dict, List, Optional, Tuple

from . import triggers as T
from .haptic_clips import CLIP_HINTS, UI_CLIPS, get_clip
from .reports import OutputPatch, scale_trigger_effect
from .testengine import TestProgram

SIDES = ("l2", "r2", "both")

# kind -> (label, group). Groups: trigger / rumble / light.
TRIGGER_TESTS = [("tight", "Тугой"), ("click", "Щелчок курка"), ("bow", "Лук / тетива"),
                 ("machinegun", "Автомат (отдача)"), ("pistol", "Пистолет (одиночные)"),
                 ("trigvib", "Вибрация курка"), ("gas", "Педаль газа"), ("gallop", "Галоп"),
                 ("jam", "Заклинило"), ("machine", "Машина")]
RUMBLE_TESTS = [("rumble_left", "Левый мотор"), ("rumble_right", "Правый мотор"), ("rumble_both", "Оба мотора"),
                ("heartbeat", "Сердцебиение"), ("ramp", "Нарастание"), ("pulses", "Импульсы")]
LIGHT_TESTS = [("rainbow", "Радуга"), ("breathe", "Дыхание"), ("police", "Мигалка"),
                ("player_chase", "Бегущие индикаторы"), ("mic_blink", "Мигание LED микрофона")]
HD_TESTS = [("hd_" + n, label) for n, label in UI_CLIPS]
HD_HINTS = {"hd_" + n: CLIP_HINTS[n] for n, _ in UI_CLIPS}
LABELS: Dict[str, str] = dict(TRIGGER_TESTS + RUMBLE_TESTS + LIGHT_TESTS + HD_TESTS)

# What each trigger test should feel like (shown under the buttons on the Tests page).
TRIGGER_HINTS = {
    "tight": "ровное лёгкое сопротивление по всему ходу",
    "click": "сопротивление, потом резкий щелчок как у курка",
    "bow": "тетива: тяжелеет на длинном ходу и мягко отпускает",
    "machinegun": "жмите курок - каждый выстрел толкает палец назад (около 10 выстрелов в секунду)",
    "pistol": "каждое новое нажатие глубже половины хода - один резкий толчок; отпустите курок, чтобы выстрелить снова",
    "trigvib": "мягкая ровная вибрация курка, без удара об упор",
    "gas": "пружина: чем глубже, тем туже",
    "gallop": "ритм «топ-топ» как у галопа",
    "jam": "свободно первые ~40% хода, дальше жёсткий упор",
    "machine": "двухтактная вибрация, как у механизма",
}

TRIGGER_EFFECTS = {
    "tight": T.feedback_zones([3] * 10),                       # 0x21: uniform moderate resistance, whole travel
    "click": T.weapon(2, 5, 8),                                # 0x25: zones 2..5, strength 8: resist, then sharp break
    "bow": T.bow(1, 8, 8, 2),                                  # 0x22: long pull zones 1..8, strength 8, gentle snap 2
    # Animated programs: the entry is the "kick" effect (used by the distinctness test); fn(t) switches it with OFF.
    "machinegun": None,   # set below (needs KICK)
    "pistol": None,
    # 0x26 softened: amplitude 3 on zones 0..7 (up to ~80% of travel, nothing at the end stop), ~28 Hz
    "trigvib": T.vibration_zones([3] * 8, 28),
    "gas": T.feedback_zones([1, 1, 2, 3, 3, 4, 5, 6, 7, 8]),   # 0x21 slope 1 -> 8
    "gallop": T.galloping(0, 8, 2, 4, 20),
    "jam": T.feedback_zones([0, 0, 0, 0, 8, 8, 8, 8, 8, 8]),   # 0x21: free ~40%, then hard wall
    "machine": T.machine(1, 8, 5, 2, 30, 90),
}

# ---- recoil programs ------------------------------------------------------------------------------------------
# KICK = rigid 0x01 from position 0, force 0xFF: a hard wall the motor drives against the finger at whatever position
# the trigger is at -> pushes the trigger back the hardest. 0x21 feedback maxes at strength 8 of 8 (about the same raw
# force range but spring-like, it yields), a rigid wall is the closest to a "kick". NOT verified on hardware;
# KICK can be switched to T.feedback_zones([8] * 10) if it feels too harsh.
KICK = T.rigid(0, 0xFF)
FREE = T.off()
TRIGGER_EFFECTS["machinegun"] = KICK
# Pistol: a single 60 ms kick, 0x21 strength 8 on all zones (spring-like, a bit softer than the rigid wall, so one
# longer pulse is not harsh); the auto fire uses the rigid wall for its short 40 ms pulses.
PISTOL_KICK = T.feedback_zones([8] * 10)
TRIGGER_EFFECTS["pistol"] = PISTOL_KICK

FIRE_RATE = 10.0          # auto: shots per second
AUTO_ON = 0.040           # auto: resistance phase of a shot, s
AUTO_PRESS = 0.25         # auto: starts firing past this share of the travel
AUTO_RELEASE = 0.18       # auto: stops below this (hysteresis)
PISTOL_ON = 0.060         # pistol: kick, s
PISTOL_BREAK = 0.040      # pistol: free "click-break" after the kick, s
PISTOL_PRESS = 0.50       # pistol: fires when crossing this
PISTOL_REARM = 0.30       # pistol: needs release below this to fire again
ANIM_HZ = 100.0           # tick rate of recoil programs (40 ms pulses need <= 10 ms steps); writes only on change
ANIMATED_DURATION = 8.0

InputFn = Callable[[], Tuple[float, float]]   # -> (l2, r2) analog 0..255


def auto_shot(t_since_fire: float) -> bool:
    """True while the shot's resistance phase is on (period 1/FIRE_RATE: AUTO_ON strong, the rest OFF)."""
    return (t_since_fire % (1.0 / FIRE_RATE)) < AUTO_ON


class AutoFire:
    """Recoil for one trigger: fires while held past AUTO_PRESS, stops below AUTO_RELEASE."""

    def __init__(self):
        self.firing = False
        self.t0 = 0.0
        self.shots = 0          # number of shots started (read by the haptics hook; does not affect the effect)
        self._idx = -1

    def effect(self, t: float, pos: float) -> bytes:
        if not self.firing and pos >= AUTO_PRESS:
            self.firing, self.t0, self._idx = True, t, -1
        elif self.firing and pos < AUTO_RELEASE:
            self.firing = False
        if self.firing:
            idx = int((t - self.t0) * FIRE_RATE + 1e-9)
            if idx != self._idx:
                self._idx = idx
                self.shots += 1
        return KICK if self.firing and auto_shot(t - self.t0) else FREE


class PistolFire:
    """One kick per press past PISTOL_PRESS; re-armed only after release below PISTOL_REARM."""

    def __init__(self):
        self.armed = True
        self.t0: Optional[float] = None
        self.shots = 0          # number of kicks fired (read by the haptics hook)

    def effect(self, t: float, pos: float) -> bytes:
        if self.armed and pos >= PISTOL_PRESS:
            self.armed, self.t0 = False, t
            self.shots += 1
        elif not self.armed and pos < PISTOL_REARM:
            self.armed, self.t0 = True, None
        if self.t0 is not None and t - self.t0 < PISTOL_ON:
            return PISTOL_KICK
        return FREE   # break-feel after the kick and everything else: free travel


def _recoil_fn(shooter, side: str, get_input: Optional[InputFn], on_shots: Optional[Callable] = None):
    """Per-side shooters; the input is read live (L2/R2 analog) on every tick.
    on_shots(keys) is called with the triggers ("l2" / "r2") that started a shot on this tick (haptics hook)."""
    sh = {"l2": shooter(), "r2": shooter()}
    seen = {"l2": 0, "r2": 0}

    def fn(t: float) -> OutputPatch:
        l, r = get_input() if get_input else (0, 0)
        out = {}
        if side in ("l2", "both"):
            out["l2"] = sh["l2"].effect(t, l / 255.0)
        if side in ("r2", "both"):
            out["r2"] = sh["r2"].effect(t, r / 255.0)
        if on_shots is not None:
            fired = [k for k in out if sh[k].shots != seen[k]]
            for k in fired:
                seen[k] = sh[k].shots
            if fired:
                try:
                    on_shots(fired)
                except Exception:   # a haptics problem must never disturb the trigger effect
                    pass
        return OutputPatch(**out)
    return fn


# ---- HD haptics added to the trigger tests --------------------------------------------------------------------------
HAPTIC_PAN = {"l2": -1.0, "r2": 1.0}      # left grip = L2, right grip = R2
CLICK_BREAK, CLICK_REARM = 0.55, 0.35     # click: the break of the 0x25 effect (zones 2..5) is at ~55 % of the travel
BOW_START, BOW_FULL, BOW_DROP = 0.06, 0.60, 0.20   # bow: creak from 6 %, a pull counts as full from 60 %, release = drop by 20 %
GAS_ON = 0.03


def _shot_hook(haptics, clip_name: str):
    """Play `clip_name` for each shot; pan to the trigger's side (both triggers on the same tick = centre)."""
    clip = get_clip(clip_name)
    n = [0]

    def on_shots(keys):
        n[0] += 1
        gain = 0.86 + 0.14 * ((n[0] * 7) % 10) / 9.0     # slight deterministic variation shot to shot
        haptics.play(clip, gain, None if len(keys) > 1 else HAPTIC_PAN[keys[0]])
    return on_shots


class ClickHaptics:
    """One small click transient when the trigger passes the break point; re-armed below CLICK_REARM."""

    def __init__(self):
        self.armed = True

    def update(self, pos: float, haptics, pan: float) -> None:
        if self.armed and pos >= CLICK_BREAK:
            self.armed = False
            haptics.play(get_clip("click"), 1.0, pan)
        elif not self.armed and pos < CLICK_REARM:
            self.armed = True


def bow_creak_gain(pos: float) -> float:
    k = max(0.0, min(1.0, (pos - BOW_START) / (0.85 - BOW_START)))
    return 0.08 + 0.92 * k ** 1.4


class BowHaptics:
    """Creak loop whose gain follows the travel while pulling; twang when released after a full pull."""

    def __init__(self):
        self.voice = 0
        self.peak = 0.0
        self.released = False

    def _stop(self, haptics):
        if self.voice:
            haptics.stop(self.voice)
        self.voice = 0

    def update(self, pos: float, haptics, pan: float) -> None:
        if self.released:
            if pos < BOW_START:
                self.released, self.peak = False, 0.0
            return
        if pos >= BOW_START:
            self.peak = max(self.peak, pos)
            if self.peak >= BOW_FULL and pos <= self.peak - BOW_DROP:
                self._stop(haptics)
                haptics.play(get_clip("bow_twang"), 0.55 + 0.45 * self.peak, pan)
                self.released = True
                return
            if not self.voice:
                self.voice = haptics.play(get_clip("bow_creak"), 0.0, pan, loop=True)
            haptics.set_gain(self.voice, bow_creak_gain(pos))
        else:
            self._stop(haptics)
            self.peak = 0.0


class GasHaptics:
    """Engine rumble (idle + rev loops) whose intensity follows the pedal travel."""

    def __init__(self):
        self.idle = self.rev = 0

    def update(self, pos: float, haptics, pan: float) -> None:
        if pos >= GAS_ON:
            if not self.idle:
                self.idle = haptics.play(get_clip("engine_idle"), 0.0, pan, loop=True)
                self.rev = haptics.play(get_clip("engine_rev"), 0.0, pan, loop=True)
            haptics.set_gain(self.idle, 0.18 + 0.5 * pos)
            haptics.set_gain(self.rev, 0.9 * max(0.0, (pos - 0.2) / 0.8) ** 1.2)
        elif self.idle:
            haptics.stop(self.idle)
            haptics.stop(self.rev)
            self.idle = self.rev = 0


_TRACKERS = {"click": ClickHaptics, "bow": BowHaptics, "gas": GasHaptics}


def _with_trigger_haptics(base: Callable, kind: str, side: str, get_input: Optional[InputFn], haptics):
    """Wrap a static trigger program: same patch as before, plus live-input driven haptics."""
    trackers = {k: _TRACKERS[kind]() for k in ("l2", "r2") if side in (k, "both")}

    def fn(t: float) -> OutputPatch:
        patch = base(t)
        try:
            l, r = get_input() if get_input else (0, 0)
            for k, tr in trackers.items():
                tr.update((l if k == "l2" else r) / 255.0, haptics, HAPTIC_PAN[k])
        except Exception:
            pass
        return patch
    return fn


def _hd_fn(clip_name: str, haptics):
    """HD-haptics test: plays the clip once on the first tick; the patch is always empty (no 0x31 fields)."""
    state = {"started": False}

    def fn(t: float) -> OutputPatch:
        if not state["started"]:
            state["started"] = True
            if haptics is not None:
                haptics.play(get_clip(clip_name))
        return OutputPatch()
    return fn


def hsv_to_rgb(h: float, s: float = 1.0, v: float = 1.0) -> Tuple[int, int, int]:
    h = (h % 1.0) * 6
    i, f = int(h), h - int(h)
    p, q, t = v * (1 - s), v * (1 - s * f), v * (1 - s * (1 - f))
    r, g, b = [(v, t, p), (q, v, p), (p, v, t), (p, q, v), (t, p, v), (v, p, q)][i % 6]
    return int(r * 255), int(g * 255), int(b * 255)


def _trigger_fn(kind: str, side: str):
    eff = TRIGGER_EFFECTS[kind]
    l2 = eff if side in ("l2", "both") else None
    r2 = eff if side in ("r2", "both") else None
    return lambda t: OutputPatch(l2=l2, r2=r2)


def _rumble(kind: str):
    def fn(t: float) -> OutputPatch:
        if kind == "rumble_left":
            m = (200, 0)
        elif kind == "rumble_right":
            m = (0, 200)
        elif kind == "rumble_both":
            m = (180, 180)
        elif kind == "heartbeat":   # two thumps per second: lub-dub
            ph = t % 1.0
            m = (230, 0) if ph < 0.12 else (150, 0) if 0.25 <= ph < 0.37 else (0, 0)
        elif kind == "ramp":        # 0 -> 255 over the test (5 s)
            v = int(min(255, t / 5.0 * 255))
            m = (v, v)
        else:                       # pulses: 0.2 s on / 0.3 s off, alternating motors
            ph = t % 0.5
            on = ph < 0.2
            left = int(t / 0.5) % 2 == 0
            m = ((220, 0) if left else (0, 220)) if on else (0, 0)
        return OutputPatch(rumble=m)
    return fn


def _light(kind: str):
    if kind == "rainbow":
        return lambda t: OutputPatch(rgb=hsv_to_rgb(t / 2.5))
    if kind == "breathe":
        def breathe(t):
            k = 0.5 - 0.5 * math.cos(2 * math.pi * t / 2.0)
            return OutputPatch(rgb=(int(20 + 40 * k), int(60 + 195 * k), int(120 + 135 * k)))
        return breathe
    if kind == "police":
        def police(t):
            ph = int(t / 0.15) % 6      # red flash, gap, blue flash, gap
            return OutputPatch(rgb=(255, 0, 0) if ph in (0, 1) else (0, 0, 255) if ph in (3, 4) else (0, 0, 0))
        return police
    if kind == "player_chase":
        def chase(t):
            i = int(t / 0.12) % 8
            i = i if i < 5 else 8 - i   # 0 1 2 3 4 3 2 1 (bounce)
            return OutputPatch(player_leds=1 << max(0, min(4, i)), led_brightness=0)
        return chase
    return lambda t: OutputPatch(mic_led=1 if int(t / 0.3) % 2 == 0 else 0)


# ---- own effects of a game profile ------------------------------------------------------------------------------------
GAME, FREE_TRAVEL = "game", "off"        # per trigger: leave it to the game / no resistance at all
OWN_KINDS = ("pistol", "machinegun", "bow", "click", "gas", "tight", "machine", "trigvib", "jam")


def scale_own(effect: bytes, scale: float) -> bytes:
    """scale_trigger_effect() plus the two effects it leaves alone: bow (0x22) and machine (0x27)."""
    if scale <= 0 or scale == 1.0 or effect[0] not in (0x22, 0x27):
        return scale_trigger_effect(effect, scale)
    eff = bytearray(effect)
    if eff[0] == 0x22:
        s = int(((eff[3] & 7) + 1) * scale + 0.5)
        if s < 1:
            return FREE
        eff[3] = (eff[3] & ~7) | (min(s, 8) - 1)
    else:
        a, b = (min(7, int(v * scale + 0.5)) for v in (eff[3] & 7, eff[3] >> 3 & 7))
        if not a and not b:
            return FREE
        eff[3] = a | b << 3
    return bytes(eff)


def own_program(l2: str, r2: str, get_input: Optional[InputFn], scale: float = 1.0,
                duration: float = math.inf) -> TestProgram:
    """The effects a profile puts on L2 and R2. A side set to GAME is not touched. Triggers only, no HD haptics: they
    would take the motors away from the game's own vibration. KeyError for an unknown kind."""
    fns = {}
    for side, kind in (("l2", l2), ("r2", r2)):
        if kind == FREE_TRAVEL:
            fns[side] = lambda t: OutputPatch(l2=FREE, r2=FREE)
        elif kind != GAME:
            if kind not in OWN_KINDS:
                raise KeyError(kind)
            fns[side] = build_program(kind, side, None, get_input).fn

    def fn(t: float) -> OutputPatch:
        return OutputPatch(**{side: scale_own(getattr(f(t), side), scale) for side, f in fns.items()})
    live = l2 in ("pistol", "machinegun") or r2 in ("pistol", "machinegun")
    return TestProgram("own", "Свои эффекты", fn, duration, hz=ANIM_HZ if live else 10.0, send_on_change=True)


def build_program(kind: str, side: str = "both", duration: Optional[float] = None,
                  get_input: Optional[InputFn] = None, haptics=None) -> TestProgram:
    """Program for `kind`. KeyError for an unknown kind, ValueError for a bad side.

    duration None = default (8 s for recoil programs, else 5 s). get_input() -> (l2, r2) 0..255 live analog
    (recoil programs only; without it the trigger counts as released).
    haptics: handle with play(clip, gain, pan, loop) / set_gain / stop / in_trigger_tests (HapticSession) - enables the
    "hd_*" programs and the haptics of pistol / machinegun / click / bow / gas (when haptics.in_trigger_tests)."""
    if side not in SIDES:
        raise ValueError(side)
    with_hd = haptics is not None and getattr(haptics, "in_trigger_tests", True)
    if kind.startswith("hd_"):
        clip = get_clip(kind[3:])   # KeyError: unknown clip
        dur = clip.duration + 0.3
        return TestProgram(kind, LABELS[kind], _hd_fn(kind[3:], haptics), min(duration, dur) if duration else dur,
                           hz=20.0)
    if kind in ("machinegun", "pistol"):
        shooter = AutoFire if kind == "machinegun" else PistolFire
        hook = _shot_hook(haptics, "auto_shot" if kind == "machinegun" else "pistol") if with_hd else None
        return TestProgram(kind, LABELS[kind], _recoil_fn(shooter, side, get_input, hook),
                           duration if duration is not None else ANIMATED_DURATION, hz=ANIM_HZ, send_on_change=True)
    if duration is None:
        duration = 5.0
    if kind in TRIGGER_EFFECTS:
        fn = _trigger_fn(kind, side)
        if with_hd and kind in _TRACKERS:
            # same effect, but polled at 60 Hz for the live input (written on change + keepalive, like the recoil tests)
            return TestProgram(kind, LABELS[kind], _with_trigger_haptics(fn, kind, side, get_input, haptics),
                               duration, hz=60.0, send_on_change=True)
    elif kind in dict(RUMBLE_TESTS):
        fn = _rumble(kind)
    elif kind in dict(LIGHT_TESTS):
        fn = _light(kind)
    else:
        raise KeyError(kind)
    return TestProgram(kind, LABELS[kind], fn, duration)
