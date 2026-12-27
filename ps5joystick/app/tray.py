"""System tray icon: state-coloured gamepad glyph + battery bar, tooltip, menu, low-battery balloon."""
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from . import icons


class Tray:
    def __init__(self, vm, window, quit_cb):
        self.vm, self.window = vm, window
        self.tray = QSystemTrayIcon(icons.make_icon(icons.OFFLINE), window)
        self._key = None
        menu = QMenu()
        act_open = QAction("Открыть", menu)
        act_open.triggered.connect(window.bring_up)
        self.act_off = QAction("Выключить курки", menu)
        self.act_off.setCheckable(True)
        self.act_off.setToolTip("С галочкой курки обычные, без сопротивления. Без галочки: как в игре.")
        self.act_off.toggled.connect(self._trig_toggled)
        self.act_pause = QAction("Пауза моста", menu)
        self.act_pause.setCheckable(True)
        self.act_pause.toggled.connect(vm.set_paused)
        act_power = QAction("Выключить геймпад", menu)
        act_power.setToolTip("Отключить Bluetooth-геймпад (как долгое нажатие PS). Включить: кнопка PS.")
        act_power.triggered.connect(self._power_off)
        act_quit = QAction("Выход", menu)
        act_quit.triggered.connect(quit_cb)
        for a in (act_open, None, self.act_off, self.act_pause, act_power, None, act_quit):
            menu.addSeparator() if a is None else menu.addAction(a)
        self.menu = menu
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._activated)
        vm.updated.connect(self.refresh)
        vm.lowBattery.connect(self._low)
        vm.pausedChanged.connect(self._paused)
        vm.settingsChanged.connect(self._sync_trig)
        self._sync_trig()
        self.refresh(vm.snap)
        self.tray.show()

    def _activated(self, reason):
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self.window.bring_up()

    def _trig_toggled(self, on):
        self.vm.set_setting("trigger_mode", "off" if on else "game")

    def _power_off(self):
        ok, msg = self.vm.power_off()
        if self.tray.supportsMessages():
            self.tray.showMessage("hlrn_ps5_gamepad", msg, QSystemTrayIcon.Information if ok else QSystemTrayIcon.Warning,
                                  5000)

    def _sync_trig(self):
        self.act_off.blockSignals(True)
        self.act_off.setChecked(self.vm.store.get("trigger_mode") == "off")
        self.act_off.blockSignals(False)

    def _paused(self, paused):
        self.act_pause.blockSignals(True)
        self.act_pause.setChecked(paused)
        self.act_pause.blockSignals(False)

    def _low(self, pct):
        if self.tray.supportsMessages():
            self.tray.showMessage("hlrn_ps5_gamepad", f"Низкий заряд геймпада: {pct}%. Подключите зарядку.",
                                  QSystemTrayIcon.Warning, 8000)

    def refresh(self, s):
        thr = self.vm.store.get("low_battery_threshold")
        connected = s.bt_connected and not self.vm.paused
        pct = s.battery_pct if connected else None
        color = icons.state_color(connected, pct, thr)
        key = (color, pct)
        if key != self._key:
            self._key = key
            self.tray.setIcon(icons.make_icon(color, pct))
        if self.vm.paused:
            state = "мост на паузе"
        elif not s.bt_connected:
            state = "отключён"
        else:
            state = "подключён"
        head = f"hlrn_ps5_gamepad - {s.battery_pct}% · {state}" if pct is not None else f"hlrn_ps5_gamepad - {state}"
        self.tray.setToolTip(head)

    def hide(self):
        self.tray.hide()
