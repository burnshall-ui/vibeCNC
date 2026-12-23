"""Orbit camera for the plotter's existing playback. No second simulation."""

import math

import numpy as np
from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtGui import QColor, QImage, QPainter, QPen, QLinearGradient
from PyQt6.QtWidgets import QWidget

from .lathe_gl import Renderer, STEEL, edges, tool_mesh
from .stock_model import tool_at


class OrbitView(QWidget):
    def __init__(self, plot):
        super().__init__(plot)
        self.plot = plot
        self.renderer = None
        self.error = ""
        self.paths = False
        self.last = None
        self.program = None
        self.reset()
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    def reset(self, yaw=32, pitch=19):
        self.yaw, self.pitch = yaw, pitch
        self.pan = QPointF()
        self.zoom = 1.0
        self.update()

    def mousePressEvent(self, event):
        self.last = event.position()
        self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseReleaseEvent(self, event):
        self.last = None
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    def mouseMoveEvent(self, event):
        if self.last is None:
            return
        delta = event.position() - self.last
        self.last = event.position()
        if event.buttons() & Qt.MouseButton.LeftButton:
            self.yaw = (self.yaw - delta.x() * 0.45) % 360
            self.pitch = (self.pitch + delta.y() * 0.45) % 360
        else:
            self.pan += delta
        self.update()

    def wheelEvent(self, event):
        old = self.zoom
        self.zoom = min(40.0, max(0.05, old * 1.15 ** (event.angleDelta().y() / 120)))
        anchor = event.position() - QPointF(self.width() / 2, self.height() / 2)
        self.pan = anchor + (self.pan - anchor) * (self.zoom / old)
        self.update()

    def mouseDoubleClickEvent(self, event):
        self.reset()

    def basis(self):
        y, p = map(math.radians, (self.yaw, self.pitch))
        sy, cy, sp, cp = math.sin(y), math.cos(y), math.sin(p), math.cos(p)
        return np.array([[cy, 0, -sy], [-sy * sp, cp, -cy * sp], [sy * cp, sp, cy * cp]])

    def frame(self, program):
        if program is self.program:
            return
        self.program = program
        if program.stock:
            s = program.stock
            self.centre = (s.z_front - s.length / 2, 0, 0)
            self.span = max(1.0, math.hypot(s.length, s.diameter))
            self.height_span = max(1.0, s.diameter + 0.18 * s.length)
        else:
            points = [(z, x / 2) for move in program.moves for x, z in self.plot._points_of(move)]
            bounds = np.asarray(points or [(0, 0)])
            self.centre = (*((bounds.min(0) + bounds.max(0)) / 2), 0)
            self.span = max(1.0, np.linalg.norm(np.ptp(bounds, axis=0)))
            self.height_span = self.span
        self.reset()

    def lines(self):
        groups = {}
        for move in self.program.moves:
            points = self.plot._points_of(move)
            data = groups.setdefault(self.plot._colour_of(move), [])
            for pair in zip(points, points[1:]):
                data.extend((z, x / 2, 0, 0, 0, 1) for x, z in pair)
        for color, data in groups.items():
            yield "line", data, QColor(color).getRgbF()[:3]

    def render_scene(self, camera):
        plot = self.plot
        if self.renderer is None:
            self.renderer = Renderer()
        r = self.renderer
        w, h = self.width(), self.height()
        density = min(self.devicePixelRatioF(), 2048 / max(w, h))
        size = max(1, round(w * density)), max(1, round(h * density))
        factor = self.zoom * min(1.7 * w, 1.65 * h * self.span / self.height_span) / self.span
        # The first row read from OpenGL is the top row of the QImage.
        scale = (factor / w, -factor / h, -1 / max(1000.0, 4 * self.span))
        pan = (2 * self.pan.x() / w, 2 * self.pan.y() / h)
        point = plot._tool_point()
        tip = None
        with r.ctx:
            shapes = plot._stock_drawn if self.program.stock else None
            r.replace(
                "stock",
                shapes,
                lambda: [("strip", edges(shapes["outlines"]), STEEL)] if shapes else [],
            )
            if point is not None:
                line = self.program.moves[plot._current_move()].line
                record = plot.parser.tool_items.get(tool_at(line, plot._changes))
                r.replace("tool", record, lambda: tool_mesh(record))
                tip = (point[1], point[0] / 2, 0)
            paths = self.paths or not self.program.stock
            if paths:
                r.replace("path", self.program, self.lines)
            data = r.draw(size, camera, scale, pan, self.centre, tip, paths)
        return QImage(data, *size, QImage.Format.Format_RGBA8888_Premultiplied).copy()

    def paintEvent(self, event):
        with QPainter(self) as painter:
            w, h = self.width(), self.height()
            gradient = QLinearGradient(0, 0, 0, h)
            gradient.setColorAt(0, QColor("#1e3044"))
            gradient.setColorAt(1, QColor("#080f19"))
            painter.fillRect(self.rect(), gradient)
            painter.setPen(QColor("#102dc6ff"))
            for x in range(w // 2 % 40, w, 40):
                painter.drawLine(x, 0, x, h)
            for y in range(h // 2 % 40, h, 40):
                painter.drawLine(0, y, w, y)
            program = self.plot.toolpath
            if program and not self.error:
                self.frame(program)
                camera = self.basis()
                try:
                    painter.drawImage(self.rect(), self.render_scene(camera))
                except Exception as exc:
                    self.error = f"3D unavailable · {exc}\nSwitch to 2D for the section view."
                if not self.error:
                    self.overlay(painter, camera)
                    return
            painter.setPen(QColor("#ffce72"))
            painter.drawText(
                self.rect(),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                self.error or "Load a program to see the 3D view",
            )

    def overlay(self, painter, camera):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        origin = QPointF(48, self.height() - 50)
        for axis, vector, color in zip("ZXY", camera.T, ("#71baff", "#fa737d", "#56deb0")):
            end = origin + QPointF(vector[0], -vector[1]) * 28
            painter.setPen(QPen(QColor(color), 2))
            painter.drawLine(origin, end)
            painter.drawText(end + QPointF(3, -2), axis)
        painter.setPen(QColor("#abc4da"))
        stock = self.program.stock
        label = (
            f"Ø {stock.diameter:g}  ×  {stock.length:g} mm"
            if stock
            else "Path only · add (STOCK D40 L60)"
        )
        painter.drawText(14, 24, f"ORBIT    /    {label}    /    {self.zoom:.2f}×")
        point = self.plot._tool_point()
        if point is not None and self.width() >= 560:
            painter.setPen(QColor("#ffc762"))
            painter.drawText(self.width() - 218, 24, f"X  {point[0]:.3f}     Z  {point[1]:.3f}")
        if self.plot._collisions:
            painter.fillRect(10, 33, 258, 25, QColor("#8e2934"))
            painter.setPen(QColor("white"))
            painter.drawText(16, 51, "Chuck collision in program · see 2D")
        if self.width() > 465:
            painter.setPen(QColor("#9bb4cc"))
            painter.drawText(
                100, self.height() - 16, "Drag to orbit   ·   Right drag to pan   ·   Wheel to zoom"
            )

    def shutdown(self):
        if self.renderer:
            self.renderer.close()
            self.renderer = None
