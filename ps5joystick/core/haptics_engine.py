"""Real-time HD-haptics engine: mixes clips and streams BT output report 0x32 at the exact 10.667 ms cadence.

  * Voices (a clip at 3 kHz stereo + gain + pan [+ loop]) are summed, scaled by the global intensity (0..150 %) and
    clipped to -1..1, then converted to s8 and cut into 32-frame reports.
  * The streaming thread exists ONLY while something plays (idle = no 0x32 traffic at all). When the last voice ends
    (or stop_all() is called) a few silent frames are sent and the thread exits.
  * The writer (BTController) owns the one write lock and the one 4-bit seq shared with the 0x31 reports.
    It must provide  write_haptic_frame(left_s8, right_s8, counter) -> bool  and  write_haptic_setup() -> bool.
  * Proven on hardware (0.2.x tool): layout "dongle", s8, 3 kHz stereo, 32 frames per report, setup 0x31 harmless.
    Rumble valid bits in 0x31 flag0 may take the actuators out of audio mode (AnyPS5): the bridge therefore
    drops them from test-generated output while streaming.
"""
import ctypes
import sys
import threading
import time
from typing import Callable, List, Optional, Tuple

from . import haptics_bt as H
from .game_haptics import GameHapticsStream
from .haptic_clips import Clip
from .log import get_logger

log = get_logger("haptics")

FRAME = H.FRAME_SAMPLES
PERIOD = H.FRAME_PERIOD_S
TAIL_FRAMES = 4            # silent frames after the last voice (voice coils stop cleanly)
MAX_VOICES = 16
GAIN_MAX = 1.5             # 150 %
SETUP_REPEAT_S = 10.0      # the setup persists in the controller: resend only after this long idle / new link
FAIL_LIMIT = 5             # consecutive failed writes before the stream gives up


# ---------------------------------------------------------------- pacing (from tools/haptics_bt_test.py)
class Pacer:
    """perf_counter pacing: high-resolution waitable timer for the bulk, spin for the last ~0.6 ms."""

    def __init__(self):
        self._timer = None
        self._k = None
        self._winmm = None
        if sys.platform != "win32":
            return
        try:
            k = ctypes.WinDLL("kernel32", use_last_error=True)
            k.CreateWaitableTimerExW.restype = ctypes.c_void_p
            k.CreateWaitableTimerExW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_ulong, ctypes.c_ulong]
            k.SetWaitableTimer.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_longlong), ctypes.c_long,
                                           ctypes.c_void_p, ctypes.c_void_p, ctypes.c_bool]
            k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
            k.CloseHandle.argtypes = [ctypes.c_void_p]
            k.GetCurrentThread.restype = ctypes.c_void_p
            k.SetThreadPriority.argtypes = [ctypes.c_void_p, ctypes.c_int]
            # CREATE_WAITABLE_TIMER_HIGH_RESOLUTION = 2, TIMER_ALL_ACCESS
            self._timer = k.CreateWaitableTimerExW(None, None, 0x2, 0x1F0003)
            self._k = k
            self._winmm = ctypes.WinDLL("winmm")
            self._winmm.timeBeginPeriod(1)
            k.SetThreadPriority(k.GetCurrentThread(), 1)   # THREAD_PRIORITY_ABOVE_NORMAL
        except (OSError, AttributeError):
            self._timer = None

    def close(self):
        try:
            if self._winmm is not None:
                self._winmm.timeEndPeriod(1)
            if self._timer and self._k is not None:
                self._k.CloseHandle(self._timer)
        except Exception:
            pass
        self._timer = None

    def sleep(self, seconds: float):
        if seconds <= 0:
            return
        if self._timer:
            due = ctypes.c_longlong(-int(seconds * 1e7))
            if self._k.SetWaitableTimer(self._timer, ctypes.byref(due), 0, None, None, False):
                self._k.WaitForSingleObject(self._timer, 0xFFFFFFFF)
                return
        time.sleep(seconds)

    def wait_until(self, t: float):
        rem = t - time.perf_counter()
        if rem > 0.0012:
            self.sleep(rem - 0.0008)
        while time.perf_counter() < t:
            pass


# ---------------------------------------------------------------- mixer
def pan_gains(pan: Optional[float]) -> Tuple[float, float]:
    """pan -1 = left grip only, 0 / None = unchanged, +1 = right grip only."""
    if pan is None:
        return 1.0, 1.0
    p = max(-1.0, min(1.0, float(pan)))
    return (1.0, 1.0 + p) if p < 0 else (1.0 - p, 1.0)


