"""Sticks and buttons: live canvases with trail, rest/drift, circle test, trigger travel, buttons, calibration."""
from collections import deque

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QFrame, QGridLayout, QHBoxLayout, QPushButton, QRadioButton,
                               QSizePolicy, QSlider, QVBoxLayout, QWidget)

from ps5joystick.core.reports import BUTTON_NAMES, hat_directions
from ps5joystick.core.sticks import (SECTORS, AxisRange, CircleTest, apply_stick, center_from_samples, normalize,
                                     rest_info)

from ..theme import COLORS
from ..widgets import Card, Page, label

TRAIL_LEN = 48
REST_WINDOW = 1.0   # seconds


class StickCanvas(QWidget):
    """Round gate, crosshair, reached outline (circle test), fading trail and the live dot."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(200, 200)
        self.trail = deque(maxlen=TRAIL_LEN)
        self.cur = (0.0, 0.0)
        self.outline = []

    def set_data(self, cur, trail, outline):
        self.cur, self.trail, self.outline = cur, trail, outline
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        c = COLORS
        cx, cy = self.width() / 2, self.height() / 2
        r = min(cx, cy) - 8
        p.setPen(QPen(QColor(c["border"]), 2))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(QPointF(cx, cy), r, r)
        p.setPen(QPen(QColor(c["border"]), 1, Qt.DotLine))
        p.drawEllipse(QPointF(cx, cy), r * 0.5, r * 0.5)
        p.drawLine(QPointF(cx - r, cy), QPointF(cx + r, cy))
        p.drawLine(QPointF(cx, cy - r), QPointF(cx, cy + r))
        if len(self.outline) >= 3:
            poly = QPolygonF([QPointF(cx + x * r, cy + y * r) for x, y in self.outline])
            ok = QColor(c["ok"])
            fill = QColor(ok)
            fill.setAlpha(40)
            p.setPen(QPen(ok, 2))
            p.setBrush(fill)
            p.drawPolygon(poly)
        acc = QColor(c["accent"])
        n = len(self.trail)
        p.setPen(Qt.NoPen)
        for i, (x, y) in enumerate(self.trail):
            col = QColor(acc)
            col.setAlpha(int(15 + 170 * (i + 1) / max(n, 1)))
            p.setBrush(col)
            p.drawEllipse(QPointF(cx + x * r, cy + y * r), 2 + 3 * i / max(n, 1), 2 + 3 * i / max(n, 1))
        p.setBrush(acc)
        p.drawEllipse(QPointF(cx + self.cur[0] * r, cy + self.cur[1] * r), 8, 8)


class TravelBar(QWidget):
    """Horizontal L2/R2 bar with the min/max reached markers."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(26)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.val, self.lo, self.hi = 0, 255, 0

    def set_data(self, val, lo, hi):
        self.val, self.lo, self.hi = val, lo, hi
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        c = COLORS
        w, h = self.width(), self.height()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(c["border"]))
        p.drawRoundedRect(QRectF(0, 4, w, h - 8), 2, 2)
        p.setBrush(QColor(c["accent"]))
        p.drawRoundedRect(QRectF(0, 4, max(0.0, w * self.val / 255.0), h - 8), 2, 2)
        if self.hi >= self.lo:
            p.setPen(QPen(QColor(c["warn"]), 2))
            for v in (self.lo, self.hi):
                x = min(w - 1, max(1, w * v / 255.0))
                p.drawLine(QPointF(x, 0), QPointF(x, h))


