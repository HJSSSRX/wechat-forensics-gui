# -*- coding: utf-8 -*-
"""轻量矢量风格图标。

产品只内置 PySide6-Essentials（QtCore/QtGui/QtWidgets），没有 QtSvg。
这里用 QPainter 在 24×24 网格上画简洁线性图标，并按 2× 像素密度生成 QPixmap，
保证侧栏、卡片在小尺寸下依然清晰。
"""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QColor, QFont, QIcon, QPainter, QPainterPath, QPen,
                           QPixmap, QPolygonF)

_ICON_NAMES = {
    "home", "case", "overview", "chat", "contacts", "clock", "search",
    "money", "report", "toolbox", "shield", "folder", "refresh", "play",
    "check", "external", "help", "settings", "spark", "download", "close",
}


def _pen(color: str, width: float = 1.8) -> QPen:
    pen = QPen(QColor(color), width)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    return pen


def _draw(p: QPainter, name: str, color: str) -> None:
    """在 24×24 逻辑坐标系中画图标（线条风格）。"""
    p.setPen(_pen(color))
    p.setBrush(Qt.NoBrush)

    if name == "home":
        p.drawPolyline(QPolygonF([QPointF(3, 11), QPointF(12, 3.5), QPointF(21, 11)]))
        path = QPainterPath()
        path.moveTo(5.5, 9.5)
        path.lineTo(5.5, 20)
        path.lineTo(18.5, 20)
        path.lineTo(18.5, 9.5)
        p.drawPath(path)
        p.drawLine(QPointF(10, 20), QPointF(10, 14.5))
        p.drawLine(QPointF(10, 14.5), QPointF(14, 14.5))
        p.drawLine(QPointF(14, 14.5), QPointF(14, 20))
    elif name == "case":
        path = QPainterPath()
        path.moveTo(3, 7)
        path.lineTo(9, 7)
        path.lineTo(11, 9.2)
        path.lineTo(21, 9.2)
        path.lineTo(21, 19.5)
        path.lineTo(3, 19.5)
        path.closeSubpath()
        p.drawPath(path)
        p.drawLine(QPointF(3, 7), QPointF(3, 5.5))
        p.drawLine(QPointF(3, 5.5), QPointF(8.5, 5.5))
        p.drawLine(QPointF(8.5, 5.5), QPointF(10.5, 7.5))
    elif name == "overview":
        p.drawLine(QPointF(4, 20), QPointF(20, 20))
        for x, y, h in ((6, 15, 5), (11, 10, 10), (16, 6, 14)):
            p.drawRoundedRect(QRectF(x, y, 3.2, h), 0.8, 0.8)
    elif name == "chat":
        path = QPainterPath()
        path.addRoundedRect(QRectF(3, 4.5, 18, 13), 3, 3)
        p.drawPath(path)
        p.drawPolyline(QPolygonF([QPointF(8, 17.5), QPointF(7, 21), QPointF(12.5, 17.5)]))
        p.drawLine(QPointF(7.5, 10), QPointF(16.5, 10))
        p.drawLine(QPointF(7.5, 13.5), QPointF(13.5, 13.5))
    elif name == "contacts":
        p.drawEllipse(QRectF(8, 3.5, 8, 8))
        p.drawArc(QRectF(4.5, 13, 15, 12), 0, 180 * 16)
        p.drawEllipse(QRectF(2.5, 9.5, 4.5, 4.5))
        p.drawEllipse(QRectF(17, 9.5, 4.5, 4.5))
    elif name == "clock":
        p.drawEllipse(QRectF(3, 3, 18, 18))
        p.drawLine(QPointF(12, 7), QPointF(12, 12))
        p.drawLine(QPointF(12, 12), QPointF(16, 14.5))
    elif name == "search":
        p.drawEllipse(QRectF(3.5, 3.5, 12.5, 12.5))
        p.drawLine(QPointF(14.5, 14.5), QPointF(20.5, 20.5))
        p.drawLine(QPointF(7, 9.5), QPointF(12.5, 9.5))
        p.drawLine(QPointF(7, 12.5), QPointF(10.5, 12.5))
    elif name == "money":
        p.drawEllipse(QRectF(3, 3, 18, 18))
        font = QFont("Segoe UI", 10)
        font.setBold(True)
        p.setFont(font)
        p.drawText(QRectF(3, 3, 18, 18), Qt.AlignCenter, "¥")
    elif name == "report":
        path = QPainterPath()
        path.moveTo(5, 3)
        path.lineTo(14, 3)
        path.lineTo(19.5, 8.5)
        path.lineTo(19.5, 21)
        path.lineTo(5, 21)
        path.closeSubpath()
        p.drawPath(path)
        p.drawPolyline(QPolygonF([QPointF(14, 3), QPointF(14, 8.5), QPointF(19.5, 8.5)]))
        for y in (12, 15.5, 18.5):
            p.drawLine(QPointF(8, y), QPointF(16, y))
    elif name == "toolbox":
        p.drawRoundedRect(QRectF(3, 8, 18, 12.5), 2.2, 2.2)
        p.drawLine(QPointF(3, 12.5), QPointF(21, 12.5))
        path = QPainterPath()
        path.moveTo(8, 8)
        path.lineTo(8, 5.5)
        path.quadTo(8, 4.5, 9, 4.5)
        path.lineTo(15, 4.5)
        path.quadTo(16, 4.5, 16, 5.5)
        path.lineTo(16, 8)
        p.drawPath(path)
        p.drawLine(QPointF(12, 11), QPointF(12, 15))
    elif name == "shield":
        path = QPainterPath()
        path.moveTo(12, 2.5)
        path.lineTo(20, 5.5)
        path.lineTo(20, 11.5)
        path.quadTo(19.5, 17.5, 12, 21.5)
        path.quadTo(4.5, 17.5, 4, 11.5)
        path.lineTo(4, 5.5)
        path.closeSubpath()
        p.drawPath(path)
        p.drawPolyline(QPolygonF([QPointF(8.5, 12), QPointF(11, 14.5), QPointF(15.5, 9.5)]))
    elif name == "folder":
        path = QPainterPath()
        path.moveTo(3, 6)
        path.lineTo(9, 6)
        path.lineTo(11, 8)
        path.lineTo(21, 8)
        path.lineTo(21, 19.5)
        path.lineTo(3, 19.5)
        path.closeSubpath()
        p.drawPath(path)
    elif name == "refresh":
        p.drawArc(QRectF(4, 4, 16, 16), 35 * 16, 300 * 16)
        p.drawPolyline(QPolygonF([QPointF(16.5, 4), QPointF(18.5, 8.5), QPointF(13.5, 8.5)]))
        p.drawPolyline(QPolygonF([QPointF(7, 19.5), QPointF(5, 15), QPointF(10, 15)]))
    elif name == "play":
        p.setBrush(QColor(color))
        p.drawPolygon(QPolygonF([QPointF(8, 5), QPointF(19, 12), QPointF(8, 19)]))
    elif name == "check":
        p.setPen(_pen(color, 2.2))
        p.drawPolyline(QPolygonF([QPointF(4.5, 12.5), QPointF(9.5, 17.5), QPointF(19.5, 6.5)]))
    elif name == "external":
        p.drawPolyline(QPolygonF([QPointF(13, 5), QPointF(19, 5), QPointF(19, 11)]))
        p.drawLine(QPointF(19, 5), QPointF(11, 13))
        path = QPainterPath()
        path.moveTo(10, 5)
        path.lineTo(5, 5)
        path.lineTo(5, 19)
        path.lineTo(19, 19)
        path.lineTo(19, 14)
        p.drawPath(path)
    elif name == "help":
        p.drawEllipse(QRectF(3, 3, 18, 18))
        font = QFont("Segoe UI", 10)
        font.setBold(True)
        p.setFont(font)
        p.drawText(QRectF(3, 2.5, 18, 18), Qt.AlignCenter, "?")
    elif name == "settings":
        p.drawEllipse(QRectF(4, 4, 16, 16))
        p.drawEllipse(QRectF(9, 9, 6, 6))
        for deg in range(0, 360, 45):
            a = math.radians(deg)
            p.drawLine(QPointF(12 + 6.4 * math.cos(a), 12 + 6.4 * math.sin(a)),
                       QPointF(12 + 9.2 * math.cos(a), 12 + 9.2 * math.sin(a)))
    elif name == "spark":
        p.drawLine(QPointF(12, 3), QPointF(12, 21))
        p.drawLine(QPointF(3, 12), QPointF(21, 12))
        p.drawLine(QPointF(6, 6), QPointF(18, 18))
        p.drawLine(QPointF(18, 6), QPointF(6, 18))
    elif name == "download":
        p.drawLine(QPointF(12, 3), QPointF(12, 15))
        p.drawPolyline(QPolygonF([QPointF(7.5, 10.5), QPointF(12, 15), QPointF(16.5, 10.5)]))
        p.drawPolyline(QPolygonF([QPointF(4, 16), QPointF(4, 20), QPointF(20, 20), QPointF(20, 16)]))
    elif name == "close":
        p.drawLine(QPointF(5, 5), QPointF(19, 19))
        p.drawLine(QPointF(19, 5), QPointF(5, 19))


def pixmap(name: str, color: str = "#8fa6c8", size: int = 20, dpr: float = 2.0) -> QPixmap:
    if name not in _ICON_NAMES:
        name = "spark"
    pm = QPixmap(int(round(size * dpr)), int(round(size * dpr)))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.scale(size / 24.0, size / 24.0)
    _draw(p, name, color)
    p.end()
    return pm


def icon(name: str, color: str = "#8fa6c8", selected: str = "#ffffff", size: int = 20) -> QIcon:
    ico = QIcon()
    ico.addPixmap(pixmap(name, color, size), QIcon.Normal, QIcon.Off)
    ico.addPixmap(pixmap(name, selected, size), QIcon.Normal, QIcon.On)
    ico.addPixmap(pixmap(name, "#64748b", size), QIcon.Disabled, QIcon.Off)
    return ico
