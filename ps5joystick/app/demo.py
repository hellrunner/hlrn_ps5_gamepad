"""FakeBridge: same interface as core Bridge, animated fake state for --demo (no hardware, no usbip)."""
import math
import threading
import time
from typing import Optional, Sequence, Tuple

from ps5joystick.core.device_state import DeviceState
from ps5joystick.core.haptics_engine import NullHapticsEngine
from ps5joystick.core.log import get_logger
from ps5joystick.core.reports import (BTN_CIRCLE, BTN_CROSS, BTN_L1, BTN_OPTIONS, BTN_R1, BTN_R3, BTN_TRIANGLE,
                                      TEST_EFFECTS, OutputPatch, usb_input_from_fields)
from ps5joystick.core.sticks import StickCal
from ps5joystick.core.test_programs import build_program, own_program
from ps5joystick.core.testengine import TestEngine, TestStatus

log = get_logger("demo")


class FakeBridge:
    def __init__(self):
        self._state = DeviceState(bt_connected=True, usb_attached=True, battery_pct=15, charging=False,
                                  charge_state=0, input_hz=250.0,
                                  last_output_triggers=(TEST_EFFECTS["tight"], TEST_EFFECTS["click"]))
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.override = (None, False, 1.0, None, None)
        self.cal: Tuple[StickCal, StickCal] = (StickCal(), StickCal())
        self.own = ("game", "game", 1.0)
        self.last_test = None
        self.last_patch: Optional[OutputPatch] = None
        self.restored = []
        self.engine = TestEngine(self._send, self._restore)
        self.haptics = NullHapticsEngine()   # no-op engine: logs what would be played

    @property
    def state(self) -> DeviceState:
        return self._state

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._state.update(bt_connected=True, usb_attached=True)
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self.engine.stop()
        self.haptics.shutdown()
        self._stop.set()
        self._state.update(bt_connected=False, usb_attached=False)
        self._state.reset_link()

    def set_override(self, lightbar_rgb: Optional[Sequence[int]] = None, triggers_off: bool = False,
                     trigger_scale: float = 1.0, player_brightness: Optional[int] = None,
                     player_leds: Optional[int] = None):
        self.override = (lightbar_rgb, triggers_off, trigger_scale, player_brightness, player_leds)

    hide_status = ("off", "")

    def set_hide_bt(self, on: bool):
        self.hide_status = ("on", "Игры видят только проводной геймпад.") if on else ("off", "")

    def release_hidden(self):
        self.hide_status = ("off", "")

    def attach_now(self) -> bool:
        return True

    def set_own_effects(self, l2: str = "game", r2: str = "game", scale: float = 1.0):
        self.own = (l2, r2, scale)

    def run_own_test(self, l2: str, r2: str, scale: float = 1.0, duration: float = 8.0) -> bool:
        self.engine.start(own_program(l2, r2, self._sim_triggers, scale, duration))
        return True

    def set_haptics(self, enabled: bool = True, gain_percent: float = 100.0, in_trigger_tests: bool = True):
        self.haptics.configure(enabled, gain_percent, in_trigger_tests)

    def set_stick_calibration(self, left: StickCal, right: StickCal):
        self.cal = (left, right)

    # tests: real engine, the "controller" just remembers what it was told
    def _send(self, patch: OutputPatch):
        self.last_patch = patch

    def _restore(self, touched):
        self.haptics.stop_all()
        self.restored.append(frozenset(touched))
        self.last_patch = None

    @staticmethod
    def _sim_triggers():
        """Simulated finger: 1.4 s pressed to ~80%, 0.8 s released, repeating."""
        v = 205 if (time.monotonic() % 2.2) < 1.4 else 0
        return (v, v)

    def run_test(self, kind: str, side: str = "both", duration: Optional[float] = None) -> bool:
        self.haptics.begin_session()
        prog = build_program(kind, side, duration, self._sim_triggers, self.haptics.session())
        self.last_test = kind
        log.info("demo: тест %s (%s), %.0f с", kind, side, prog.duration)
        self.engine.start(prog)
        return True

    def stop_tests(self):
        self.engine.stop()
        self.haptics.begin_session()
        self.haptics.stop_all()

    def test_status(self) -> Optional[TestStatus]:
        return self.engine.status()

    def test_trigger_effect(self, kind: str, duration: float = 5.0) -> bool:
        TEST_EFFECTS[kind]
        return self.run_test(kind, "both", duration)

    def power_off_controller(self) -> Tuple[bool, str]:
        log.info("demo: выключение геймпада пропущено")
        return True, "Демо-режим: геймпад не выключался"

    def _run(self):
        t0 = time.monotonic()
        while not self._stop.wait(0.016):
            t = time.monotonic() - t0
            # left stick: fast rotation along a slightly imperfect circle (flattened, with a small wobble)
            a = t * 3.2
            rad = 1.0 + 0.04 * math.sin(3 * a)
            lx = 127.5 + 118 * rad * math.cos(a)
            ly = 127.5 + 106 * rad * math.sin(a)
            # right stick: at rest, tiny noise and a small centre offset
            rx = 129 + round(math.sin(t * 40) * 0.8)
            ry = 126 + round(math.cos(t * 37) * 0.8)
            k = int(t * 2.5) % 12
            buttons = {1: BTN_CROSS, 3: BTN_CIRCLE, 5: BTN_TRIANGLE, 6: BTN_L1 | BTN_R1, 8: BTN_OPTIONS,
                       10: BTN_R3}.get(k, 0)
            hat = {0: 0, 2: 2, 4: 4, 7: 6, 9: 1}.get(k, 8)
            rep = usb_input_from_fields(
                lx=int(lx), ly=int(ly), rx=rx, ry=ry,
                l2=int(127 + 127 * math.sin(t * 1.3)), r2=int(127 + 127 * math.sin(t * 0.9 + 1.5)),
                hat=hat, buttons=buttons, battery_byte=0x01)
            self._state.note_input(rep)
