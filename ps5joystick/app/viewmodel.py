"""Bridge between the core (threads) and Qt: polls DeviceState ~15 Hz on the UI thread and emits signals.

Core threads never touch widgets; the UI only reads snapshots and sends commands through this object.
"""
import threading
import time
from typing import Optional, Tuple

from PySide6.QtCore import QObject, QTimer, Signal

from ps5joystick.core.device_state import DeviceState
from ps5joystick.core.log import get_logger

from ps5joystick.core.sticks import StickCal

from ps5joystick.core import driver

from . import profiles
from .settings_store import SettingsStore

log = get_logger("app")

POLL_MS = 66
PROFILE_MS = 2000

_EFFECT_NAMES = {0x00: "Выкл", 0x05: "Выкл", 0x01: "Упор", 0x02: "Секция", 0x21: "Обратная связь",
                 0x22: "Лук", 0x23: "Галоп", 0x25: "Курок", 0x26: "Вибрация", 0x27: "Машина"}
_PLAYER_BRIGHT = {"game": None, "high": 0, "mid": 1, "low": 2}


def effect_name(effect: Optional[bytes]) -> str:
    """Human name of an 11-byte trigger effect from the game (mode byte)."""
    if not effect:
        return "Выкл"
    mode = effect[0]
    return _EFFECT_NAMES.get(mode, f"Неизвестно 0x{mode:02X}")


def charge_color(pct: int) -> Tuple[int, int, int]:
    """green (100) -> amber (50) -> red (0), piecewise linear."""
    green, amber, red = (46, 204, 113), (243, 156, 18), (231, 76, 60)
    pct = max(0, min(100, pct))
    a, b, t = (red, amber, pct / 50.0) if pct < 50 else (amber, green, (pct - 50) / 50.0)
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


