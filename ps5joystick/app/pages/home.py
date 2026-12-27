"""Home: status cards, live L2/R2 + sticks, effect the game sends."""
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QProgressBar, QPushButton, QSizePolicy, QVBoxLayout,
                               QWidget)

from ps5joystick.core import driver
from ps5joystick.core.reports import CHARGE_NAMES_RU

from ..theme import COLORS
from ..viewmodel import effect_name
from ..widgets import Card, Page, label


class LiveWidget(QWidget):
    """L2/R2 bars and two stick dots, painted live."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(150)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFixedHeight(150)
        self.inp = None

    def set_input(self, inp):
        self.inp = inp
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        c = COLORS
        i = self.inp
        w, h = self.width(), self.height()
        bar_w, bar_h = 26, h - 34
        track, fill, text = QColor(c["border"]), QColor(c["accent"]), QColor(c["muted"])
        f = p.font()
        f.setPixelSize(13)
        p.setFont(f)

        def bar(x, val, name):
            r = QRectF(x, 0, bar_w, bar_h)
            p.setPen(Qt.NoPen)
            p.setBrush(track)
            p.drawRoundedRect(r, 2, 2)
            if val:
                fh = bar_h * val / 255.0
                p.setBrush(fill)
                p.drawRoundedRect(QRectF(x, bar_h - fh, bar_w, fh), 2, 2)
            p.setPen(text)
            p.drawText(QRectF(x - 20, bar_h + 4, bar_w + 40, 22), Qt.AlignCenter,
                       f"{name} {round(val * 100 / 255)}%" if i else f"{name} -")

        def stick(cx, cy, x, y, name):
            rad = 44
            p.setPen(QPen(track, 2))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(QPointF(cx, cy), rad, rad)
            p.drawLine(QPointF(cx - rad, cy), QPointF(cx + rad, cy))
            p.drawLine(QPointF(cx, cy - rad), QPointF(cx, cy + rad))
            if i:
                dx, dy = (x - 127.5) / 127.5 * (rad - 8), (y - 127.5) / 127.5 * (rad - 8)
                p.setPen(Qt.NoPen)
                p.setBrush(fill)
                p.drawEllipse(QPointF(cx + dx, cy + dy), 8, 8)
            p.setPen(text)
            p.drawText(QRectF(cx - 40, cy + rad + 4, 80, 22), Qt.AlignCenter, name)

        bar(8, i.l2 if i else 0, "L2")
        sx = 8 + bar_w + 70
        stick(sx + 44, bar_h / 2 - 6, i.lx if i else 0, i.ly if i else 0, "Левый стик")
        stick(sx + 44 + 150, bar_h / 2 - 6, i.rx if i else 0, i.ry if i else 0, "Правый стик")
        bar(sx + 44 + 150 + 44 + 70, i.r2 if i else 0, "R2")


class DriverCard(Card):
    """Shown until the driver is there: one button, then the Windows prompt."""

    def __init__(self, vm):
        super().__init__("Остался один шаг: драйвер")
        self.vm = vm
        self.lay.addWidget(label("Без него игры не увидят геймпад как проводной. Программа скачает usbip-win2 (25 МБ) с "
                                 "официальной страницы на GitHub, проверит файл и запустит установку.", "", True))
        self.lay.addWidget(label("Windows спросит разрешение, нажми «Да». Мышь и клавиатура могут пропасть на несколько "
                                 "секунд, это нормально. Сохрани открытые документы: потом может понадобиться "
                                 "перезагрузка.", "muted", True))
        links = QLabel(f'<a style="color:{COLORS["accent"]}" href="{driver.PAGE}">Страница драйвера</a> &nbsp; '
                       f'<a style="color:{COLORS["accent"]}" href="{driver.LICENSE}">Лицензия</a>')
        links.setOpenExternalLinks(True)
        row = QHBoxLayout()
        self.go = QPushButton("Согласен, установить")
        self.go.setObjectName("primary")
        self.go.clicked.connect(self._start)
        self.stop = QPushButton("Отмена")
        self.stop.clicked.connect(self._cancel)
        self.stop.hide()
        row.addWidget(self.go)
        row.addWidget(self.stop)
        row.addSpacing(12)
        row.addWidget(links)
        row.addStretch(1)
        self.lay.addLayout(row)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(8)
        self.bar.hide()
        self.lay.addWidget(self.bar)
        self.status = label("", "", True)
        self.status.hide()
        self.lay.addWidget(self.status)
        vm.driverProgress.connect(self._progress)
        vm.driverDone.connect(self._done)
        why = driver.unsupported()
        if why:
            self.go.setEnabled(False)
            self._say(why)

    def _say(self, text):
        self.status.setText(text)
        self.status.show()

    def _start(self):
        self.go.setEnabled(False)
        self.stop.setEnabled(True)
        self._progress("Начинаю", -1)
        self.vm.install_driver()

    def _cancel(self):
        self.stop.setEnabled(False)
        self.vm.cancel_driver()

    def _progress(self, text, pct):
        self._say(f"{text}: {pct}%" if pct >= 0 else f"{text}…")
        self.bar.setRange(0, 100 if pct >= 0 else 0)
        self.bar.setValue(max(0, pct))
        self.bar.show()
        self.stop.setVisible(pct >= 0)       # past the download there is nothing left to cancel safely

    def _done(self, ok, text):
        self.bar.hide()
        self.stop.hide()
        self.stop.setEnabled(True)
        self.go.setEnabled(True)
        self.go.setVisible(not ok)
        self.go.setText("Попробовать ещё раз")
        self._say(text)


class HomePage(Page):
    def __init__(self, vm, parent=None):
        super().__init__(parent)
        self._driver = driver.installed() or vm.demo
        self.driver_card = None
        if not self._driver:
            self.driver_card = DriverCard(vm)
            self.body.addWidget(self.driver_card)
            vm.driverDone.connect(self._driver_done)
        row = QHBoxLayout()
        row.setSpacing(12)
        self.bt = self._status_card(row, "Bluetooth")
        self.usb = self._status_card(row, "Для игр")
        self.bat = self._status_card(row, "Заряд")
        self.body.addLayout(row)

        live = Card("Геймпад сейчас")
        self.live = LiveWidget()
        live.lay.addWidget(self.live)
        self.body.addWidget(live)

        eff = Card("Эффект игры на курках")
        r = QHBoxLayout()
        self.l2 = label("", "big")
        self.r2 = label("", "big")
        for name, lb in (("L2", self.l2), ("R2", self.r2)):
            col = QFrame()
            v = QVBoxLayout(col)
            v.setContentsMargins(0, 0, 0, 0)
            v.setSpacing(2)
            v.addWidget(label(name, "muted"))
            v.addWidget(lb)
            r.addWidget(col)
        eff.lay.addLayout(r)
        self.body.addWidget(eff)
        self.body.addStretch(1)
        self.refresh(vm.snap)

    def _driver_done(self, ok, _text):
        self._driver = ok

    def _status_card(self, row, title):
        c = Card(title)
        big = label("", "big")
        sub = label("", "muted")
        c.lay.addWidget(big)
        c.lay.addWidget(sub)
        row.addWidget(c, 1)
        c.big, c.sub = big, sub
        return c

    def refresh(self, s):
        self.bt.big.setText("Подключён" if s.bt_connected else "Нет связи")
        self.bt.sub.setText("Геймпад найден" if s.bt_connected else "Включите геймпад (PS)")
        if s.usb_attached:
            self.usb.big.setText("Проводной")
            self.usb.sub.setText(f"{s.input_hz:.0f} Гц" if s.input_hz else "Опрос…")
        elif not self._driver:
            self.usb.big.setText("Нет драйвера")
            self.usb.sub.setText("Кнопка установки сверху")
        else:
            self.usb.big.setText("Не подключён")
            self.usb.sub.setText("Виртуальный USB отсутствует")
        if s.battery_pct is None:
            self.bat.big.setText("-")
            self.bat.sub.setText("Нет данных")
        else:
            self.bat.big.setText(f"{s.battery_pct}%")
            self.bat.sub.setText(CHARGE_NAMES_RU.get(s.charge_state, ""))
        self.live.set_input(s.last_input)
        out = s.last_output_triggers
        self.l2.setText(effect_name(out[0]) if out else "Игра не задаёт")
        self.r2.setText(effect_name(out[1]) if out else "Игра не задаёт")
