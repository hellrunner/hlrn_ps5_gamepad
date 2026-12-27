"""Profiles: own trigger and lightbar settings per game, switched on by themselves while the game runs."""
import os

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QCheckBox, QColorDialog, QComboBox, QFileDialog, QHBoxLayout, QPushButton, QSlider,
                               QVBoxLayout, QWidget)

from ps5joystick.core.test_programs import FREE_TRAVEL, GAME, LABELS, OWN_KINDS, TRIGGER_HINTS

from .. import profiles
from ..widgets import Card, Page, label

TRIGGERS = [(profiles.SAME, "Как в общих настройках"), ("game", "Как в игре"), ("own", "Свои эффекты"),
            ("off", "Выключить")]
EFFECTS = [(GAME, "Как в игре"), (FREE_TRAVEL, "Без сопротивления")] + [(k, LABELS[k]) for k in OWN_KINDS]
LIGHTS = [(profiles.SAME, "Как в общих настройках"), ("game", "Как в игре"), ("color", "Свой цвет"),
          ("battery", "По заряду")]


class ComboBox(QComboBox):
    def wheelEvent(self, e):      # scrolling the page must not change a setting
        e.ignore()


def _combo(options, value, changed) -> QComboBox:
    c = ComboBox()
    for key, text in options:
        c.addItem(text, key)
    c.setCurrentIndex([k for k, _ in options].index(value))
    c.setMinimumWidth(230)
    c.currentIndexChanged.connect(lambda i: changed(options[i][0]))
    return c


class ProfileCard(Card):
    def __init__(self, vm, exe, p):
        super().__init__()
        self.vm, self.exe = vm, exe
        top = QHBoxLayout()
        self.on = QCheckBox(p["name"])
        self.on.setStyleSheet("font-size: 17px;")
        self.on.setChecked(p["enabled"])
        self.on.toggled.connect(lambda v: self._set("enabled", bool(v)))
        top.addWidget(self.on)
        top.addWidget(label(exe, "muted"))
        self.badge = label("сейчас", "badge")
        top.addWidget(self.badge)
        top.addStretch(1)
        rm = QPushButton("Удалить")
        rm.clicked.connect(lambda: vm.remove_profile(exe))
        top.addWidget(rm)
        self.lay.addLayout(top)

        row = QHBoxLayout()
        row.addWidget(self._name("Курки"))
        row.addWidget(_combo(TRIGGERS, p["trigger_mode"], lambda v: self._set("trigger_mode", v)))
        self.power = QWidget()
        pl = QHBoxLayout(self.power)
        pl.setContentsMargins(12, 0, 0, 0)
        pl.addWidget(label("Сила"))
        sl = QSlider(Qt.Horizontal)
        sl.setRange(0, 150)
        sl.setValue(p["trigger_scale"])
        val = label(f"{p['trigger_scale']}%")
        val.setMinimumWidth(44)
        sl.valueChanged.connect(lambda v: (val.setText(f"{v}%"), self._set("trigger_scale", int(v))))
        pl.addWidget(sl, 1)
        pl.addWidget(val)
        row.addWidget(self.power, 1)
        row.addStretch(0)
        self.lay.addLayout(row)

        self.own = QWidget()
        ol = QVBoxLayout(self.own)
        ol.setContentsMargins(0, 0, 0, 0)
        ol.setSpacing(4)
        self.hints = {}
        for side in ("l2", "r2"):
            line = QHBoxLayout()
            line.setSpacing(row.spacing())
            line.addWidget(self._name(side.upper()))
            line.addWidget(_combo(EFFECTS, p["trigger_" + side], lambda v, s=side: self._set("trigger_" + s, v)))
            self.hints[side] = label("", "muted", True)
            line.addSpacing(12)
            line.addWidget(self.hints[side], 1)
            if side == "r2":
                self.try_btn = QPushButton("Попробовать")
                self.try_btn.setToolTip("Включить эти эффекты на 8 секунд без игры")
                self.try_btn.clicked.connect(self._try)
                line.addWidget(self.try_btn)
            ol.addLayout(line)
        self.lay.addWidget(self.own)

        row = QHBoxLayout()
        row.addWidget(self._name("Подсветка"))
        row.addWidget(_combo(LIGHTS, p["lightbar_mode"], lambda v: self._set("lightbar_mode", v)))
        self.swatch = QPushButton()
        self.swatch.setObjectName("swatch")
        self.swatch.setFixedSize(60, 28)
        self.swatch.setToolTip("Выбрать цвет")
        self.swatch.clicked.connect(self._pick)
        row.addSpacing(12)
        row.addWidget(self.swatch)
        row.addStretch(1)
        self.lay.addLayout(row)
        self._show(p)

    @staticmethod
    def _name(text):
        lb = label(text)
        lb.setFixedWidth(90)
        return lb

    def _show(self, p):
        self.power.setVisible(p["trigger_mode"] in ("game", "own"))
        self.own.setVisible(p["trigger_mode"] == "own")
        for side, lb in self.hints.items():
            kind = p["trigger_" + side]
            lb.setText(TRIGGER_HINTS.get(kind, "игра управляет сама" if kind == GAME else "курок ходит свободно"))
        self.swatch.setVisible(p["lightbar_mode"] == "color")
        r, g, b = p["lightbar_color"]
        self.swatch.setStyleSheet(f"background: rgb({r},{g},{b});")
        self.badge.setVisible(self.vm.profile == self.exe)

    def _set(self, key, value):
        self.vm.set_profile(self.exe, key, value)

    def _try(self):
        if not self.vm.try_profile(self.exe):
            self.hints["r2"].setText("геймпад не подключён, попробовать нельзя")

    def _pick(self):
        c = QColorDialog.getColor(QColor(*self.vm.profiles()[self.exe]["lightbar_color"]), self.window(), "Цвет подсветки")
        if c.isValid():
            self._set("lightbar_color", [c.red(), c.green(), c.blue()])


