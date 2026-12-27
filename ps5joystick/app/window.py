"""Main window in the HLRN style: own title bar, tabs on top, stacked pages. Close button hides to tray."""
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractButton, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea,
                               QStackedWidget, QVBoxLayout, QWidget)

from ps5joystick import __version__

from .pages.home import HomePage
from .pages.lightbar import LightbarPage
from .pages.profiles import ProfilesPage
from .pages.settings import SettingsPage
from .pages.sticks import SticksPage
from .pages.tests import TestsPage
from .pages.triggers import TriggersPage
from .theme import ASSETS, BLACK, COLORS, RED
from .widgets import label

EDGE = 8          # the window has no system frame: this many pixels at the border resize it
PAD = 18


class WindowButton(QAbstractButton):
    def __init__(self, sign: str, parent=None):
        super().__init__(parent)
        self.sign = sign
        self.setFixedSize(36, 28)
        self.setAttribute(Qt.WA_Hover)
        self.setFocusPolicy(Qt.NoFocus)
        self.setToolTip({"close": "Свернуть в трей", "max": "Развернуть", "min": "Свернуть"}[sign])

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if self.underMouse():
            p.fillRect(self.rect(), QColor(160, 32, 32) if self.sign == "close" else QColor(208, 199, 189, 34))
        p.setPen(QPen(QColor(COLORS["text"]), 1.3))
        c, d = QRectF(self.rect()).center(), 4.5
        if self.sign == "close":
            p.drawLine(c + QPointF(-d, -d), c + QPointF(d, d))
            p.drawLine(c + QPointF(-d, d), c + QPointF(d, -d))
        elif self.sign == "max":
            p.drawRoundedRect(QRectF(c.x() - d, c.y() - d, 2 * d, 2 * d), 2, 2)
        else:
            p.drawLine(c + QPointF(-d, 0), c + QPointF(d, 0))


