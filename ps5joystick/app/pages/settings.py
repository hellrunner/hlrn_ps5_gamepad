"""Settings: autostart, low-battery threshold, log, detach virtual gamepad."""
import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QPushButton, QSlider, QSpinBox

from ps5joystick.core import driver, hider
from ps5joystick.core.log import LOG_FILE

from ps5joystick import __version__

from .. import autostart
from ..widgets import Card, Page, label
from .home import DriverCard


class HiderInstallCard(DriverCard):
    TITLE = "Один геймпад для игр"
    WHAT = ("Сейчас Windows видит два геймпада: настоящий по Bluetooth и виртуальный проводной. Из-за этого в играх могут "
            "двоиться нажатия или включаться совместная игра. Бесплатный драйвер HidHide (8 МБ) прячет лишний.")
    WARN = ("Программа скачает его с официальной страницы на GitHub и проверит. Windows спросит разрешение, нажми «Да». "
            "Потом может понадобиться перезагрузка.")
    PAGE, LICENSE = driver.HIDE_PAGE, driver.HIDE_LICENSE

    def signals(self):
        return self.vm.hiderProgress, self.vm.hiderDone

    def install(self):
        self.vm.install_hider()


class HideCard(Card):
    """The switch itself."""

    def __init__(self, vm):
        super().__init__("Один геймпад для игр")
        self.vm = vm
        self.box = QCheckBox("Прятать Bluetooth-геймпад от игр")
        self.box.setChecked(bool(vm.store.get("hide_bt")))
        self.box.toggled.connect(vm.set_hide_bt)
        self.lay.addWidget(self.box)
        self.lay.addWidget(label("Игры увидят только проводной геймпад: нажатия не двоятся и не включается совместная "
                                 "игра. Переключай до запуска игры. Когда выходишь из программы, геймпад снова виден "
                                 "всем.", "muted", True))
        self.status = label("", "", True)
        self.lay.addWidget(self.status)
        vm.updated.connect(self._show)
        self._show()

    def _show(self, *_):
        text = self.vm.bridge.hide_status[1]
        if text != self.status.text() or self.status.isHidden() == bool(text):
            self.status.setText(text)
            self.status.setVisible(bool(text))


