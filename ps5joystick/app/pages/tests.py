"""Tests: trigger effects / HD haptics / rumble / lights, auto-stop, one at a time, big "Stop all"."""
import math

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QGridLayout, QHBoxLayout, QProgressBar, QPushButton,
                               QRadioButton, QSlider, QVBoxLayout, QWidget)

from ps5joystick.core.test_programs import (HD_HINTS, HD_TESTS, LIGHT_TESTS, RUMBLE_TESTS, TRIGGER_HINTS,
                                            TRIGGER_TESTS)

from ..widgets import Card, Page, label

COLS = 4


class TestsPage(Page):
    __test__ = False

    def __init__(self, vm, parent=None):
        super().__init__(parent)
        self.vm = vm
        self.buttons = {}
        self._playing = None

        # --- status + stop
        top = Card("Сейчас")
        row = QHBoxLayout()
        self.status = label("Ничего не идёт", "big")
        self.stop_btn = QPushButton("Стоп всё")
        self.stop_btn.setObjectName("stop")
        self.stop_btn.setMinimumHeight(44)
        self.stop_btn.setMinimumWidth(150)
        self.stop_btn.clicked.connect(self._stop)
        row.addWidget(self.status, 1)
        row.addWidget(self.stop_btn)
        top.lay.addLayout(row)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(8)
        top.lay.addWidget(self.bar)
        self.note = label("Каждый тест сам выключится через 5 с («Автомат» и «Пистолет» - через 8 с, звуки HD-хаптики - по длине) "
                          "и вернёт геймпад как было: курки свободны "
                          "(или как в игре), вибрация 0, подсветка и индикаторы как в игре или как заданы у нас.",
                          "muted", True)
        top.lay.addWidget(self.note)
        self.body.addWidget(top)

        # --- side selector
        sc = Card("На каком курке")
        srow = QHBoxLayout()
        self.side_group = QButtonGroup(self)
        self.sides = {}
        for key, text in (("l2", "L2"), ("r2", "R2"), ("both", "Оба")):
            rb = QRadioButton(text)
            self.side_group.addButton(rb)
            self.sides[key] = rb
            srow.addWidget(rb)
        self.sides["both"].setChecked(True)
        srow.addStretch(1)
        sc.lay.addLayout(srow)
        self.body.addWidget(sc)

        self._group("Курки (адаптивные триггеры)", TRIGGER_TESTS, TRIGGER_HINTS)
        self._hd_card()
        rc = self._group("Вибрация", RUMBLE_TESTS)
        rc.lay.addWidget(label("Это классическая эмуляция вибрации (два мотора); HD-хаптика (звук для вибро-катушек) - "
                               "в блоке выше.", "muted", True))
        rc.lay.addWidget(label("Левый мотор большой (низкий гул), правый маленький (мелкая дрожь) - так и задумано Sony.",
                               "muted", True))
        self._group("Подсветка", LIGHT_TESTS)
        self.msg = label("", "muted", True)
        self.body.addWidget(self.msg)
        self.body.addStretch(1)

    def _hd_card(self):
        """HD haptics: on/off, intensity, haptics inside the trigger tests, and the clip buttons."""
        card = self._group("HD-хаптика", HD_TESTS, HD_HINTS)
        hint = label("Это звук для вибро-катушек - ощущается как текстура, а не как ровная вибрация. "
                     "Левая рука = левая катушка.", "muted", True)
        self.hd_on = QCheckBox("HD-хаптика включена")
        self.hd_trig = QCheckBox("Хаптика в тестах курков (выстрелы, лук, щелчок, газ)")
        self.hd_slider = QSlider(Qt.Horizontal)
        self.hd_slider.setRange(0, 150)
        self.hd_slider.setSingleStep(5)
        self.hd_slider.setPageStep(10)
        self.hd_val = label("", "big")
        self.hd_val.setMinimumWidth(64)
        srow = QHBoxLayout()
        srow.addWidget(label("Интенсивность"))
        srow.addWidget(self.hd_slider, 1)
        srow.addWidget(self.hd_val)
        card.lay.insertWidget(1, hint)
        card.lay.insertWidget(2, self.hd_on)
        card.lay.insertLayout(3, srow)
        card.lay.insertWidget(4, self.hd_trig)
        self._hd_load()
        self.hd_on.toggled.connect(lambda on: self.vm.set_haptics_setting("haptics_enabled", bool(on)))
        self.hd_trig.toggled.connect(lambda on: self.vm.set_haptics_setting("haptics_in_triggers", bool(on)))
        self.hd_slider.valueChanged.connect(self._hd_gain)
        self.vm.settingsChanged.connect(self._hd_load)

    def _hd_load(self):
        s = self.vm.store
        for w, v in ((self.hd_on, s.get("haptics_enabled")), (self.hd_trig, s.get("haptics_in_triggers"))):
            w.blockSignals(True)
            w.setChecked(bool(v))
            w.blockSignals(False)
        self.hd_slider.blockSignals(True)
        self.hd_slider.setValue(int(s.get("haptics_gain")))
        self.hd_slider.blockSignals(False)
        self.hd_val.setText(f"{int(s.get('haptics_gain'))}%")

    def _hd_gain(self, v):
        self.hd_val.setText(f"{v}%")
        self.vm.set_haptics_setting("haptics_gain", int(v))

    def _group(self, title, tests, hints=None) -> Card:
        card = Card(title)
        grid = QGridLayout()
        grid.setSpacing(8)
        for i, (kind, text) in enumerate(tests):
            b = QPushButton(text)
            b.clicked.connect(lambda _=False, k=kind: self._start(k))
            if hints and kind in hints:
                cell = QWidget()
                cl = QVBoxLayout(cell)
                cl.setContentsMargins(0, 0, 0, 0)
                cl.setSpacing(2)
                cl.addWidget(b)
                cl.addWidget(label(hints[kind], "muted", True))
                cl.addStretch(1)
                grid.addWidget(cell, i // COLS, i % COLS)
            else:
                grid.addWidget(b, i // COLS, i % COLS)
            self.buttons[kind] = b
        card.lay.addLayout(grid)
        self.body.addWidget(card)
        return card

    def _side(self) -> str:
        for k, rb in self.sides.items():
            if rb.isChecked():
                return k
        return "both"

    def _start(self, kind):
        if kind.startswith("hd_") and not self.vm.store.get("haptics_enabled"):
            self.msg.setText("HD-хаптика выключена (галочка в блоке «HD-хаптика»)")
            return
        if self.vm.run_test(kind, self._side()):
            self.msg.setText("")
        else:
            self.msg.setText("Геймпад не подключён, проверить нельзя")
        self.refresh(self.vm.snap)

    def _stop(self):
        self.vm.stop_tests()
        self.refresh(self.vm.snap)

    def _mark(self, kind):
        if kind == self._playing:
            return
        self._playing = kind
        for k, b in self.buttons.items():
            b.setProperty("playing", k == kind)
            b.style().unpolish(b)
            b.style().polish(b)

    def refresh(self, snap):
        st = self.vm.test_status()
        if st is None:
            self.status.setText("Ничего не идёт")
            self.bar.setValue(0)
            self._mark(None)
        else:
            self.status.setText(f"Идёт: {st.label}, ещё {math.ceil(st.remaining)} с")
            self.bar.setValue(int(1000 * st.remaining / max(st.duration, 0.1)))
            self._mark(st.kind)