class TitleBar(QWidget):
    """Logo, hlrn_ps5_gamepad, Settings and the window buttons. Drag moves the window, double click maximises it."""

    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.setFixedHeight(40)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        logo = QLabel()
        pm = QPixmap(str(ASSETS / "icon.png"))
        logo.setPixmap(pm.scaled(68, 68, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        logo.setScaledContents(True)
        logo.setFixedSize(34, 34)
        lay.addWidget(logo)
        lay.addSpacing(8)
        name = QLabel(f'<span style="color:{RED}">hlrn_</span>ps5_gamepad')
        f = QFont("Consolas")
        f.setPixelSize(25)
        f.setBold(True)
        name.setFont(f)
        name.setStyleSheet("font-size: 25px;")
        lay.addWidget(name)
        lay.addStretch(1)
        self.settings = QPushButton("Настройки")
        self.settings.setObjectName("settingsTab")
        self.settings.setCheckable(True)
        self.settings.setFocusPolicy(Qt.NoFocus)
        lay.addWidget(self.settings)
        lay.addSpacing(12)
        for sign, act in (("min", win.showMinimized), ("max", win.toggle_max), ("close", win.close)):
            b = WindowButton(sign)
            b.clicked.connect(act)
            lay.addWidget(b)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self.win.windowHandle():
            self.win.windowHandle().startSystemMove()

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.win.toggle_max()


class MainWindow(QWidget):
    PAGES = ["ГЛАВНАЯ", "ПОДСВЕТКА", "КУРКИ", "ТЕСТЫ", "СТИКИ И КНОПКИ", "ПРОФИЛИ", "Настройки"]

    def __init__(self, vm):
        super().__init__(None, Qt.Window | Qt.FramelessWindowHint | Qt.WindowMinMaxButtonsHint | Qt.WindowSystemMenuHint)
        self.vm = vm
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setMouseTracking(True)
        self.setWindowTitle(f"hlrn_ps5_gamepad {__version__}" + (" (демо)" if vm.demo else ""))
        self.setWindowIcon(QIcon(str(ASSETS / "icon.ico")))
        self.resize(980, 720)
        self.setMinimumSize(860, 520)
        self.quitting = False
        self._grunge = QPixmap(str(ASSETS / "grunge.png"))

        lay = QVBoxLayout(self)
        lay.setContentsMargins(PAD, 12, PAD, 12)
        lay.setSpacing(0)
        self.title = TitleBar(self)
        lay.addWidget(self.title)
        lay.addSpacing(18)

        tabs = QFrame()
        tabs.setObjectName("tabs")
        row = QHBoxLayout(tabs)
        row.setContentsMargins(3, 3, 3, 3)
        row.setSpacing(2)
        self.tabs = []
        for name in self.PAGES[:-1]:
            b = QPushButton(name)
            b.setObjectName("tab")
            b.setCheckable(True)
            b.setFocusPolicy(Qt.NoFocus)
            row.addWidget(b)
            self.tabs.append(b)
        self.tabs.append(self.title.settings)
        for i, b in enumerate(self.tabs):
            b.clicked.connect(lambda _=False, i=i: self.show_page(i))
        line = QHBoxLayout()
        line.addWidget(tabs)
        line.addStretch(1)
        lay.addLayout(line)
        lay.addSpacing(12)

        self.strip = QFrame()
        self.strip.setObjectName("strip")
        s = QHBoxLayout(self.strip)
        s.setContentsMargins(12, 7, 12, 7)
        self.strip_lb = label("", "", True)
        s.addWidget(self.strip_lb, 1)
        self.strip.hide()
        lay.addWidget(self.strip)
        self._strip_gap = QWidget()
        self._strip_gap.setFixedHeight(10)
        self._strip_gap.hide()
        lay.addWidget(self._strip_gap)

        self.stack = QStackedWidget()
        self.pages = [HomePage(vm), LightbarPage(vm), TriggersPage(vm), TestsPage(vm), SticksPage(vm),
                      ProfilesPage(vm), SettingsPage(vm)]
        for page in self.pages:
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            scroll.setWidget(page)
            scroll.viewport().setAutoFillBackground(False)
            page.setAutoFillBackground(False)
            self.stack.addWidget(scroll)
        lay.addWidget(self.stack, 1)
        self.show_page(0)
        vm.updated.connect(self._refresh)
        vm.profileChanged.connect(self._profile)
        vm.settingsChanged.connect(self.update)
        self._profile(vm.profile_name())

    # ---------------------------------------------------------------- content
    def _refresh(self, snap):
        if self.isVisible():
            self.pages[self.stack.currentIndex()].refresh(snap)

    def _profile(self, name: str):
        self.strip_lb.setText(f"Работает профиль: {name}. Пока игра запущена, он важнее общих настроек.")
        self.strip.setVisible(bool(name))
        self._strip_gap.setVisible(bool(name))

    def show_page(self, index: int):
        self.stack.setCurrentIndex(index)
        for i, b in enumerate(self.tabs):
            b.setChecked(i == index)

    # ---------------------------------------------------------------- look
    def paintEvent(self, _):
        p = QPainter(self)
        w = self.width()
        fill = QColor(BLACK)
        # Never fully clear: Windows lets the mouse through where a window has no pixels at all.
        fill.setAlpha(max(3, round(255 * (100 - self.vm.store.get("window_transparency")) / 100)))
        p.fillRect(self.rect(), fill)
        if self.vm.store.get("window_texture"):
            p.drawTiledPixmap(self.rect(), self._grunge)
        p.setPen(QColor(208, 199, 189, 46))
        p.drawRect(self.rect().adjusted(0, 0, -1, -1))
        p.setRenderHint(QPainter.Antialiasing)
        # Torn red line under the title, thinner towards the end.
        for a, b, dy, width in ((0.0, 0.34, 0.0, 2.0), (0.06, 0.52, 1.5, 1.2), (0.30, 0.78, 0.5, 0.7)):
            y = 59 + dy
            p.setPen(QPen(QColor(150, 30, 30), width))
            p.drawLine(QPointF(PAD + (w - 2 * PAD) * a, y), QPointF(PAD + (w - 2 * PAD) * b, y - 1))

    # ---------------------------------------------------------------- frame
    def toggle_max(self):
        self.showNormal() if self.isMaximized() else self.showMaximized()

    def _edges(self, pos):
        e = Qt.Edges()
        if self.isMaximized():
            return e
        if pos.x() < EDGE:
            e |= Qt.LeftEdge
        elif pos.x() >= self.width() - EDGE:
            e |= Qt.RightEdge
        if pos.y() < EDGE:
            e |= Qt.TopEdge
        elif pos.y() >= self.height() - EDGE:
            e |= Qt.BottomEdge
        return e

    def mouseMoveEvent(self, e):
        edges = self._edges(e.position())
        if edges in (Qt.LeftEdge | Qt.TopEdge, Qt.RightEdge | Qt.BottomEdge):
            self.setCursor(Qt.SizeFDiagCursor)
        elif edges in (Qt.RightEdge | Qt.TopEdge, Qt.LeftEdge | Qt.BottomEdge):
            self.setCursor(Qt.SizeBDiagCursor)
        elif edges & (Qt.LeftEdge | Qt.RightEdge):
            self.setCursor(Qt.SizeHorCursor)
        elif edges:
            self.setCursor(Qt.SizeVerCursor)
        else:
            self.unsetCursor()

    def leaveEvent(self, _):
        self.unsetCursor()

    def mousePressEvent(self, e):
        edges = self._edges(e.position())
        if e.button() == Qt.LeftButton and edges and self.windowHandle():
            self.windowHandle().startSystemResize(edges)

    def bring_up(self):
        if self.isMinimized() or not self.isVisible():
            self.showMaximized() if self.isMaximized() else self.showNormal()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, e):
        if self.quitting:
            e.accept()
        else:
            e.ignore()
            self.hide()
