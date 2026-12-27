"""Tray/window icon drawn with QPainter."""
from typing import Optional

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPixmap

OK, LOW, OFFLINE = "#d0c7bd", "#d63e3a", "#6b6663"


def state_color(connected: bool, pct: Optional[int], low_threshold: int) -> str:
    if not connected:
        return OFFLINE
    if pct is not None and pct < low_threshold:
        return LOW
    return OK


def make_icon(color: str, pct: Optional[int] = None) -> QIcon:
    icon = QIcon()
    for size in (16, 24, 32, 48, 64):
        icon.addPixmap(_pixmap(size, color, pct))
    return icon


def _pixmap(size: int, color: str, pct: Optional[int]) -> QPixmap:
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(size / 64.0, size / 64.0)
    body = QPainterPath()
    body.addRoundedRect(QRectF(4, 12, 56, 32), 14, 14)
    body.addEllipse(QRectF(4, 26, 22, 28))
    body.addEllipse(QRectF(38, 26, 22, 28))
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(color))
    p.drawPath(body.simplified())
    p.setBrush(QColor(9, 9, 9, 235))
    p.drawRoundedRect(QRectF(13, 24, 14, 5), 2, 2)
    p.drawRoundedRect(QRectF(17.5, 19.5, 5, 14), 2, 2)
    p.drawEllipse(QRectF(40, 20, 6, 6))
    p.drawEllipse(QRectF(48, 27, 6, 6))
    p.setBrush(QColor(0, 0, 0, 120))
    p.drawRoundedRect(QRectF(8, 54, 48, 8), 3, 3)
    if pct is not None:
        p.setBrush(QColor("#ffffff"))
        p.drawRoundedRect(QRectF(9, 55, max(2.0, 46 * pct / 100.0), 6), 2, 2)
    p.end()
    return pm
