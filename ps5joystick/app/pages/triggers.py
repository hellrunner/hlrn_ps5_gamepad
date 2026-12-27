"""Triggers: as in game / off, strength slider, test effects with auto-reset."""
import math

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QButtonGroup, QGridLayout, QHBoxLayout, QPushButton, QRadioButton, QSlider

from ps5joystick.core.test_programs import LABELS, TRIGGER_HINTS

from ..widgets import Card, Page, label

# The checks worth having here; the Tests page has all of them.
CHECKS = ["tight", "click", "pistol", "machinegun", "bow", "gas", "machine"]
COLS = 4


class TriggersPage(Page):
    def __init__(self, vm, parent=None):
        super().__init__(parent)
        self.vm = vm
        self._offline = False

        card = Card("Режим")
        self.group = QButtonGroup(self)
        self.radios = {}
        for key, text in (("game", "Как в игре"), ("off", "Выключить")):
            rb = QRadioButton(text)
            self.group.addButton(rb)
            self.radios[key] = rb
            card.lay.addWidget(rb)
            rb.toggled.connect(lambda on, k=key: on and vm.set_setting("trigger_mode", k))
        card.lay.addWidget(label("Как в игре: ничего не меняется, игра управляет курками сама.", "muted", True))
        self.body.addWidget(card)

        sc = Card("Сила эффектов")
        row = QHBoxLayout()
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, 150)
        self.slider.setSingleStep(5)
        self.slider.setPageStep(10)
        self.val = label("", "big")
        self.val.setMinimumWidth(64)
        row.addWidget(self.slider, 1)
        row.addWidget(self.val)
        sc.lay.addLayout(row)
        sc.lay.addWidget(label("100% = как задумано игрой. 0% = эффекты выключены.", "muted", True))
        self.body.addWidget(sc)
        self.slider.valueChanged.connect(self._slider)

        tc = Card("Проверка")
        top = QHBoxLayout()
        self.status = label("", "", True)
        top.addWidget(self.status, 1)
        self.stop_btn = QPushButton("Стоп")
        self.stop_btn.clicked.connect(self._stop)
        top.addWidget(self.stop_btn)
        tc.lay.addLayout(top)
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(4)
        self.buttons = {}
        for n, kind in enumerate(CHECKS):
            b = QPushButton(LABELS[kind])
            b.clicked.connect(lambda _=False, k=kind: self._test(k))
            hint = label(TRIGGER_HINTS[kind], "muted", True)
            hint.setAlignment(Qt.AlignTop)
            row, col = n // COLS * 2, n % COLS
            grid.addWidget(b, row, col)
            grid.addWidget(hint, row + 1, col)
            grid.setColumnStretch(col, 1)
            self.buttons[kind] = b
        tc.lay.addLayout(grid)
        self.body.addWidget(tc)
        self.body.addStretch(1)
        self._load()
        self.refresh(vm.snap)
        vm.settingsChanged.connect(self._load)

    def _load(self):
        s = self.vm.store
        rb = self.radios[s.get("trigger_mode")]
        rb.blockSignals(True)
        rb.setChecked(True)
        rb.blockSignals(False)
        self.slider.blockSignals(True)
        self.slider.setValue(s.get("trigger_scale"))
        self.slider.blockSignals(False)
        self.val.setText(f"{s.get('trigger_scale')}%")

    def _slider(self, v):
        self.val.setText(f"{v}%")
        self.vm.set_setting("trigger_scale", int(v))

    def _test(self, kind):
        self._offline = not self.vm.run_test(kind)
        self.refresh(self.vm.snap)

    def _stop(self):
        self.vm.stop_tests()
        self.refresh(self.vm.snap)

    def refresh(self, snap):
        st = self.vm.test_status()
        if st:
            self.status.setText(f"Идёт: {st.label}, ещё {math.ceil(st.remaining)} с. Нажимай L2 и R2.")
        elif self._offline and not snap.bt_connected:
            self.status.setText("Геймпад не подключён, проверить нельзя")
        else:
            self._offline = False
            self.status.setText("Нажми на проверку, потом на L2 или R2. Эффект сам выключится через несколько секунд.")
        self.stop_btn.setEnabled(st is not None)
        for kind, b in self.buttons.items():
            on = bool(st and st.kind == kind)
            if bool(b.property("playing")) != on:
                b.setProperty("playing", on)
                b.style().unpolish(b)
                b.style().polish(b)