class ViewModel(QObject):
    updated = Signal(object)       # DeviceState snapshot, ~15 Hz
    lowBattery = Signal(int)       # emitted once when battery drops below the threshold
    pausedChanged = Signal(bool)
    settingsChanged = Signal()
    profileChanged = Signal(str)   # name of the active profile, "" = common settings
    testStarted = Signal(str, int)  # kind, seconds
    driverProgress = Signal(str, int)  # what is going on, percent (-1 = unknown)
    driverDone = Signal(bool, str)     # installed?, text for the user
    hiderProgress = Signal(str, int)   # the same for HidHide
    hiderDone = Signal(bool, str)
    gameHapticsMessage = Signal(str)   # progress / result text of the game-haptics toggle and test sound

    def __init__(self, bridge, store: SettingsStore, demo: bool = False, parent=None):
        super().__init__(parent)
        self.bridge = bridge
        self.store = store
        self.demo = demo
        self.paused = False
        self.snap: DeviceState = bridge.state.snapshot()
        self._low_notified = False
        self._last_battery = None
        self._timer = QTimer(self)
        self._timer.setInterval(POLL_MS)
        self._timer.timeout.connect(self._poll)
        self.profile: Optional[str] = None      # exe of the active profile
        self._profiles = profiles.clean(store.get("profiles"))
        self._ptimer = QTimer(self)
        self._ptimer.setInterval(PROFILE_MS)
        self._ptimer.timeout.connect(self.check_profile)

    # ---------------------------------------------------------------- lifecycle
    def start(self) -> Optional[str]:
        """Start polling and the bridge. Returns an error text if the bridge could not start."""
        self.apply_overrides()
        self.bridge.set_hide_bt(bool(self.store.get("hide_bt")))
        err = None
        try:
            self.bridge.start()
        except OSError as e:
            err = str(e)
            log.error("Мост не запустился: %s", e)
        self._timer.start()
        self._ptimer.start()
        self.check_profile()
        self._poll()
        return err

    def shutdown(self):
        self._timer.stop()
        self._ptimer.stop()
        try:
            self.bridge.stop()
        except Exception as e:  # never block exit
            log.error("Ошибка при остановке моста: %s", e)

    def _poll(self):
        self.snap = snap = self.bridge.state.snapshot()
        pct = snap.battery_pct
        if snap.bt_connected and pct is not None:
            thr = self.store.get("low_battery_threshold")
            if pct >= thr or snap.charging:
                self._low_notified = False
            elif not self._low_notified:
                self._low_notified = True
                self.lowBattery.emit(pct)
            if pct != self._last_battery:
                self._last_battery = pct
                if self.effective("lightbar_mode") == "battery":
                    self.apply_overrides()
        self.updated.emit(snap)

    # ---------------------------------------------------------------- profiles
    def profiles(self):
        return self._profiles

    def profile_name(self) -> str:
        return self._profiles[self.profile]["name"] if self.profile in self._profiles else ""

    def effective(self, key: str):
        """The setting in force now: the active profile's, else the common one."""
        return profiles.overrides(self._profiles.get(self.profile)).get(key, self.store.get(key))

    def own_effects(self):
        """(L2, R2) effects the active profile puts instead of the game's; ("game", "game") = none."""
        return profiles.overrides(self._profiles.get(self.profile)).get("own_effects", ("game", "game"))

    def try_profile(self, exe: str) -> bool:
        """Feel a profile's own effects now, without the game. False when no controller."""
        p = self._profiles[exe]
        ok = self.bridge.run_own_test(p["trigger_l2"], p["trigger_r2"], p["trigger_scale"] / 100.0)
        if ok:
            self.testStarted.emit("own", 8)
        return ok

    def open_programs(self):
        return [("game.exe", "Моя игра")] if self.demo else profiles.open_programs()

    def check_profile(self):
        """Which game is running? Without profiles nothing is scanned."""
        running, front = (set(), None)
        if self.demo:
            running = {"eldenring.exe"}
        elif any(p["enabled"] for p in self._profiles.values()):
            running, front = profiles.scan()
        now = profiles.pick(self._profiles, running, front, self.profile)
        if now != self.profile:
            self.profile = now
            log.info("Профиль: %s", self.profile_name() or "общие настройки")
            self.apply_overrides()
            self.profileChanged.emit(self.profile_name())

    def _save_profiles(self):
        self.store.set("profiles", self._profiles)
        self.check_profile()
        self.apply_overrides()
        self.settingsChanged.emit()

    def add_profile(self, exe: str, name: str):
        exe = exe.lower()
        if exe not in self._profiles:
            self._profiles[exe] = dict(profiles.NEW, name=name, lightbar_color=list(profiles.NEW["lightbar_color"]))
            self._save_profiles()

    def set_profile(self, exe: str, key: str, value):
        self._profiles[exe][key] = value
        self._save_profiles()

    def remove_profile(self, exe: str):
        if self._profiles.pop(exe, None) is not None:
            self._save_profiles()

    # ---------------------------------------------------------------- commands
    def apply_overrides(self):
        """Push the user's overrides to the bridge. Defaults (game/game/100%) = pure pass-through."""
        s = self.store
        get = self.effective
        mode = get("lightbar_mode")
        rgb = None
        if mode == "color":
            rgb = tuple(get("lightbar_color"))
        elif mode == "battery":
            pct = self.snap.battery_pct if self.snap.battery_pct is not None else 100
            rgb = charge_color(pct)
        pleds = s.get("player_led_mask") if s.get("player_led_mode") == "custom" else None
        try:
            self.bridge.set_own_effects(*self.own_effects(), get("trigger_scale") / 100.0)
            self.bridge.set_override(lightbar_rgb=rgb, triggers_off=get("trigger_mode") == "off",
                                     trigger_scale=get("trigger_scale") / 100.0,
                                     player_brightness=_PLAYER_BRIGHT.get(s.get("player_led_brightness")),
                                     player_leds=pleds)
        except OSError as e:
            log.error("Не удалось применить настройки: %s", e)
        self.bridge.set_stick_calibration(*self.stick_cal())
        self.apply_haptics()

    def apply_haptics(self):
        """Push the HD-haptics settings (on/off, intensity, in trigger tests) to the bridge; touches nothing else."""
        s = self.store
        self.bridge.set_haptics(bool(s.get("haptics_enabled")), float(s.get("haptics_gain")),
                                bool(s.get("haptics_in_triggers")))

    def stick_cal(self):
        """(left, right) StickCal from the settings (disabled unless the user turned it on)."""
        s = self.store
        en = bool(s.get("stick_cal_enabled"))

        def make(key):
            cx, cy = s.get(key)
            return StickCal(en, int(cx), int(cy), float(s.get("stick_deadzone")), float(s.get("stick_range")),
                            bool(s.get("stick_radial")))
        return make("stick_cal_left"), make("stick_cal_right")

    def set_setting(self, key: str, value, apply: bool = True):
        self.store.set(key, value)
        if apply:
            self.apply_overrides()
        self.settingsChanged.emit()

    def set_haptics_setting(self, key: str, value):
        """Change one haptics setting (haptics_enabled / haptics_gain / haptics_in_triggers) and apply it."""
        self.set_setting(key, value, apply=False)
        self.apply_haptics()

    def set_paused(self, paused: bool):
        if paused == self.paused:
            return
        self.paused = paused
        try:
            if paused:
                self.bridge.stop()
            else:
                self.bridge.start()
        except OSError as e:
            log.error("Пауза/возобновление не удалось: %s", e)
            self.paused = not paused
        self.pausedChanged.emit(self.paused)

    def test_trigger(self, kind: str) -> bool:
        ok = self.bridge.test_trigger_effect(kind, 5.0)
        if ok:
            self.testStarted.emit(kind, 5)
        return ok

    def run_test(self, kind: str, side: str = "both") -> bool:
        """Start a test of its own length (5 s, pistol and machine gun 8 s). False when no controller."""
        try:
            ok = self.bridge.run_test(kind, side)
        except (KeyError, ValueError) as e:
            log.error("Неизвестный тест %s: %s", kind, e)
            return False
        if ok:
            self.testStarted.emit(kind, 5)
        return ok

    def stop_tests(self):
        self.bridge.stop_tests()

    def test_status(self):
        return self.bridge.test_status()

    def power_off(self):
        """Power the controller off. Returns (ok, message)."""
        try:
            return self.bridge.power_off_controller()
        except Exception as e:  # never crash the UI
            log.error("Выключение геймпада: %s", e)
            return False, f"Не удалось выключить геймпад: {e}"

    def set_game_haptics(self, on: bool):
        """Settings toggle: store the choice and re-attach OUR virtual gamepad with / without the USB audio part
        (in the background; only our own usbip port is detached)."""
        self.set_setting("game_haptics", bool(on), apply=False)
        if self.demo:
            self.gameHapticsMessage.emit("Демо-режим: виртуальный геймпад не переподключается.")
            return
        self.gameHapticsMessage.emit("Переподключаю виртуальный геймпад…")

        def work():
            try:
                self.bridge.apply_game_haptics(bool(on))
                self.gameHapticsMessage.emit(
                    "Готово. Windows видит звуковое устройство DualSense." if on else "Готово. Звуковое устройство убрано.")
            except Exception as e:  # never crash the UI
                log.error("Переключение хаптики из игр: %s", e)
                self.gameHapticsMessage.emit(f"Не удалось переподключить: {e}")
        threading.Thread(target=work, name="game-haptics-toggle", daemon=True).start()

    def test_game_haptics(self):
        """Settings button: test tone through the Windows audio endpoint of the virtual DualSense (background)."""
        if self.demo:
            self.gameHapticsMessage.emit("Демо-режим: звук не играется.")
            return
        self.gameHapticsMessage.emit("Играю тест (≈2 с): левая, правая, обе…")

        def work():
            from ps5joystick.core import audio_test
            try:
                ok, msg = audio_test.play_test_tone()
            except Exception as e:
                ok, msg = False, str(e)
            self.gameHapticsMessage.emit(msg if ok else f"Тест не удался: {msg}")
        threading.Thread(target=work, name="game-haptics-test", daemon=True).start()

    # ---------------------------------------------------------------- driver
    def install_driver(self):
        """Download, check and install usbip-win2 in the background."""
        self._driver_cancel = cancel = threading.Event()
        if self.demo:
            self.driverDone.emit(False, "Демо-режим: драйвер не ставится.")
            return

        def work():
            try:
                driver.install(self.driverProgress.emit, cancel)
            except driver.DriverError as e:
                self.driverDone.emit(False, str(e))
                return
            except Exception as e:  # never crash the UI
                log.exception("Установка драйвера: %s", e)
                self.driverDone.emit(False, f"Не удалось установить драйвер: {e}")
                return
            self.driverProgress.emit("Подключаю геймпад", -1)
            time.sleep(4)      # the installer restarts USB hubs, a Bluetooth dongle needs a moment
            try:
                ok = self.bridge.attach_now()
            except Exception as e:
                log.error("Подключение после установки драйвера: %s", e)
                ok = False
            self.driverDone.emit(True, "Драйвер установлен, геймпад уже виден играм. Если что-то не так, перезагрузи "
                                       "компьютер." if ok else
                                 "Драйвер установлен. Перезагрузи компьютер, чтобы он заработал.")
        threading.Thread(target=work, name="driver-install", daemon=True).start()

    def install_hider(self):
        """Download, check and install HidHide in the background, then switch the hiding on."""
        self._driver_cancel = cancel = threading.Event()
        if self.demo:
            self.hiderDone.emit(False, "Демо-режим: драйвер не ставится.")
            return

        def work():
            try:
                driver.install_hider(self.hiderProgress.emit, cancel)
            except driver.DriverError as e:
                self.hiderDone.emit(False, str(e))
                return
            except Exception as e:  # never crash the UI
                log.exception("Установка HidHide: %s", e)
                self.hiderDone.emit(False, f"Не удалось установить HidHide: {e}")
                return
            self.hiderDone.emit(True, "")
        threading.Thread(target=work, name="hider-install", daemon=True).start()

    def set_hide_bt(self, on: bool):
        self.set_setting("hide_bt", bool(on), apply=False)
        # in the background: the driver may be busy for a second
        threading.Thread(target=self.bridge.set_hide_bt, args=(bool(on),), name="hide-bt", daemon=True).start()

    def cancel_driver(self):
        self._driver_cancel.set()

    def detach_virtual(self):
        """Detach the virtual gamepad (usbip detach --all) in the background."""
        if self.demo:
            log.info("demo: отключение виртуального геймпада пропущено")
            return

        def work():
            from ps5joystick.core import usbip_server
            usbip_server.detach()
        threading.Thread(target=work, name="detach", daemon=True).start()