class _Voice:
    __slots__ = ("id", "left", "right", "pos", "cur", "target", "pl", "pr", "loop", "dying")

    def __init__(self, vid, clip: Clip, gain, pan, loop):
        self.id = vid
        self.left, self.right = clip.left, clip.right
        self.pos = 0
        self.cur = self.target = max(0.0, float(gain))
        self.pl, self.pr = pan_gains(pan)
        self.loop = bool(loop)
        self.dying = False


class Mixer:
    """Sums voices frame by frame. Pure (no I/O, no thread of its own), thread-safe."""

    def __init__(self, max_voices: int = MAX_VOICES):
        self._lock = threading.Lock()
        self._voices: List[_Voice] = []
        self._next = 1
        self.max_voices = max_voices

    def add(self, clip: Clip, gain: float = 1.0, pan: Optional[float] = None, loop: bool = False) -> int:
        if len(clip) == 0:
            return 0
        with self._lock:
            vid, self._next = self._next, self._next + 1
            if len(self._voices) >= self.max_voices:   # drop the oldest one-shot (loops are usually long-lived)
                for i, v in enumerate(self._voices):
                    if not v.loop:
                        del self._voices[i]
                        break
                else:
                    del self._voices[0]
            self._voices.append(_Voice(vid, clip, gain, pan, loop))
            return vid

    def set_gain(self, vid: int, gain: float) -> None:
        with self._lock:
            for v in self._voices:
                if v.id == vid:
                    v.target = max(0.0, float(gain))
                    return

    def stop(self, vid: int) -> None:
        """Fade the voice out over the next frame."""
        with self._lock:
            for v in self._voices:
                if v.id == vid:
                    v.dying = True

    def stop_all(self) -> None:
        with self._lock:
            for v in self._voices:
                v.dying = True

    def clear(self) -> None:
        with self._lock:
            self._voices.clear()

    def active(self) -> bool:
        with self._lock:
            return bool(self._voices)

    def count(self) -> int:
        with self._lock:
            return len(self._voices)

    def is_playing(self, vid: int) -> bool:
        with self._lock:
            return any(v.id == vid and not v.dying for v in self._voices)

    def mix(self, n: int = FRAME, master: float = 1.0,
            extra: Optional[Tuple[List[float], List[float]]] = None) -> Tuple[List[float], List[float]]:
        """Next n sample frames: sum of all voices (+ the optional extra stereo block, e.g. game audio) x master,
        clipped to -1..1. Gain changes are ramped over the frame."""
        if extra is not None:
            L, R = list(extra[0]), list(extra[1])
        else:
            L, R = [0.0] * n, [0.0] * n
        with self._lock:
            keep = []
            for v in self._voices:
                cl, cr = v.left, v.right
                ln = len(cl)
                g0 = v.cur
                g1 = 0.0 if v.dying else v.target
                step = (g1 - g0) / n
                g, pos, gl, gr = g0, v.pos, v.pl, v.pr
                ended = False
                for i in range(n):
                    if pos >= ln:
                        if v.loop:
                            pos = 0
                        else:
                            ended = True
                            break
                    g += step
                    L[i] += cl[pos] * g * gl
                    R[i] += cr[pos] * g * gr
                    pos += 1
                if not v.loop and pos >= ln:
                    ended = True
                v.pos, v.cur = pos, g1
                if not ended and not (v.dying and g1 <= 1e-4):
                    keep.append(v)
            self._voices = keep
        if master != 1.0:
            L = [x * master for x in L]
            R = [x * master for x in R]
        return ([-1.0 if x < -1.0 else 1.0 if x > 1.0 else x for x in L],
                [-1.0 if x < -1.0 else 1.0 if x > 1.0 else x for x in R])

    def mix_s8(self, n: int = FRAME, master: float = 1.0,
               extra: Optional[Tuple[List[float], List[float]]] = None) -> Tuple[List[int], List[int]]:
        L, R = self.mix(n, master, extra)
        return [H.to_s8(x) for x in L], [H.to_s8(x) for x in R]