class StickView:
    """State + widgets of one stick card."""

    def __init__(self, page, name, key, ix):
        self.page, self.name, self.key, self.ix = page, name, key, ix   # ix: index of x in the sample tuple
        self.circle = CircleTest()
        self.trail = deque(maxlen=TRAIL_LEN)
        self.rest = deque()         # (t, raw_x, raw_y)
        self.cur = (128, 128)
        self.raw = (128, 128)
        self.card = Card(name)
        self.canvas = StickCanvas()
        self.card.lay.addWidget(self.canvas, 0, Qt.AlignHCenter)
        self.card.lay.addSpacing(6)
        self.lb_raw = label("")
        self.lb_norm = label("")
        self.lb_rest = label("", "muted", True)
        self.lb_circle = label("", "muted", True)
        self.lb_range = label("", "muted", True)
        for lb in (self.lb_raw, self.lb_norm, self.lb_rest, self.lb_circle, self.lb_range):
            lb.setMinimumWidth(0)
            if lb.wordWrap():
                lb.setMinimumHeight(40)   # room for 2 wrapped lines (avoids height-for-width squeeze)
            self.card.lay.addWidget(lb)
        btns = QHBoxLayout()
        b1 = QPushButton("Сбросить тест круга")
        b1.clicked.connect(self.circle.reset)
        b2 = QPushButton("Запомнить центр")
        b2.setToolTip("Не трогая стик, нажмите: текущее положение станет центром (используется калибровкой).")
        b2.clicked.connect(lambda: page.remember_center(self))
        btns.addWidget(b1)
        btns.addWidget(b2)
        btns.addStretch(1)
        self.card.lay.addLayout(btns)
        self.center_msg = label("", "muted", True)
        self.card.lay.addWidget(self.center_msg)

    def add(self, t, x, y, raw_x, raw_y):
        self.raw = (raw_x, raw_y)
        self.cur = (x, y)
        self.circle.add(x, y)
        self.trail.append((normalize(x), normalize(y)))
        self.rest.append((t, raw_x, raw_y))
        while self.rest and t - self.rest[0][0] > REST_WINDOW:
            self.rest.popleft()

    def update_view(self):
        x, y = self.cur
        self.canvas.set_data((normalize(x), normalize(y)), list(self.trail), self.circle.outline())
        self.lb_raw.setText(f"Сырые: X {x:3d}   Y {y:3d}")
        self.lb_norm.setText(f"Норм.: X {normalize(x):+.2f}   Y {normalize(y):+.2f}")
        ri = rest_info([(a, b) for _, a, b in self.rest])
        if ri is None:
            self.lb_rest.setText("Покой/дрейф: нет данных")
        elif ri.resting:
            self.lb_rest.setText(f"Покой: центр {ri.offset_x:+.1f} / {ri.offset_y:+.1f} от 128, шум "
                                 f"{ri.jitter_x} / {ri.jitter_y} (размах за 1 с)")
        else:
            self.lb_rest.setText("Покой/дрейф: стик двигается. Отпустите его, чтобы измерить центр и шум.")
        cv = self.circle
        err = cv.circularity_error_pct
        avg = cv.avg_radius
        if avg is None:
            self.lb_circle.setText("Тест круга: покрутите стик по краю")
        else:
            e = f"{err:.1f}%" if err is not None else "ещё мало данных"
            self.lb_circle.setText(f"Тест круга: покрытие {cv.covered}/{SECTORS}, средний радиус "
                                   f"{avg * 100:.0f}%, отклонение от круга {e}")
        self.lb_range.setText(f"Достигнуто: X {cv.min_x}…{cv.max_x}, Y {cv.min_y}…{cv.max_y}"
                              if cv.max_x >= cv.min_x else "Достигнуто: -")