class ProfilesPage(Page):
    def __init__(self, vm, parent=None):
        super().__init__(parent)
        self.vm = vm
        self.cards = {}

        add = Card("Добавить игру")
        row = QHBoxLayout()
        self.combo = ComboBox()
        self.combo.setMinimumWidth(320)
        row.addWidget(self.combo, 1)
        self.add_btn = QPushButton("Добавить")
        self.add_btn.setObjectName("primary")
        self.add_btn.clicked.connect(self._add)
        row.addWidget(self.add_btn)
        b = QPushButton("Обновить список")
        b.clicked.connect(self._fill)
        row.addWidget(b)
        b = QPushButton("Выбрать файл игры…")
        b.clicked.connect(self._browse)
        row.addWidget(b)
        add.lay.addLayout(row)
        add.lay.addWidget(label("Запусти игру и выбери её в списке. Профиль включится сам, пока игра работает, "
                                "а после выхода вернутся общие настройки.", "muted", True))
        self.body.addWidget(add)

        self.list = QVBoxLayout()
        self.list.setSpacing(self.body.spacing())
        self.body.addLayout(self.list)
        self.empty = label("Профилей пока нет: для всех игр действуют общие настройки.", "muted", True)
        self.body.addWidget(self.empty)
        self.body.addStretch(1)
        vm.settingsChanged.connect(self._sync)
        vm.profileChanged.connect(lambda _: self._sync())
        self._sync()

    def showEvent(self, e):
        super().showEvent(e)
        self._fill()

    def _fill(self):
        have = self.vm.profiles()
        self.combo.clear()
        for exe, title in self.vm.open_programs():
            if exe not in have:
                self.combo.addItem(f"{title[:60]}  ({exe})", (exe, title))
        self.add_btn.setEnabled(self.combo.count() > 0)
        if not self.combo.count():
            self.combo.addItem("Открытых программ нет, запусти игру", None)

    def _add(self):
        data = self.combo.currentData()
        if data:
            self.vm.add_profile(data[0], data[1][:40])
            self._fill()

    def _browse(self):
        path, _ = QFileDialog.getOpenFileName(self.window(), "Файл игры", "", "Программы (*.exe)")
        if path:
            exe = os.path.basename(path)
            self.vm.add_profile(exe, os.path.splitext(exe)[0])
            self._fill()

    def _sync(self):
        """Add and remove cards only when the set of games changed, so a slider being dragged survives."""
        have = self.vm.profiles()
        for exe in [e for e in self.cards if e not in have]:
            card = self.cards.pop(exe)
            self.list.removeWidget(card)
            card.hide()
            card.deleteLater()
        for exe, p in have.items():
            if exe not in self.cards:
                self.cards[exe] = ProfileCard(self.vm, exe, p)
                self.list.addWidget(self.cards[exe])
            self.cards[exe]._show(p)
        self.empty.setVisible(not have)