class SettingsPage(Page):
    def __init__(self, vm, parent=None):
        super().__init__(parent)
        self.vm = vm

        c1 = Card("Запуск")
        self.auto = QCheckBox("Запускать вместе с Windows (свёрнутым в трей)")
        self.auto.setChecked(autostart.is_enabled() if not vm.demo else vm.store.get("autostart"))
        self.auto.toggled.connect(self._auto)
        c1.lay.addWidget(self.auto)
        self.auto_msg = label("", "muted", True)
        self.auto_msg.hide()
        c1.lay.addWidget(self.auto_msg)
        self.body.addWidget(c1)

        there = hider.installed() or vm.demo
        self.hide_card = HideCard(vm)
        self.hide_card.setVisible(there)
        self.hide_install = None if there else HiderInstallCard(vm)
        if self.hide_install:
            self.body.addWidget(self.hide_install)
            vm.hiderDone.connect(self._hider_done)
        self.body.addWidget(self.hide_card)

        look = Card("Внешний вид")
        row = QHBoxLayout()
        row.addWidget(label("Прозрачность окна"))
        self.glass = QSlider(Qt.Horizontal)
        self.glass.setRange(0, 90)
        self.glass.setValue(vm.store.get("window_transparency"))
        val = label(f"{self.glass.value()}%")
        val.setMinimumWidth(44)
        self.glass.valueChanged.connect(lambda v: (val.setText(f"{v}%"),
                                                   vm.set_setting("window_transparency", int(v), apply=False)))
        row.addWidget(self.glass, 1)
        row.addWidget(val)
        look.lay.addLayout(row)
        self.texture = QCheckBox("Потёртости и трещины на фоне")
        self.texture.setChecked(vm.store.get("window_texture"))
        self.texture.toggled.connect(lambda on: vm.set_setting("window_texture", bool(on), apply=False))
        look.lay.addWidget(self.texture)
        self.body.addWidget(look)

        c2 = Card("Уведомления")
        row = QHBoxLayout()
        row.addWidget(label("Предупредить, когда заряд ниже"))
        self.spin = QSpinBox()
        self.spin.setRange(5, 50)
        self.spin.setSingleStep(5)
        self.spin.setSuffix(" %")
        self.spin.setValue(vm.store.get("low_battery_threshold"))
        self.spin.valueChanged.connect(lambda v: vm.set_setting("low_battery_threshold", int(v), apply=False))
        row.addWidget(self.spin)
        row.addStretch(1)
        c2.lay.addLayout(row)
        self.body.addWidget(c2)

        c3 = Card("Обслуживание")
        row = QHBoxLayout()
        b1 = QPushButton("Открыть журнал")
        b1.clicked.connect(self._open_log)
        b2 = QPushButton("Отключить виртуальный геймпад")
        b2.clicked.connect(self._detach)
        b3 = QPushButton("Выключить геймпад")
        b3.clicked.connect(self._power)
        row.addWidget(b1)
        row.addWidget(b2)
        row.addWidget(b3)
        row.addStretch(1)
        c3.lay.addLayout(row)
        self.msg = label("Отключение уберёт проводной геймпад из игр. Он вернётся, когда геймпад "
                         "переподключится по Bluetooth.", "muted", True)
        c3.lay.addWidget(self.msg)
        self.body.addWidget(c3)

        c5 = Card("Тонкая вибрация из игр (бета)")
        self.gh = QCheckBox("Передавать тонкую вибрацию из игр")
        self.gh.setChecked(bool(vm.store.get("game_haptics")))
        self.gh.toggled.connect(self._game_haptics)
        c5.lay.addWidget(self.gh)
        c5.lay.addWidget(label("Некоторые игры для PS5 передают не просто вибрацию, а мелкие ощущения: шаги, капли "
                               "дождя, удары. На вкладке «Тесты» это блок «HD-хаптика». Обычно по Bluetooth на "
                               "компьютере это не работает, а с этой галочкой должно заработать в играх, которые это умеют.", "muted", True))
        c5.lay.addWidget(label("При включении геймпад на пару секунд переподключится, а в Windows появится звуковое "
                               "устройство DualSense. Если звук компьютера уйдёт в него, выбери в Windows свои колонки "
                               "или наушники обратно. На курки и обычную вибрацию галочка не влияет.", "muted", True))
        row = QHBoxLayout()
        self.gh_test = QPushButton("Проверить без игры")
        self.gh_test.clicked.connect(vm.test_game_haptics)
        row.addWidget(self.gh_test)
        row.addStretch(1)
        c5.lay.addLayout(row)
        self.gh_msg = label("", "muted", True)
        c5.lay.addWidget(self.gh_msg)
        vm.gameHapticsMessage.connect(self.gh_msg.setText)
        self.body.addWidget(c5)

        c4 = Card("О программе")
        c4.lay.addWidget(label(f"hlrn_ps5_gamepad {__version__}", "big"))
        c4.lay.addWidget(label("Делает из Bluetooth-геймпада DualSense проводной, чтобы в играх работали адаптивные курки.", "muted", True))
        self.body.addWidget(c4)
        self.body.addStretch(1)

    def _hider_done(self, ok, _text):
        if ok:
            self.hide_install.hide()
            self.hide_card.show()
            self.hide_card.box.setChecked(True)

    def _game_haptics(self, on):
        self.vm.set_game_haptics(bool(on))

    def _auto(self, on):
        if self.vm.demo:
            self.vm.set_setting("autostart", on, apply=False)
            self._auto_note("Демо-режим: реестр не меняется.")
            return
        if autostart.set_enabled(on):
            self.vm.set_setting("autostart", on, apply=False)
            self._auto_note("")
        else:
            self._auto_note("Не удалось записать в реестр.")
            self.auto.blockSignals(True)
            self.auto.setChecked(not on)
            self.auto.blockSignals(False)

    def _auto_note(self, text):
        self.auto_msg.setText(text)
        self.auto_msg.setVisible(bool(text))

    def _open_log(self):
        if LOG_FILE.exists():
            os.startfile(str(LOG_FILE))  # noqa: S606 (Windows only, own log file)
        else:
            self.msg.setText(f"Журнала пока нет: {LOG_FILE}")

    def _power(self):
        ok, msg = self.vm.power_off()
        self.msg.setText(msg)

    def _detach(self):
        self.vm.detach_virtual()
        self.msg.setText("Команда отключения отправлена." if not self.vm.demo else "Демо-режим: ничего не отключено.")