class SticksPage(Page):
    def __init__(self, vm, parent=None):
        super().__init__(parent)
        self.vm = vm
        self.show_cal = False
        self._cal = vm.stick_cal()

        note = Card()
        note.lay.addWidget(label(
            "Стики на этом геймпаде Холла (магнитные): у них нет износа и дрейфа от потёртостей, но диапазон и "
            "центр могут отличаться от родных Sony. Если стик не доходит до краёв или центр смещён, это можно "
            "поправить калибровкой внизу. По умолчанию она выключена, игры получают значения как есть.",
            "muted", True))
        self.body.addWidget(note)

        self.views = [StickView(self, "Левый стик", "stick_cal_left", 1), StickView(self, "Правый стик", "stick_cal_right", 3)]
        row = QHBoxLayout()
        row.setSpacing(12)
        for v in self.views:
            row.addWidget(v.card, 1)
        self.body.addLayout(row)

        tc = Card("Курки L2 / R2: ход")
        self.bars, self.tlabels, self.ranges = {}, {}, {"L2": AxisRange(), "R2": AxisRange()}
        for name in ("L2", "R2"):
            r = QHBoxLayout()
            r.addWidget(label(name))
            bar = TravelBar()
            lb = label("", "muted")
            lb.setMinimumWidth(260)
            r.addWidget(bar, 1)
            r.addWidget(lb)
            tc.lay.addLayout(r)
            self.bars[name], self.tlabels[name] = bar, lb
        rb = QPushButton("Сбросить мин/макс")
        rb.clicked.connect(lambda: [a.reset() for a in self.ranges.values()])
        tc.lay.addWidget(rb, 0, Qt.AlignLeft)
        self.body.addWidget(tc)

        bc = Card("Кнопки")
        grid = QGridLayout()
        grid.setSpacing(6)
        self.chips = {}
        names = [("up", "↑"), ("right", "→"), ("down", "↓"), ("left", "←")] + [(m, n) for m, n in BUTTON_NAMES]
        for i, (key, text) in enumerate(names):
            ch = QLabel_chip(text)
            grid.addWidget(ch, i // 7, i % 7)
            self.chips[key] = ch
        bc.lay.addLayout(grid)
        self.body.addWidget(bc)

        self.cal_card = self._build_calibration()
        self.body.addWidget(self.cal_card)
        self.body.addStretch(1)
        self._load()
        vm.settingsChanged.connect(self._load)
        vm.updated.connect(self._consume)

    # ------------------------------------------------------------ calibration UI
    def _build_calibration(self) -> Card:
        c = Card("Калибровка стиков (необязательно)")
        self.cal_group = QButtonGroup(self)
        self.cal_off = QRadioButton("Выкл (как есть)")
        self.cal_on = QRadioButton("Вкл")
        for rb in (self.cal_off, self.cal_on):
            self.cal_group.addButton(rb)
            c.lay.addWidget(rb)
        self.cal_on.toggled.connect(lambda on: self.vm.set_setting("stick_cal_enabled", bool(on)))
        self.cal_box = QFrame()
        v = QVBoxLayout(self.cal_box)
        v.setContentsMargins(0, 0, 0, 0)
        self.sl_dz, self.lb_dz = self._slider(v, "Мёртвая зона в центре", 0, 30, "stick_deadzone")
        self.sl_rg, self.lb_rg = self._slider(v, "Внешний диапазон (полный ход)", 60, 100, "stick_range")
        self.chk_radial = QCheckBox("Круговая мёртвая зона (вместо раздельной по осям)")
        self.chk_radial.toggled.connect(lambda on: self.vm.set_setting("stick_radial", bool(on)))
        v.addWidget(self.chk_radial)
        self.lb_centers = label("", "muted", True)
        v.addWidget(self.lb_centers)
        rst = QPushButton("Сбросить центры (128, 128)")
        rst.clicked.connect(self._reset_centers)
        v.addWidget(rst, 0, Qt.AlignLeft)
        c.lay.addWidget(self.cal_box)
        self.chk_show = QCheckBox("Показывать значения с учётом калибровки")
        self.chk_show.toggled.connect(self._show_toggled)
        c.lay.addWidget(self.chk_show)
        c.lay.addWidget(label(
            "Калибровка меняет только то, что уходит в игру. Центр запоминается кнопкой «Запомнить центр» у стика "
            "(не трогая его). Внешний диапазон ниже 100% делает так, что полный ход достигается раньше. "
            "Диагностика по умолчанию показывает сырые значения контроллера.", "muted", True))
        return c

    def _slider(self, lay, title, lo, hi, key):
        row = QHBoxLayout()
        row.addWidget(label(title))
        sl = QSlider(Qt.Horizontal)
        sl.setRange(lo, hi)
        lb = label("", "big")
        lb.setMinimumWidth(56)
        sl.valueChanged.connect(lambda v: (lb.setText(f"{v}%"), self.vm.set_setting(key, int(v))))
        row.addWidget(sl, 1)
        row.addWidget(lb)
        lay.addLayout(row)
        return sl, lb

    def _load(self):
        s = self.vm.store
        for w in (self.cal_on, self.cal_off, self.sl_dz, self.sl_rg, self.chk_radial):
            w.blockSignals(True)
        (self.cal_on if s.get("stick_cal_enabled") else self.cal_off).setChecked(True)
        self.sl_dz.setValue(s.get("stick_deadzone"))
        self.sl_rg.setValue(s.get("stick_range"))
        self.chk_radial.setChecked(s.get("stick_radial"))
        for w in (self.cal_on, self.cal_off, self.sl_dz, self.sl_rg, self.chk_radial):
            w.blockSignals(False)
        self.lb_dz.setText(f"{s.get('stick_deadzone')}%")
        self.lb_rg.setText(f"{s.get('stick_range')}%")
        self.cal_box.setEnabled(bool(s.get("stick_cal_enabled")))
        cl, cr = s.get("stick_cal_left"), s.get("stick_cal_right")
        self.lb_centers.setText(f"Центр: левый {cl[0]}, {cl[1]}; правый {cr[0]}, {cr[1]}")
        for v in self.views:
            cx, cy = s.get(v.key)
            v.center_msg.setText(f"Центр для калибровки: {cx}, {cy}")
        self._cal = self.vm.stick_cal()

    def _show_toggled(self, on):
        self.show_cal = bool(on)
        for v in self.views:
            v.circle.reset()
            v.trail.clear()

    def _reset_centers(self):
        self.vm.set_setting("stick_cal_left", [128, 128])
        self.vm.set_setting("stick_cal_right", [128, 128])

    def remember_center(self, view: StickView):
        pts = [(a, b) for _, a, b in view.rest]
        ri = rest_info(pts)
        if ri is None or not ri.resting:
            view.center_msg.setText("Стик двигается или нет данных. Отпустите его и нажмите ещё раз.")
            return
        cx, cy = center_from_samples(pts)
        self.vm.set_setting(view.key, [cx, cy])
        view.center_msg.setText(f"Центр запомнен: {cx}, {cy}")

    # ------------------------------------------------------------ live data
    def _consume(self, snap):
        """Runs on every poll (also while the page is hidden, so the circle test keeps collecting)."""
        samples = self.vm.bridge.state.pop_samples()
        cal = self._cal if self.show_cal else None
        for t, *vals in samples:
            for v in self.views:
                rx, ry = vals[v.ix - 1], vals[v.ix]
                x, y = apply_stick(rx, ry, cal[0 if v.ix == 1 else 1]) if cal else (rx, ry)
                v.add(t, x, y, rx, ry)
            self.ranges["L2"].add(vals[4])
            self.ranges["R2"].add(vals[5])
        if samples and self.isVisible():
            self._paint(snap)

    def refresh(self, snap):
        self._paint(snap)

    def _paint(self, snap):
        for v in self.views:
            v.update_view()
        inp = snap.last_input
        for name, cur in (("L2", inp.l2 if inp else 0), ("R2", inp.r2 if inp else 0)):
            r = self.ranges[name]
            self.bars[name].set_data(cur, r.lo, r.hi)
            ok = r.hi >= r.lo
            reach = ""
            if ok:
                reach = (" (0 " + ("есть" if r.lo <= 2 else "нет") + ", 255 " + ("есть" if r.hi >= 253 else "нет") + ")")
            self.tlabels[name].setText(f"{cur:3d}   мин {r.lo if ok else '-'}  макс {r.hi if ok else '-'}{reach}")
        up, right, down, left = hat_directions(inp.hat) if inp else (False,) * 4
        states = {"up": up, "right": right, "down": down, "left": left}
        for mask, _ in BUTTON_NAMES:
            states[mask] = bool(inp and inp.buttons & mask)
        for key, ch in self.chips.items():
            on = states.get(key, False)
            if ch.property("on") != on:
                ch.setProperty("on", on)
                ch.style().unpolish(ch)
                ch.style().polish(ch)


def QLabel_chip(text):
    lb = label(text, "chip")
    lb.setAlignment(Qt.AlignCenter)
    lb.setMinimumHeight(30)
    lb.setProperty("on", False)
    return lb