# ---------------------------------------------------------------- engine
class HapticsEngine:
    """Owned by the Bridge. get_writer() -> object with write_haptic_frame / write_haptic_setup, or None (no link)."""

    def __init__(self, get_writer: Callable[[], Optional[object]], pacer_factory: Callable[[], Pacer] = Pacer):
        self._get_writer = get_writer
        self._pacer_factory = pacer_factory
        self._lock = threading.RLock()
        self.mixer = Mixer()
        self.game = GameHapticsStream(wake=self._wake_game)   # stage 2: audio from games (channels 3-4 of the USB audio)
        self._thread: Optional[threading.Thread] = None
        self._counter = 0
        self._enabled = True
        self._gain = 1.0
        self.in_trigger_tests = True
        self._owner = 0
        self._setup_for = None
        self._last_end = 0.0
        # diagnostics (read by tests / benchmark)
        self.frames_sent = 0
        self.setups_sent = 0
        self.worst_late = 0.0

    # ------------------------------------------------------------ settings
    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def gain(self) -> float:
        return self._gain

    def configure(self, enabled: bool = True, gain_percent: float = 100.0, in_trigger_tests: bool = True) -> None:
        """Global on/off, intensity 0..150 %, and whether the trigger tests add haptics."""
        self._gain = max(0.0, min(GAIN_MAX, float(gain_percent) / 100.0))
        self.in_trigger_tests = bool(in_trigger_tests)
        enabled = bool(enabled)
        if self._enabled and not enabled:
            self.stop_all()
            self.game.clear()
        self._enabled = enabled

    # ------------------------------------------------------------ game audio (stage 2)
    def feed_game_audio(self, data: bytes) -> None:
        """Raw 4-channel / 16-bit / 48 kHz USB speaker bytes from the virtual DualSense. Ignored while haptics are off."""
        if self._enabled:
            self.game.feed_pcm(data)
        else:
            self.game.clear()

    def _wake_game(self) -> None:
        if not self._enabled:
            return
        with self._lock:
            self._ensure_thread()

    # ------------------------------------------------------------ API
    def play(self, clip: Clip, gain: float = 1.0, pan: Optional[float] = None, loop: bool = False,
             owner: Optional[int] = None) -> int:
        """Start a voice. Returns its id (>0), or 0 when haptics are off / the owner session is stale."""
        if not self._enabled or clip is None:
            return 0
        with self._lock:
            if owner is not None and owner != self._owner:
                return 0
            vid = self.mixer.add(clip, gain, pan, loop)
            if vid:
                self._ensure_thread()
            return vid

    def set_gain(self, vid: int, gain: float) -> None:
        if vid:
            self.mixer.set_gain(vid, gain)

    def stop(self, vid: int) -> None:
        if vid:
            self.mixer.stop(vid)

    def stop_all(self) -> None:
        """Fade everything out; the stream sends its silent tail and ends by itself."""
        self.mixer.stop_all()

    def begin_session(self) -> int:
        """New owner token (a new test starts): stops all voices; calls of older sessions are ignored."""
        with self._lock:
            self._owner += 1
            self.mixer.stop_all()
            return self._owner

    def session(self) -> "HapticSession":
        return HapticSession(self, self._owner)

    def is_streaming(self) -> bool:
        """True while the 0x32 thread is alive (voices playing or the silent tail)."""
        t = self._thread
        return t is not None and t.is_alive()

    def is_active(self) -> bool:
        return self.mixer.active() or self.game.active() or self.is_streaming()

    def shutdown(self, timeout: float = 1.0) -> None:
        """Stop everything and wait for the thread (pause / disconnect / exit). Reusable afterwards."""
        self.mixer.stop_all()
        self.game.clear()
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout)
            if t.is_alive():
                log.warning("Поток хаптики не завершился за %.1f с", timeout)
        self.mixer.clear()
        self.game.clear()

    # ------------------------------------------------------------ thread
    def _ensure_thread(self):
        """Caller holds self._lock."""
        if self._thread is not None and self._thread.is_alive():
            return
        t = threading.Thread(target=self._run, name="haptics", daemon=True)
        self._thread = t
        t.start()

    def _send_setup(self, writer) -> None:
        now = time.monotonic()
        if self._setup_for is writer and now - self._last_end < SETUP_REPEAT_S:
            return
        try:
            if writer.write_haptic_setup():
                self.setups_sent += 1
                self._setup_for = writer
        except Exception as e:
            log.warning("Хаптика: setup не отправлен: %s", e)

    def _run(self):
        pacer = self._pacer_factory()
        fails = 0
        tail = 0
        try:
            writer = self._get_writer()
            if writer is None:
                self.mixer.clear()
                self.game.clear()
                return
            self._send_setup(writer)
            nxt = time.perf_counter()
            while True:
                with self._lock:
                    mixing, gaming = self.mixer.active(), self.game.active()
                    if not mixing and not gaming and tail >= TAIL_FRAMES:
                        self._thread = None     # under the play() lock: a later play() starts a fresh thread
                        return                  # idle: no more traffic
                    if mixing or gaming:
                        tail = 0
                        extra = self.game.pull(FRAME) if gaming else None
                        left, right = self.mixer.mix_s8(FRAME, self._gain, extra)
                    else:
                        tail += 1
                        left = right = [0] * FRAME
                pacer.wait_until(nxt)
                now = time.perf_counter()
                self.worst_late = max(self.worst_late, now - nxt)
                writer = self._get_writer()
                ok = False
                if writer is not None:
                    try:
                        ok = bool(writer.write_haptic_frame(left, right, self._counter))
                    except Exception as e:
                        log.debug("Хаптика: запись не удалась: %s", e)
                if ok:
                    fails = 0
                    self._counter = (self._counter + 1) & 0xFF
                    self.frames_sent += 1
                else:
                    fails += 1
                    if writer is None or fails >= FAIL_LIMIT:
                        log.info("Хаптика: связи нет, поток остановлен")
                        self.mixer.clear()
                        self.game.clear()
                        return
                nxt += PERIOD
                if time.perf_counter() - nxt > 4 * PERIOD:     # fell behind: resync instead of bursting
                    nxt = time.perf_counter()
        finally:
            self._last_end = time.monotonic()
            pacer.close()
            with self._lock:
                if self._thread is threading.current_thread():
                    self._thread = None


