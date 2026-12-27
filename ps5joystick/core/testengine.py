"""Test engine: plays a "test program" (animation of OutputPatch frames) at ~30 Hz (a program may ask for up to 200 Hz) for a limited time,
then restores whatever the test touched. One test at a time; start() replaces the running one; stop() ends it
immediately (and restores). Thread-safe. The engine knows nothing about the controller: it gets two callbacks.

  send(patch)      -> deliver an OutputPatch to the controller (merged over the game's last output)
  restore(touched) -> put back the fields in `touched` (game's last state / user override / defaults)
"""
import threading
import time
from dataclasses import dataclass
from typing import Callable, FrozenSet, Optional

from .log import get_logger
from .reports import OutputPatch

log = get_logger("test")

TEST_HZ = 30.0
DEFAULT_DURATION = 5.0
KEEPALIVE = 0.25   # send_on_change programs: repeat the unchanged patch at least this often

ProgramFn = Callable[[float], OutputPatch]   # t seconds since start -> patch to apply now


@dataclass(frozen=True)
class TestProgram:
    __test__ = False  # not a unittest case
    kind: str
    label: str
    fn: ProgramFn
    duration: float = DEFAULT_DURATION
    hz: Optional[float] = None          # own tick rate (None = engine default); fast trigger animations use 100 Hz
    send_on_change: bool = False        # only write when the patch differs from the last one (+ keepalive)


@dataclass(frozen=True)
class TestStatus:
    __test__ = False
    kind: str
    label: str
    remaining: float
    duration: float


class TestEngine:
    __test__ = False

    def __init__(self, send: Callable[[OutputPatch], None], restore: Callable[[FrozenSet[str]], None],
                 hz: float = TEST_HZ, clock: Callable[[], float] = time.monotonic):
        self._send, self._restore = send, restore
        self._hz = hz
        self._clock = clock
        self._lock = threading.RLock()
        self._gen = 0
        self._program: Optional[TestProgram] = None
        self._t0 = 0.0
        self._touched: FrozenSet[str] = frozenset()
        self._thread: Optional[threading.Thread] = None
        self._wake = threading.Event()

    @staticmethod
    def _period_of(p: "TestProgram", default_hz: float) -> float:
        return 1.0 / max(1.0, min(200.0, p.hz or default_hz))

    # ------------------------------------------------------------ public
    def start(self, program: TestProgram) -> None:
        """Replace the running test (if any) with `program`; fields touched earlier are still restored at the end."""
        with self._lock:
            self._gen += 1
            self._program = program
            self._t0 = self._clock()
            gen = self._gen
            self._wake.set()  # kick an old thread out of its wait
            t = threading.Thread(target=self._run, args=(gen,), name="test-engine", daemon=True)
            self._thread = t
        t.start()

    def stop(self, restore: bool = True) -> None:
        """Stop immediately. restore=False only forgets the test (controller already gone)."""
        with self._lock:
            self._gen += 1
            was = self._program is not None or bool(self._touched)
            self._program = None
            touched, self._touched = self._touched, frozenset()
            self._wake.set()
            if was and restore and touched:
                self._safe(self._restore, touched)

    def is_active(self) -> bool:
        with self._lock:
            return self._program is not None

    def touched_now(self) -> FrozenSet[str]:
        """Fields the running test is currently driving (the bridge keeps game output away from them)."""
        with self._lock:
            return self._touched if self._program is not None else frozenset()

    def status(self) -> Optional[TestStatus]:
        with self._lock:
            p = self._program
            if p is None:
                return None
            return TestStatus(p.kind, p.label, max(0.0, p.duration - (self._clock() - self._t0)), p.duration)

    # ------------------------------------------------------------ internals
    @staticmethod
    def _safe(fn, *args):
        try:
            fn(*args)
        except Exception as e:  # never let a test callback kill the engine or leave state
            log.warning("Сбой в тесте: %s", e)

    def _run(self, gen: int):
        last: Optional[OutputPatch] = None
        last_at = 0.0
        while True:
            with self._lock:
                if gen != self._gen or self._program is None:
                    return
                p = self._program
                t = self._clock() - self._t0
                if t >= p.duration:
                    self._program = None
                    touched, self._touched = self._touched, frozenset()
                    self._gen += 1
                    self._safe(self._restore, touched)
                    return
                try:
                    patch = p.fn(t)
                except Exception as e:
                    log.warning("Сбой программы теста %s: %s", p.kind, e)
                    patch = OutputPatch()
                self._touched = self._touched | patch.touched()
                now = self._clock()
                if not (p.send_on_change and last == patch and now - last_at < KEEPALIVE):
                    self._safe(self._send, patch)
                    last, last_at = patch, now
                self._wake.clear()
                period = self._period_of(p, self._hz)
            self._wake.wait(period)
