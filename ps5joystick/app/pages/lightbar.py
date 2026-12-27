"""Lightbar: as in game / my colour / by charge."""
from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (QButtonGroup, QColorDialog, QFrame, QHBoxLayout, QPushButton, QRadioButton,
                               QWidget)

from ..viewmodel import charge_color
from ..widgets import Card, Page, label

# Player LED bitmask (USB output byte 44, bits 0..4). Bit 0 = leftmost LED, bit 4 = rightmost, as in Linux
# hid-playstation (ps_player_id_to_leds: P1 BIT(2), P2 BIT(3)|BIT(1), P3 BIT(4)|BIT(2)|BIT(0),
# P4 BIT(4)|BIT(3)|BIT(1)|BIT(0)). Sony's patterns are symmetric, so left/right order does not matter for them.
LED_PRESETS = [("Игрок 1", 0b00100), ("Игрок 2", 0b01010), ("Игрок 3", 0b10101), ("Игрок 4", 0b11011),
               ("Все", 0b11111), ("Выкл", 0)]


class LedToggle(QWidget):
    """One player LED drawn as a small rounded bar; always clickable."""
    toggled = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.on = False
        self.setFixedSize(46, 16)
        self.setCursor(Qt.PointingHandCursor)

    def set_on(self, on: bool):
        if on != self.on:
            self.on = on
            self.update()

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self.rect().contains(e.position().toPoint()):
            self.toggled.emit(not self.on)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        if self.on:
            p.setPen(QColor("#ffffff"))
            p.setBrush(QColor("#ffffff"))
        else:
            p.setPen(QColor("#6b6663"))
            p.setBrush(QColor("#1d1b1a"))
        p.drawRoundedRect(r, 6, 6)


PRESETS = ["#0078ff", "#00c8ff", "#2ecc71", "#f1c40f", "#ff7a00", "#e74c3c", "#ff4fa3", "#a35bff", "#ffffff"]


