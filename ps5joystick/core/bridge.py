"""Bridge: real DualSense over Bluetooth <-> virtual wired DualSense over USB/IP.

Threads: watchdog (finds/reconnects the controller, owns attach/detach), BT reader (input reports),
USB/IP accept + per-client threads (Windows requests, game output), test engine (only while a test runs).
"""
import dataclasses
import threading
import time
from typing import Optional, Sequence, Tuple

from . import btpower, usbip_server
from .bt_transport import BTController, ControllerNotFound
from .device_state import DeviceState
from .haptics_engine import HapticsEngine
from .hider import Hider, HiderError
from .log import get_logger
from .reports import LIGHTBAR_RELEASE
from .reports import (EFFECT_LEN, FLAG0_L2, FLAG0_R2, FLAG0_RUMBLE, FLAG1_LIGHTBAR, FLAG1_MIC, FLAG1_PLAYER,
                      FLAG2_BRIGHT, OFF, TRIGGERS_OFF, USB_OUT_FLAGS0, USB_OUT_FLAGS1, USB_OUT_FLAGS2, USB_OUT_L2,
                      USB_OUT_LED_BRIGHT, USB_OUT_LEN, USB_OUT_MIC, USB_OUT_PLAYER, USB_OUT_R2, USB_OUT_RGB,
                      OutputPatch, apply_output_overrides, bt_input_to_usb, build_patch_output)
from .sticks import StickCal, apply_input_report
from .test_programs import GAME, build_program, own_program
from .testengine import TestEngine, TestStatus
from .usbip_server import VirtualDualSense

log = get_logger("bridge")

RETRY_INTERVAL = 2.0  # seconds between attempts to find the controller
OVERRIDE_REFRESH = 1.0  # seconds: re-send user overrides (lightbar / player LEDs) in case another app overwrote them
# After a test, fields the game never set are put back to these (the controller cannot be asked what it shows).
DEFAULT_RGB = (0, 70, 255)
DEFAULT_PLAYER_LEDS = 0x04   # player 1: centre LED


