"""Thread-safe shared state of the bridge + a tiny subscribe/notify mechanism."""
import dataclasses
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Deque, FrozenSet, List, Optional, Tuple

from .reports import InputState, parse_input

Listener = Callable[["DeviceState", FrozenSet[str]], None]

HZ_WINDOW = 1.0           # seconds of history for the rolling input rate
HZ_PUBLISH_EVERY = 0.5    # how often input_hz is published to subscribers
SAMPLE_BUFFER = 1024      # raw input samples kept for the diagnostics page (~4 s at 250 Hz)


@dataclass
class DeviceState:
    bt_connected: bool = False
    usb_attached: bool = False
    battery_pct: Optional[int] = None
    charging: bool = False
    charge_state: int = 0                      # 0 discharging, 1 charging, 2 full
    input_hz: float = 0.0                      # rolling input reports per second
    last_input: Optional[InputState] = None    # not announced to subscribers (poll it)
    last_output_triggers: Optional[Tuple[bytes, bytes]] = None  # raw (L2, R2) 11-byte effects from the game
    out_reports_count: int = 0
    last_error: Optional[str] = None

    _lock: threading.RLock = field(default_factory=threading.RLock, init=False, repr=False, compare=False)
    _subs: List[Listener] = field(default_factory=list, init=False, repr=False, compare=False)
    _stamps: Deque[float] = field(default_factory=deque, init=False, repr=False, compare=False)
    _hz_published: float = field(default=0.0, init=False, repr=False, compare=False)
    _samples: Deque[tuple] = field(default_factory=lambda: deque(maxlen=SAMPLE_BUFFER), init=False, repr=False,
                                   compare=False)

    # --- subscription
    def subscribe(self, callback: Listener) -> Callable[[], None]:
        """callback(snapshot, changed_field_names) is called from the thread that changed the state.
        Returns an unsubscribe function. Callback exceptions are swallowed."""
        with self._lock:
            self._subs.append(callback)

        def unsubscribe():
            with self._lock:
                if callback in self._subs:
                    self._subs.remove(callback)
        return unsubscribe

    def snapshot(self) -> "DeviceState":
        with self._lock:
            return dataclasses.replace(self)

    def _notify(self, changed: FrozenSet[str]):
        with self._lock:
            subs = list(self._subs)
            snap = dataclasses.replace(self) if subs else None
        for cb in subs:
            try:
                cb(snap, changed)
            except Exception:
                pass

    # --- updates
    def update(self, **fields) -> FrozenSet[str]:
        """Set fields; notify subscribers about those that actually changed."""
        changed = set()
        with self._lock:
            for k, v in fields.items():
                if k.startswith("_") or not hasattr(self, k):
                    raise AttributeError(k)
                if getattr(self, k) != v:
                    setattr(self, k, v)
                    changed.add(k)
        if changed:
            self._notify(frozenset(changed))
        return frozenset(changed)

    def note_input(self, usb_report: bytes):
        """Called for every input report: parses it, tracks battery and the rolling rate."""
        try:
            parsed = parse_input(usb_report)
        except ValueError:
            return
        now = time.monotonic()
        changed = set()
        with self._lock:
            self.last_input = parsed
            self._samples.append((now, parsed.lx, parsed.ly, parsed.rx, parsed.ry, parsed.l2, parsed.r2))
            for k, v in (("battery_pct", parsed.battery_pct), ("charging", parsed.charging),
                         ("charge_state", parsed.charge_state)):
                if getattr(self, k) != v:
                    setattr(self, k, v)
                    changed.add(k)
            st = self._stamps
            st.append(now)
            while st and now - st[0] > HZ_WINDOW:
                st.popleft()
            if now - self._hz_published >= HZ_PUBLISH_EVERY and len(st) > 1:
                hz = round((len(st) - 1) / max(now - st[0], 1e-6), 1)
                self._hz_published = now
                if hz != self.input_hz:
                    self.input_hz = hz
                    changed.add("input_hz")
        if changed:
            self._notify(frozenset(changed))

    def pop_samples(self) -> list:
        """Raw input samples (t, lx, ly, rx, ry, l2, r2) received since the last call (bounded buffer)."""
        with self._lock:
            out = list(self._samples)
            self._samples.clear()
        return out

    def note_output(self, l2: Optional[bytes] = None, r2: Optional[bytes] = None):
        """Called for every game output report; l2/r2 = 11-byte effects the report sets (None = not set)."""
        changed = set()
        with self._lock:
            self.out_reports_count += 1
            if l2 is not None or r2 is not None:
                old = self.last_output_triggers or (None, None)
                new = (bytes(l2) if l2 is not None else old[0], bytes(r2) if r2 is not None else old[1])
                if new != old:
                    self.last_output_triggers = new
                    changed.add("last_output_triggers")
        if changed:
            self._notify(frozenset(changed))

    def reset_link(self):
        """Controller lost: forget live values."""
        with self._lock:
            self._stamps.clear()
            self._hz_published = 0.0
            self._samples.clear()
            self.last_input = None
        self.update(input_hz=0.0)
