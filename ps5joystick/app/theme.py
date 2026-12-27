"""HLRN look shared with hlrn_autostart: black, blood red, dirty white, sharp corners, Bahnschrift. Always dark."""
from pathlib import Path

from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication

ASSETS = Path(__file__).resolve().parent / "assets"

BLACK, BLOOD, RED = "#090909", "#721919", "#d63e3a"
COLORS = dict(bg=BLACK, card="#151414", text="#d0c7bd", muted="#98918d", accent=RED, border="#3a3634",
              hover="#2b2827", ok="#a9b18f", warn="#d9a441", bad="#a02020")


def veil(alpha: int) -> str:
    """Dirty white with transparency (0..255), for fills and lines."""
    return f"rgba(208,199,189,{alpha})"


def _stylesheet() -> str:
    c = COLORS
    tick = (ASSETS / "tick.png").as_posix()
    return f"""
    QWidget {{ font-size: 14px; color: {c['text']}; }}
    #page, #root, QStackedWidget, QScrollArea, QScrollArea > QWidget > QWidget#page {{ background: transparent;
        border: none; }}
    QFrame#tabs {{ background: rgba(0,0,0,60); border: 1px solid {veil(26)}; border-radius: 2px; }}
    QPushButton#tab, QPushButton#settingsTab {{ background: transparent; border: none; border-radius: 2px;
        padding: 7px 13px; color: {c['text']}; }}
    QPushButton#tab:hover, QPushButton#settingsTab:hover {{ background: {veil(38)}; color: white; }}
    QPushButton#tab:checked, QPushButton#settingsTab:checked {{ background: {BLOOD}; color: #f0e8e0; }}
    QFrame#card {{ background: {veil(10)}; border: 1px solid {veil(26)}; border-radius: 2px; }}
    QFrame#card QLabel {{ background: transparent; }}
    QFrame#strip {{ background: rgba(114,25,25,120); border: 1px solid {BLOOD}; border-radius: 2px; }}
    QLabel#cardTitle {{ color: {RED}; font-size: 16px; }}
    QLabel#big {{ font-size: 20px; }}
    QLabel#muted {{ color: {c['muted']}; font-size: 13px; }}
    QPushButton {{ background: {veil(18)}; border: none; border-radius: 2px; padding: 7px 14px; color: {c['text']}; }}
    QPushButton:hover {{ background: {veil(38)}; color: white; }}
    QPushButton:pressed {{ background: {veil(56)}; }}
    QPushButton:disabled {{ color: #5d5855; }}
    QPushButton#primary, QPushButton#stop {{ background: {BLOOD}; color: white; }}
    QPushButton#primary:hover, QPushButton#stop:hover {{ background: #962222; }}
    QPushButton#primary:disabled {{ background: {veil(18)}; color: #5d5855; }}
    QPushButton#stop {{ font-size: 16px; }}
    QPushButton#swatch {{ border-radius: 2px; border: 1px solid {veil(60)}; padding: 0; }}
    QPushButton#swatch:hover {{ border: 2px solid {c['text']}; }}
    QPushButton[playing="true"] {{ background: {BLOOD}; color: white; }}
    QRadioButton, QCheckBox {{ spacing: 8px; background: transparent; }}
    QRadioButton:disabled, QCheckBox:disabled, QLabel:disabled {{ color: #5d5855; }}
    QRadioButton::indicator, QCheckBox::indicator {{ width: 16px; height: 16px; border: 1px solid {veil(90)};
        background: rgba(0,0,0,90); }}
    QRadioButton::indicator {{ border-radius: 9px; }}
    QCheckBox::indicator {{ border-radius: 2px; }}
    QRadioButton::indicator:hover, QCheckBox::indicator:hover {{ border-color: {c['text']}; }}
    QRadioButton::indicator:checked {{ border-color: {RED}; background: qradialgradient(cx:0.5, cy:0.5,
        radius:0.5, fx:0.5, fy:0.5, stop:0 {RED}, stop:0.55 {RED}, stop:0.65 transparent); }}
    QCheckBox::indicator:checked {{ border-color: {BLOOD}; background: {BLOOD}; image: url("{tick}"); }}
    QSlider {{ background: transparent; }}
    QSlider::groove:horizontal {{ height: 6px; background: {veil(26)}; border-radius: 1px; }}
    QSlider::sub-page:horizontal {{ background: {BLOOD}; border-radius: 1px; }}
    QSlider::handle:horizontal {{ width: 9px; height: 18px; margin: -6px 0; border-radius: 2px;
        background: {c['text']}; }}
    QSlider::handle:horizontal:hover {{ background: white; }}
    QFrame#card QLabel#chip {{ background: {veil(14)}; border: 1px solid {veil(26)}; border-radius: 2px;
        color: {c['muted']}; padding: 2px 6px; }}
    QFrame#card QLabel#chip[on="true"] {{ background: {BLOOD}; border-color: {RED}; color: white; }}
    QFrame#card QLabel#badge {{ border: 1px solid rgba(214,62,58,140); border-radius: 1px; color: {RED};
        font-size: 12px; padding: 1px 7px; }}
    QProgressBar {{ background: {veil(26)}; border: none; border-radius: 1px; }}
    QProgressBar::chunk {{ background: {RED}; border-radius: 1px; }}
    QComboBox, QLineEdit {{ background: rgba(0,0,0,90); border: 1px solid {veil(46)}; border-radius: 2px;
        padding: 5px 9px; selection-background-color: {BLOOD}; }}
    QComboBox:hover {{ border-color: {veil(110)}; }}
    QComboBox QAbstractItemView, QMenu {{ background: #121010; border: 1px solid {BLOOD}; color: {c['text']};
        selection-background-color: {BLOOD}; selection-color: white; outline: 0; }}
    QMenu::item {{ padding: 7px 26px; }}
    QMenu::item:selected {{ background: {BLOOD}; color: white; }}
    QMenu::separator {{ height: 1px; background: {veil(26)}; margin: 4px 8px; }}
    QScrollBar:vertical {{ background: transparent; width: 8px; margin: 0; }}
    QScrollBar::handle:vertical {{ background: {veil(50)}; min-height: 30px; border-radius: 2px; }}
    QScrollBar::handle:vertical:hover {{ background: {veil(100)}; }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
    QToolTip {{ background: #121010; color: {c['text']}; border: 1px solid {BLOOD}; padding: 4px; }}
    """


def install(app: QApplication):
    c = COLORS
    app.setStyle("Fusion")
    pal = QPalette()
    for role, col in ((QPalette.Window, "#121010"), (QPalette.WindowText, c["text"]), (QPalette.Base, c["card"]),
                      (QPalette.AlternateBase, c["hover"]), (QPalette.Text, c["text"]),
                      (QPalette.Button, c["hover"]), (QPalette.ButtonText, c["text"]),
                      (QPalette.ToolTipBase, c["card"]), (QPalette.ToolTipText, c["text"]),
                      (QPalette.Highlight, BLOOD), (QPalette.HighlightedText, "#ffffff"),
                      (QPalette.Mid, c["border"]), (QPalette.PlaceholderText, c["muted"])):
        pal.setColor(role, QColor(col))
    for role in (QPalette.Text, QPalette.ButtonText, QPalette.WindowText):
        pal.setColor(QPalette.Disabled, role, QColor("#5d5855"))
    app.setPalette(pal)
    f = QFont("Bahnschrift")          # ships with Windows 10 and 11
    f.setPixelSize(14)
    app.setFont(f)
    app.setStyleSheet(_stylesheet())