class Bridge:
    def __init__(self, auto_attach: bool = True, game_haptics: bool = False,
                 hider: Optional[Hider] = None):
        self._state = DeviceState()
        self._auto_attach = auto_attach
        # game_haptics: the virtual device also has the USB audio interfaces; the games' haptic channels 3-4 are
        # forwarded over BT (the layout is fixed at attach time - see apply_game_haptics)
        self._server = VirtualDualSense(on_output=self._on_game_output, get_feature=self._bt_get_feature,
                                        set_feature=self._bt_set_feature, on_attached=self._on_attached,
                                        game_haptics=game_haptics,
                                        on_speaker=lambda data: self.haptics.feed_game_audio(data),
                                        on_interface=self._on_interface)
        self._bt: Optional[BTController] = None
        self._bt_lock = threading.RLock()
        # hide the Bluetooth pad from games: wanted?, what came of it ("off" | "on" | "wait" | "error", text)
        self.hider = hider or Hider()
        self._hide_lock = threading.Lock()
        self._hide_wanted = False
        self.hide_status: Tuple[str, str] = ("off", "")
        self._lost = threading.Event()
        self._stop = threading.Event()
        self._watchdog: Optional[threading.Thread] = None
        self._running = False
        self._warned_missing = False
        # overrides (default = pure pass-through)
        self._ov_lock = threading.Lock()
        self._ov_rgb: Optional[Tuple[int, int, int]] = None
        self._ov_off = False
        self._ov_scale = 1.0
        self._ov_pbright: Optional[int] = None
        self._ov_pleds: Optional[int] = None
        # optional stick calibration of the forwarded input (disabled = byte-exact pass-through)
        self._cal: Tuple[StickCal, StickCal] = (StickCal(), StickCal())
        # what the game last asked for (to re-apply when overrides change / after tests)
        self._game_triggers: Tuple[Optional[bytes], Optional[bytes]] = (None, None)  # (L2, R2)
        self._game_rgb: Optional[bytes] = None
        self._game_player: Optional[int] = None
        self._game_bright: Optional[int] = None
        self._game_mic: Optional[int] = None
        self.engine = TestEngine(self._test_send, self._test_restore)
        # own trigger effects of the active profile: (L2 kind, R2 kind, strength). A second engine, so a test can run on
        # top. Lock order: own_engine -> engine, never the other way round (the test side only reads _own_sides).
        self.own_engine = TestEngine(self._own_send, lambda touched: None)
        self._own: Tuple[str, str, float] = (GAME, GAME, 1.0)
        self._own_sides: frozenset = frozenset()
        # HD haptics (0x32 stream); writes through the same BTController lock/seq as the 0x31 output
        self.haptics = HapticsEngine(self._haptics_writer)

    @property
    def state(self) -> DeviceState:
        return self._state

    # ------------------------------------------------------------ lifecycle
    def start(self):
        """Start the USB/IP server and the watchdog. Raises OSError if port 3240 is busy."""
        if self._running:
            return
        self._stop.clear()
        self._server.start()
        self._running = True
        self._start_own()
        self._watchdog = threading.Thread(target=self._watchdog_loop, name="watchdog", daemon=True)
        self._watchdog.start()

    def stop(self):
        if not self._running:
            return
        self._running = False
        log.info("Остановка, отключаю виртуальный геймпад…")
        self._stop.set()
        self._lost.set()
        self.own_engine.stop(restore=False)
        self.engine.stop()  # restores whatever a test touched, while the BT link is still open
        self.haptics.shutdown()  # fade out + silent frames, no stuck buzz
        if self._watchdog:
            self._watchdog.join(timeout=10)
        self._send_triggers_off()
        usbip_server.detach()
        self._server.stop()
        self._drop_bt()
        self.release_hidden()
        self._state.update(usb_attached=False, bt_connected=False)
        self._state.reset_link()

    # ------------------------------------------------------------ hiding the Bluetooth pad
    def set_hide_bt(self, on: bool):
        """Games see only the virtual wired pad. Works at once and on every connection; stop() makes the pad visible."""
        self._hide_wanted = bool(on)
        if on:
            self._hide_now()
        else:
            self.release_hidden()

    def _hide_now(self):
        with self._bt_lock:
            path = self._bt.path if self._bt is not None else None
        with self._hide_lock:
            if not self._hide_wanted:
                return
            if path is None:
                if self.hide_status[0] != "on":      # once hidden it stays hidden while the pad is off
                    self.hide_status = ("wait", "Спрячется, когда геймпад подключится.")
                return
            try:
                note = self.hider.hide(path)
                self.hide_status = ("wait", note) if note else ("on", "Игры видят только проводной геймпад.")
            except HiderError as e:
                log.warning("%s", e)
                self.hide_status = ("error", str(e))

    def release_hidden(self):
        """Everybody sees the Bluetooth pad again (also called when Windows shuts down)."""
        with self._hide_lock:
            if self.hide_status[0] == "off":
                return
            ok = self.hider.restore()
            self.hide_status = ("off", "") if ok else ("error", "Не удалось вернуть геймпад. Перезапусти программу.")

    # ------------------------------------------------------------ overrides
    def set_override(self, lightbar_rgb: Optional[Sequence[int]] = None, triggers_off: bool = False,
                     trigger_scale: float = 1.0, player_brightness: Optional[int] = None,
                     player_leds: Optional[int] = None):
        """Change how game output is altered before it reaches the controller.

        Defaults mean pure pass-through. lightbar_rgb=(r,g,b) forces the lightbar colour;
        triggers_off=True forces both triggers off; trigger_scale in 0..1.5 scales effect strength
        (0 = off); player_brightness 0 high / 1 mid / 2 low and player_leds bitmask (0..31) force the player
        LEDs (None = as the game). Applies to the next game report and is re-sent immediately from the last
        known game state.
        """
        rgb = None
        if lightbar_rgb is not None:
            rgb = tuple(max(0, min(255, int(x))) for x in lightbar_rgb)
            if len(rgb) != 3:
                raise ValueError("lightbar_rgb must have 3 components")
        scale = max(0.0, min(1.5, float(trigger_scale)))
        pb = None if player_brightness is None else max(0, min(2, int(player_brightness)))
        pl = None if player_leds is None else int(player_leds) & 0x1F
        with self._ov_lock:
            self._ov_rgb, self._ov_off, self._ov_scale = rgb, bool(triggers_off), scale
            self._ov_pbright, self._ov_pleds = pb, pl
        self._reapply()

    def set_own_effects(self, l2: str = GAME, r2: str = GAME, scale: float = 1.0):
        """Own trigger effects instead of the game's: a kind from OWN_KINDS, "off" (free travel) or "game" (not touched).
        They run until changed; a test on the same trigger goes first. KeyError for an unknown kind."""
        new = (l2, r2, max(0.0, min(1.5, float(scale))))
        if new == self._own:
            return
        own_program(l2, r2, None)   # raises before anything is changed
        before = self._own_sides
        self.own_engine.stop(restore=False)
        self._own = new
        self._own_sides = frozenset(s for s, k in (("l2", l2), ("r2", r2)) if k != GAME)
        self._release_own(before - self._own_sides)
        if self._running:
            self._start_own()

    def _start_own(self):
        if self._own_sides:
            l2, r2, scale = self._own
            self.own_engine.start(own_program(l2, r2, self._live_triggers, scale))

    def _own_send(self, patch: OutputPatch):
        busy = self.engine.touched_now()
        patch = dataclasses.replace(patch, **{s: None for s in ("l2", "r2") if s in busy})
        with self._bt_lock:
            bt = self._bt
        if bt is not None and patch.touched():   # no controller: keep running, it goes on after a reconnect
            bt.send_output(build_patch_output(patch))

    def _release_own(self, sides):
        """These triggers go back to what the game last asked for (or free)."""
        sides = set(sides) - self.engine.touched_now()
        with self._bt_lock:
            bt = self._bt
        if not sides or bt is None:
            return
        l2, r2 = self._game_triggers
        try:
            bt.send_output(self._pipeline(build_patch_output(OutputPatch(
                l2=(l2 or bytes(OFF)) if "l2" in sides else None, r2=(r2 or bytes(OFF)) if "r2" in sides else None))))
        except OSError:
            pass

    def run_own_test(self, l2: str, r2: str, scale: float = 1.0, duration: float = 8.0) -> bool:
        """Try the own effects for a few seconds, as a normal test. False if no controller."""
        prog = own_program(l2, r2, self._live_triggers, scale, duration)
        with self._bt_lock:
            bt = self._bt
        if bt is None:
            return False
        self.haptics.begin_session()
        self.engine.start(prog)
        return True

    def set_stick_calibration(self, left: StickCal, right: StickCal):
        """Calibration of the input forwarded to the virtual device (disabled = unchanged)."""
        self._cal = (left, right)

    def set_haptics(self, enabled: bool = True, gain_percent: float = 100.0, in_trigger_tests: bool = True):
        """HD-haptics settings: global on/off, intensity 0..150 %, haptics inside the trigger tests."""
        self.haptics.configure(enabled, gain_percent, in_trigger_tests)

    @property
    def game_haptics(self) -> bool:
        return self._server.game_haptics

    def apply_game_haptics(self, on: bool):
        """Switch the virtual device layout (HID only <-> with USB audio). Blocking (~2-3 s): detaches ONLY our own
        usbip port (never --all) and attaches again, so Windows sees the new device. Call from a worker thread."""
        on = bool(on)
        self._server.set_game_haptics(on)
        self.haptics.game.clear()
        done = usbip_server.detach_own(self._server.host, self._server.port)
        log.info("Хаптика из игр: %s, отключены порты %s", "вкл" if on else "выкл", done or "—")
        with self._bt_lock:
            have_bt = self._bt is not None
        if have_bt and self._auto_attach and self._running:
            usbip_server.attach(self._server.host, self._server.port)

    def attach_now(self) -> bool:
        """The driver has just been installed: plug the virtual gamepad in without a restart. Blocking."""
        with self._bt_lock:
            have_bt = self._bt is not None
        if have_bt and self._running and self._auto_attach and not self._state.usb_attached:
            usbip_server.attach(self._server.host, self._server.port)
            time.sleep(1.0)
        return self._state.usb_attached

    def _haptics_writer(self):
        with self._bt_lock:
            return self._bt

    # ------------------------------------------------------------ tests
    def _live_triggers(self):
        """Live analog (L2, R2) 0..255 from the last input report (0, 0 when none)."""
        inp = self._state.last_input
        return (inp.l2, inp.r2) if inp is not None else (0, 0)

    def run_test(self, kind: str, side: str = "both", duration: Optional[float] = None) -> bool:
        """Start a test program (replaces the running one). False if no controller. KeyError: unknown kind."""
        with self._bt_lock:
            bt = self._bt
        self.haptics.begin_session()   # a new test: fade out the previous one's voices, ignore its late calls
        prog = build_program(kind, side, duration, self._live_triggers, self.haptics.session())
        if bt is None:
            return False
        self.engine.start(prog)
        return True

    def stop_tests(self):
        """Stop whatever test is running right now (also HD haptics) and restore the controller."""
        self.engine.stop()
        self.haptics.begin_session()
        self.haptics.stop_all()

    def test_status(self) -> Optional[TestStatus]:
        return self.engine.status()

    def test_trigger_effect(self, kind: str, duration: float = 5.0) -> bool:
        """Old API: test effect ("tight" / "click") on both triggers; after `duration` s it is restored.
        Returns False if no controller is connected. Raises KeyError for an unknown kind."""
        if kind not in ("tight", "click"):
            raise KeyError(kind)
        return self.run_test(kind, "both", duration)

    def _test_send(self, patch: OutputPatch):
        with self._bt_lock:
            bt = self._bt
        if bt is None:
            self.engine.stop(restore=False)
            self.haptics.shutdown()
            return
        if self.haptics.is_streaming() and patch.rumble is not None:
            # rumble valid bits in 0x31 flag0 may take the actuators out of audio mode while haptics play
            patch = dataclasses.replace(patch, rumble=None)
        if not patch.touched():
            return   # nothing to write (HD-haptics tests drive no 0x31 fields)
        if not bt.send_output(build_patch_output(patch)):
            log.warning("Тест: запись на геймпад не удалась")

    def _test_restore(self, touched):
        """Test ended/stopped: put back what it touched (game's last state, user override, or defaults)."""
        self.haptics.stop_all()
        if not touched:
            return
        if "rumble" in touched and self.haptics.is_streaming():
            self.haptics.shutdown(0.5)   # rumble bits of 0x31 flag0 only once the stream (silent tail) is over
        with self._bt_lock:
            bt = self._bt
        if bt is None:
            return
        l2, r2 = self._game_triggers
        touched = touched - self._own_sides   # the profile's own effect comes back by itself within KEEPALIVE
        patch = OutputPatch(
            l2=(l2 or bytes(OFF)) if "l2" in touched else None,
            r2=(r2 or bytes(OFF)) if "r2" in touched else None,
            rumble=(0, 0) if "rumble" in touched else None,
            rgb=tuple(self._game_rgb or DEFAULT_RGB) if "rgb" in touched else None,
            player_leds=(self._game_player if self._game_player is not None else DEFAULT_PLAYER_LEDS)
            if "player" in touched else None,
            led_brightness=(self._game_bright or 0) if "brightness" in touched else None,
            mic_led=(self._game_mic or 0) if "mic" in touched else None)
        try:
            bt.send_output(self._pipeline(build_patch_output(patch)))
        except OSError:
            pass

    def _pipeline(self, usb_report: bytes) -> bytes:
        with self._ov_lock:
            rgb, off, scale = self._ov_rgb, self._ov_off, self._ov_scale
            pb, pl = self._ov_pbright, self._ov_pleds
        return apply_output_overrides(usb_report, rgb, off, scale, pb, pl)

    def _reapply(self):
        """Re-send the last known game triggers/lightbar/player LEDs through the pipeline."""
        with self._bt_lock:
            bt = self._bt
        if bt is None:
            return
        with self._ov_lock:
            active = (self._ov_rgb is not None or self._ov_off or self._ov_scale != 1.0
                      or self._ov_pbright is not None or self._ov_pleds is not None)
        l2, r2 = (None if s in self._own_sides else e for s, e in zip(("l2", "r2"), self._game_triggers))
        if not active and l2 is None and r2 is None and self._game_rgb is None:
            return
        rep = bytearray(USB_OUT_LEN)
        rep[0] = 0x02
        if r2 is not None:
            rep[USB_OUT_FLAGS0] |= FLAG0_R2
            rep[USB_OUT_R2:USB_OUT_R2 + EFFECT_LEN] = r2
        if l2 is not None:
            rep[USB_OUT_FLAGS0] |= FLAG0_L2
            rep[USB_OUT_L2:USB_OUT_L2 + EFFECT_LEN] = l2
        if self._game_rgb is not None:
            rep[USB_OUT_FLAGS1] |= FLAG1_LIGHTBAR
            rep[USB_OUT_RGB:USB_OUT_RGB + 3] = self._game_rgb
        if self._game_player is not None:
            rep[USB_OUT_FLAGS1] |= FLAG1_PLAYER
            rep[USB_OUT_PLAYER] = self._game_player
        if self._game_bright is not None:
            rep[USB_OUT_FLAGS2] |= FLAG2_BRIGHT
            rep[USB_OUT_LED_BRIGHT] = self._game_bright
        bt.send_output(self._pipeline(bytes(rep)))

    def power_off_controller(self) -> Tuple[bool, str]:
        """Switch the Bluetooth controller off (triggers off, rumble 0, then BT disconnect). Returns (ok, message).
        The watchdog then simply goes to "waiting for controller"."""
        with self._bt_lock:
            bt = self._bt
        if bt is None:
            return False, "Геймпад не подключён"
        self.engine.stop()
        self.haptics.shutdown()
        try:
            bt.send_output(build_patch_output(OutputPatch(l2=bytes(OFF), r2=bytes(OFF), rumble=(0, 0))))
            addr = btpower.mac_from_pairing_report(bt.get_feature_raw(0x09))
        except OSError as e:
            return False, f"Ошибка связи с геймпадом: {e}"
        if addr is None:
            return False, "Не удалось узнать Bluetooth-адрес геймпада"
        log.info("Выключаю геймпад %s", btpower.format_mac(addr))
        return btpower.disconnect_device(addr)

    # ------------------------------------------------------------ game output / feature callbacks
    def _on_game_output(self, data: bytes):
        d = bytes(data).ljust(USB_OUT_LEN, b"\0")
        f0, f1 = d[USB_OUT_FLAGS0], d[USB_OUT_FLAGS1]
        r2 = d[USB_OUT_R2:USB_OUT_R2 + EFFECT_LEN] if f0 & FLAG0_R2 else None
        l2 = d[USB_OUT_L2:USB_OUT_L2 + EFFECT_LEN] if f0 & FLAG0_L2 else None
        if r2 is not None or l2 is not None:
            self._game_triggers = (l2 if l2 is not None else self._game_triggers[0],
                                   r2 if r2 is not None else self._game_triggers[1])
        if f1 & FLAG1_LIGHTBAR:
            self._game_rgb = d[USB_OUT_RGB:USB_OUT_RGB + 3]
        if f1 & FLAG1_PLAYER:
            self._game_player = d[USB_OUT_PLAYER] & 0x1F
        if d[USB_OUT_FLAGS2] & FLAG2_BRIGHT:
            self._game_bright = d[USB_OUT_LED_BRIGHT] & 3
        if f1 & FLAG1_MIC:
            self._game_mic = d[USB_OUT_MIC] & 3
        self._state.note_output(l2, r2)
        with self._bt_lock:
            bt = self._bt
        if bt is not None:
            bt.send_output(self._pipeline(self._mask_for_test(data)))

    def _mask_for_test(self, data: bytes) -> bytes:
        """While a test or the profile's own effects drive some fields, the game's writes to those fields are held back
        (not lost: the game's last value is restored afterwards). Nothing running = the very same object."""
        touched = self.engine.touched_now() | self._own_sides
        if not touched:
            return data
        d = bytearray(bytes(data).ljust(USB_OUT_LEN, b"\0"))
        if "l2" in touched:
            d[USB_OUT_FLAGS0] &= ~FLAG0_L2
        if "r2" in touched:
            d[USB_OUT_FLAGS0] &= ~FLAG0_R2
        if "rumble" in touched:
            d[USB_OUT_FLAGS0] &= ~FLAG0_RUMBLE
        if "rgb" in touched:
            d[USB_OUT_FLAGS1] &= ~FLAG1_LIGHTBAR
        if "player" in touched:
            d[USB_OUT_FLAGS1] &= ~FLAG1_PLAYER
        if "brightness" in touched:
            d[USB_OUT_FLAGS2] &= ~FLAG2_BRIGHT
        if "mic" in touched:
            d[USB_OUT_FLAGS1] &= ~FLAG1_MIC
        return bytes(d)

    def _bt_get_feature(self, rid: int):
        with self._bt_lock:
            bt = self._bt
        return bt.get_feature_raw(rid) if bt else None

    def _bt_set_feature(self, data: bytes) -> bool:
        with self._bt_lock:
            bt = self._bt
        return bt.set_feature(data) if bt else False

    def _on_interface(self, itf: int, alt: int):
        """Windows opened / closed the virtual speaker (alt 1 / 0): no stream - no stale audio."""
        if itf == 1:
            log.info("Виртуальный динамик DualSense: %s", "открыт (игра/Windows пишет звук)" if alt else "закрыт")
            if not alt:
                self.haptics.game.clear()

    def _on_attached(self, attached: bool):
        self._state.update(usb_attached=attached)
        if not attached:
            self.haptics.game.clear()
            self.engine.stop()
            self.haptics.stop_all()
            self._send_triggers_off()  # virtual device gone: don't leave effects on the controller

    def _send_triggers_off(self):
        with self._bt_lock:
            bt = self._bt
        if bt is None:
            return
        try:
            bt.send_output(TRIGGERS_OFF)
        except OSError:
            pass

    # ------------------------------------------------------------ BT connection
    def _drop_bt(self):
        with self._bt_lock:
            bt, self._bt = self._bt, None
        if bt is not None:
            bt.close()

    def _connect(self) -> bool:
        try:
            bt = BTController(quiet=self._warned_missing)
        except ControllerNotFound:
            if not self._warned_missing:
                log.info("Буду искать геймпад каждые %d с…", int(RETRY_INTERVAL))
            self._warned_missing = True
            return False
        self._warned_missing = False
        with self._bt_lock:
            self._bt = bt
        self._lost.clear()
        self._hide_now()      # before the virtual one appears, so a game never sees two
        bt.send_output(TRIGGERS_OFF)  # clean state: no leftover trigger effects
        bt.send_output(LIGHTBAR_RELEASE)  # take the lightbar over from the firmware (else RGB may be ignored)
        log.info("Геймпад по Bluetooth открыт (%s)",
                 "игры его не увидят" if bt.exclusive else "НЕ эксклюзивно: игра может увидеть и BT-геймпад тоже")
        self._server.clear_feature_cache()
        self._server.prime_feature(0x05, bt.get_feature_raw(0x05))  # also switches BT to full 0x31 reports
        self._game_triggers, self._game_rgb = (None, None), None
        self._game_player = self._game_bright = self._game_mic = None
        self._state.update(bt_connected=True, last_error=None)
        threading.Thread(target=self._bt_reader, args=(bt,), name="bt-reader", daemon=True).start()
        if self._auto_attach:
            threading.Thread(target=usbip_server.attach, name="usbip-attach", daemon=True).start()
        self._next_reapply = 0.0   # user overrides go out right away, not only with the next game report
        return True

    def _override_active(self) -> bool:
        with self._ov_lock:
            return (self._ov_rgb is not None or self._ov_off or self._ov_scale != 1.0
                    or self._ov_pbright is not None or self._ov_pleds is not None)

    def _keep_overrides(self):
        """Re-send the user's overrides every OVERRIDE_REFRESH s: another program holding the controller
        (Steam Input, etc.) may overwrite lightbar/player LEDs. Skipped while a test drives the outputs."""
        now = time.monotonic()
        if now < getattr(self, "_next_reapply", 0.0):
            return
        self._next_reapply = now + OVERRIDE_REFRESH
        if self._override_active() and not self.engine.touched_now():
            try:
                self._reapply()
            except OSError:
                pass

    def _bt_reader(self, bt: BTController):
        while not self._stop.is_set():
            try:
                r = bt.read_input()
            except OSError as e:
                if bt is self._bt and not self._stop.is_set():
                    log.info("Потеряна связь с геймпадом: %s", e)
                    self._state.update(last_error=str(e))
                    self._lost.set()
                return
            usb = bt_input_to_usb(r)
            if usb is None:
                continue
            self._server.push_input(apply_input_report(usb, *self._cal))
            self._state.note_input(usb)  # diagnostics always see the raw values

    def _on_lost(self):
        self._lost.clear()
        self.engine.stop(restore=False)
        self.haptics.shutdown()
        self._state.update(bt_connected=False)
        self._state.reset_link()
        self._drop_bt()
        self._server.drop_client()
        usbip_server.detach()
        self._server.reset_input()
        self._state.update(usb_attached=False)

    def _watchdog_loop(self):
        while not self._stop.is_set():
            try:
                if self._bt is None:
                    if not self._connect():
                        self._stop.wait(RETRY_INTERVAL)
                else:
                    if self._lost.wait(0.5) and not self._stop.is_set():
                        self._on_lost()
                    else:
                        self._keep_overrides()
            except Exception as e:  # keep the watchdog alive no matter what
                log.exception("Сбой в watchdog: %s", e)
                if not self._state.bt_connected:
                    self._drop_bt()
                self._state.update(last_error=str(e))
                self._stop.wait(RETRY_INTERVAL)