class LightbarPage(Page):
    def __init__(self, vm, parent=None):
        super().__init__(parent)
        self.vm = vm
        card = Card("Режим")
        self.group = QButtonGroup(self)
        self.radios = {}
        for key, text in (("game", "Как в игре"), ("color", "Мой цвет"), ("battery", "По заряду")):
            rb = QRadioButton(text)
            self.group.addButton(rb)
            self.radios[key] = rb
            card.lay.addWidget(rb)
            rb.toggled.connect(lambda on, k=key: on and self._mode(k))
        card.lay.addWidget(label("По заряду: зелёный, затем янтарный, затем красный при разряде.", "muted", True))
        self.body.addWidget(card)

        self.color_card = Card("Мой цвет")
        row = QHBoxLayout()
        row.setSpacing(8)
        for hexcol in PRESETS:
            b = QPushButton()
            b.setObjectName("swatch")
            b.setFixedSize(28, 28)
            b.setStyleSheet(f"background: {hexcol};")
            b.clicked.connect(lambda _=False, h=hexcol: self._set_color(h))
            row.addWidget(b)
        more = QPushButton("Другой цвет…")
        more.clicked.connect(self._pick)
        row.addWidget(more)
        row.addStretch(1)
        self.color_card.lay.addLayout(row)
        prev = QHBoxLayout()
        self.preview = QFrame()
        self.preview.setFixedSize(60, 24)
        prev.addWidget(self.preview)
        self.preview_lb = label("", "muted")
        prev.addWidget(self.preview_lb)
        prev.addStretch(1)
        self.color_card.lay.addLayout(prev)
        self.body.addWidget(self.color_card)

        pc = Card("Индикаторы игрока (LED под тачпадом)")
        brow = QHBoxLayout()
        brow.addWidget(label("Яркость:"))
        self.bgroup = QButtonGroup(self)
        self.bradios = {}
        for key, text in (("game", "Как в игре"), ("high", "Высокая"), ("mid", "Средняя"), ("low", "Низкая")):
            rb = QRadioButton(text)
            self.bgroup.addButton(rb)
            self.bradios[key] = rb
            brow.addWidget(rb)
            rb.toggled.connect(lambda on, k=key: on and vm.set_setting("player_led_brightness", k))
        brow.addStretch(1)
        pc.lay.addLayout(brow)
        pc.lay.addWidget(label("Как в игре - индикатор зажигает игра (обычно номер игрока). Свой - горит то, что "
                               "вы выбрали, поверх игры. Нажмите на любой индикатор, чтобы выбрать свой рисунок.",
                               "muted", True))
        crow = QHBoxLayout()
        crow.setSpacing(8)
        crow.addWidget(label("Индикаторы:"))
        self.leds = []
        for i in range(5):
            led = LedToggle()
            led.toggled.connect(lambda on, i=i: self._led_clicked(i, on))
            self.leds.append(led)
            crow.addWidget(led)
        crow.addStretch(1)
        pc.lay.addLayout(crow)
        self.led_mode_lb = label("", "muted")
        pc.lay.addWidget(self.led_mode_lb)
        prow = QHBoxLayout()
        prow.setSpacing(6)
        b = QPushButton("Как в игре")
        b.clicked.connect(lambda: vm.set_setting("player_led_mode", "game"))
        prow.addWidget(b)
        for text, mask in LED_PRESETS:
            b = QPushButton(text)
            b.clicked.connect(lambda _=False, m=mask: self._set_pattern(m))
            prow.addWidget(b)
        prow.addStretch(1)
        pc.lay.addLayout(prow)
        self.body.addWidget(pc)
        self.body.addStretch(1)
        self._load()
        vm.settingsChanged.connect(self._load)

    def _load(self):
        s = self.vm.store
        mode = s.get("lightbar_mode")
        self.radios[mode].blockSignals(True)
        self.radios[mode].setChecked(True)
        self.radios[mode].blockSignals(False)
        r, g, b = s.get("lightbar_color")
        if mode == "battery":
            self.preview.setStyleSheet(self._css(charge_color(self.vm.snap.battery_pct or 100)))
            self.preview_lb.setText("Цвет по текущему заряду")
        else:
            self.preview.setStyleSheet(self._css((r, g, b)))
            self.preview_lb.setText(f"#{r:02x}{g:02x}{b:02x}")
        self.color_card.setEnabled(mode == "color")
        rb = self.bradios[s.get("player_led_brightness")]
        rb.blockSignals(True)
        rb.setChecked(True)
        rb.blockSignals(False)
        mask = s.get("player_led_mask")
        for i, led in enumerate(self.leds):
            led.set_on(bool(mask >> i & 1))
        self.led_mode_lb.setText("Сейчас: свой рисунок" if s.get("player_led_mode") == "custom"
                                 else "Сейчас: как в игре (показан последний свой рисунок)")

    @staticmethod
    def _css(rgb):
        return f"background: rgb({rgb[0]},{rgb[1]},{rgb[2]}); border-radius: 2px; border: 1px solid #6b6663;"

    def _mask(self) -> int:
        return sum(1 << i for i, led in enumerate(self.leds) if led.on)

    def _led_clicked(self, i: int, on: bool):
        mask = self.vm.store.get("player_led_mask")
        if self.vm.store.get("player_led_mode") != "custom":
            mask = self._mask()          # start from what is shown
        mask = (mask | (1 << i)) if on else (mask & ~(1 << i))
        self._set_pattern(mask)

    def _set_pattern(self, mask: int):
        """Any pattern choice switches to custom mode; one apply to the bridge."""
        self.vm.store.set("player_led_mode", "custom")
        self.vm.set_setting("player_led_mask", int(mask) & 0x1F)

    def _mode(self, key):
        self.vm.set_setting("lightbar_mode", key)

    def _set_color(self, hexcol):
        from PySide6.QtGui import QColor
        c = QColor(hexcol)
        self.vm.set_setting("lightbar_color", [c.red(), c.green(), c.blue()])

    def _pick(self):
        from PySide6.QtGui import QColor
        r, g, b = self.vm.store.get("lightbar_color")
        c = QColorDialog.getColor(QColor(r, g, b), self, "Цвет подсветки")
        if c.isValid():
            self.vm.set_setting("lightbar_color", [c.red(), c.green(), c.blue()])