class HapticSession:
    """Handle given to one test program: calls are ignored once a newer test has begun (no orphan voices)."""

    def __init__(self, engine, token: int):
        self._e, self._token = engine, token

    @property
    def in_trigger_tests(self) -> bool:
        return self._e.in_trigger_tests

    def play(self, clip: Clip, gain: float = 1.0, pan: Optional[float] = None, loop: bool = False) -> int:
        return self._e.play(clip, gain, pan, loop, owner=self._token)

    def set_gain(self, vid: int, gain: float) -> None:
        self._e.set_gain(vid, gain)

    def stop(self, vid: int) -> None:
        self._e.stop(vid)


class NullHapticsEngine:
    """Demo: same API, no thread and no output; logs what would play."""

    def __init__(self):
        self._enabled = True
        self._gain = 1.0
        self.in_trigger_tests = True
        self._owner = 0
        self._next = 1
        self._voices = {}      # id -> (clip name, loop, end time or None)
        self.played: List[Tuple[str, float, Optional[float]]] = []    # (clip name, gain, pan)

    enabled = property(lambda self: self._enabled)
    gain = property(lambda self: self._gain)

    def configure(self, enabled: bool = True, gain_percent: float = 100.0, in_trigger_tests: bool = True) -> None:
        self._gain = max(0.0, min(GAIN_MAX, float(gain_percent) / 100.0))
        self.in_trigger_tests = bool(in_trigger_tests)
        if self._enabled and not enabled:
            self.stop_all()
        self._enabled = bool(enabled)

    def play(self, clip: Clip, gain: float = 1.0, pan: Optional[float] = None, loop: bool = False,
             owner: Optional[int] = None) -> int:
        if not self._enabled or clip is None or (owner is not None and owner != self._owner):
            return 0
        vid, self._next = self._next, self._next + 1
        self._voices[vid] = (clip.name, loop, None if loop else time.monotonic() + clip.duration)
        self.played.append((clip.name, gain, pan))
        log.info("demo: хаптика %s%s gain=%.2f pan=%s", clip.name, " (цикл)" if loop else "", gain, pan)
        return vid

    def set_gain(self, vid: int, gain: float) -> None:
        pass

    def stop(self, vid: int) -> None:
        self._voices.pop(vid, None)

    def stop_all(self) -> None:
        self._voices.clear()

    def begin_session(self) -> int:
        self._owner += 1
        self.stop_all()
        return self._owner

    def session(self) -> HapticSession:
        return HapticSession(self, self._owner)

    def is_streaming(self) -> bool:
        return self.is_active()

    def is_active(self) -> bool:
        now = time.monotonic()
        self._voices = {k: v for k, v in self._voices.items() if v[2] is None or v[2] > now}
        return bool(self._voices)

    def shutdown(self, timeout: float = 1.0) -> None:
        self.stop_all()
