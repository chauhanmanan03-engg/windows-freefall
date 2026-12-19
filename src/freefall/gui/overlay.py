"""Click-through transparent Windows overlay for Skydive-style target rings and Guide annotations."""

from __future__ import annotations

import ctypes
import sys
from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QApplication, QWidget

WDA_EXCLUDEFROMCAPTURE = 0x00000011


@dataclass
class OverlayShape:
    kind: str  # pulse | point | circle | highlight | arrow
    x1: float
    y1: float
    x2: float = 0.0
    y2: float = 0.0
    label: str = ""
    color: str = "#0EA5E9"


class OverlayCanvas(QWidget):
    """Full-screen click-through, capture-excluded visual feedback layer."""

    def __init__(self) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self._shapes: list[OverlayShape] = []
        self._clear_timer = QTimer(self)
        self._clear_timer.setSingleShot(True)
        self._clear_timer.timeout.connect(self.clear_all)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if sys.platform == "win32":
            try:
                hwnd = int(self.winId())
                ctypes.WinDLL("user32", use_last_error=True).SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
            except Exception:
                pass

    def _fit_screen(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is not None:
            self.setGeometry(screen.geometry())

    def show_pulse(self, x: float, y: float, label: str = "", ttl_ms: int = 1300) -> None:
        self._fit_screen()
        self._shapes = [OverlayShape(kind="pulse", x1=x, y1=y, label=label)]
        self.show()
        self.update()
        self._clear_timer.start(ttl_ms)

    def add_shape(self, shape: OverlayShape, ttl_ms: int = 6000) -> None:
        self._fit_screen()
        self._shapes.append(shape)
        self.show()
        self.update()
        if ttl_ms > 0:
            self._clear_timer.start(ttl_ms)

    def clear_all(self) -> None:
        self._shapes.clear()
        self.update()
        self.hide()

    def paintEvent(self, event) -> None:
        if not self._shapes:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        dpr = self.devicePixelRatioF() or 1.0
        ox = self.geometry().x()
        oy = self.geometry().y()

        for s in self._shapes:
            # Incoming coordinates are physical pixels from capture; convert to logical Qt coords.
            x1 = s.x1 / dpr - ox
            y1 = s.y1 / dpr - oy
            x2 = s.x2 / dpr - ox
            y2 = s.y2 / dpr - oy
            col = QColor(s.color)

            if s.kind in {"pulse", "point"}:
                halo = QColor(col)
                halo.setAlpha(48)
                p.setBrush(halo)
                p.setPen(QPen(col, 2.5))
                p.drawEllipse(QPointF(x1, y1), 18, 18)
                p.setBrush(col)
                p.setPen(Qt.PenStyle.NoPen)
                p.drawEllipse(QPointF(x1, y1), 5, 5)
            elif s.kind == "circle":
                r = max(12.0, s.x2 / dpr)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(col, 3.0))
                p.drawEllipse(QPointF(x1, y1), r, r)
            elif s.kind == "highlight":
                w = max(10.0, s.x2 / dpr)
                h = max(10.0, s.y2 / dpr)
                fill = QColor(col)
                fill.setAlpha(40)
                p.setBrush(fill)
                p.setPen(QPen(col, 2.5))
                p.drawRoundedRect(QRectF(x1, y1, w, h), 8, 8)
            elif s.kind == "arrow":
                p.setPen(QPen(col, 3.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawLine(QPointF(x1, y1), QPointF(x2, y2))
                # Arrowhead
                import math

                ang = math.atan2(y2 - y1, x2 - x1)
                head = 12.0
                p1 = QPointF(x2 - head * math.cos(ang - 0.45), y2 - head * math.sin(ang - 0.45))
                p2 = QPointF(x2 - head * math.cos(ang + 0.45), y2 - head * math.sin(ang + 0.45))
                path = QPainterPath(QPointF(x2, y2))
                path.lineTo(p1)
                path.lineTo(p2)
                path.closeSubpath()
                p.fillPath(path, col)

            if s.label:
                p.setFont(QFont("Segoe UI", 10, QFont.Weight.DemiBold))
                metrics = p.fontMetrics()
                tw = metrics.horizontalAdvance(s.label) + 18
                th = metrics.height() + 10
                bx = max(8.0, min(self.width() - tw - 8.0, x1 + 18))
                by = max(8.0, y1 - th - 10)
                p.setBrush(QColor(255, 255, 255, 242))
                p.setPen(QPen(col, 1.5))
                p.drawRoundedRect(QRectF(bx, by, tw, th), 8, 8)
                p.setPen(QColor("#0F172A"))
                p.drawText(QRectF(bx, by, tw, th), Qt.AlignmentFlag.AlignCenter, s.label)
        p.end()
