# SPDX-License-Identifier: GPL-3.0-or-later
"""基于 Qt 的距离图表与实跑轨迹；保留缺口，绘图不改变分析数据。"""

from __future__ import annotations

import math

from PySide2.QtCore import QPointF, QRectF, Qt, Signal
from PySide2.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide2.QtWidgets import QWidget


CURRENT_COLOR = "#22C9E5"
REFERENCE_COLOR = "#F5AF39"


def reduce_trace(points, limit=3000):
    """每组保留极值与首尾，减少绘制点数；空值始终切断路径。"""
    if len(points) <= limit:
        return points
    step = max(1, math.ceil(len(points) / limit * 4))
    result = []
    for offset in range(0, len(points), step):
        group = points[offset:offset + step]
        if any(point is None for point in group):
            result.extend(group)
            continue
        selected = {0, len(group) - 1, min(range(len(group)), key=lambda i: group[i][1]),
                    max(range(len(group)), key=lambda i: group[i][1])}
        result.extend(group[index] for index in sorted(selected))
    return result


class TelemetryChart(QWidget):
    cursorChanged = Signal(float)
    rangeSelected = Signal(float, float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setMinimumSize(480, 360)
        self.rows = []
        self.full_range = (0.0, 1.0)
        self.visible_range = None
        self.cursor = None
        self.drag_start = None
        self.setToolTip("移动鼠标联动赛道定位；滚轮缩放；拖动选择距离范围；双击恢复整圈。")

    def set_rows(self, rows):
        # 每行：(标题, 单位, [(图例, 颜色, 是否虚线, 距离曲线)])。
        self.rows = [(title, unit, [(name, color, dashed, reduce_trace(points))
                                   for name, color, dashed, points in series])
                     for title, unit, series in rows]
        distances = [point[0] for _, _, series in self.rows for _, _, _, points in series for point in points if point]
        self.full_range = (min(distances), max(distances)) if distances else (0.0, 1.0)
        if self.full_range[1] <= self.full_range[0]:
            self.full_range = (self.full_range[0], self.full_range[0] + 1)
        self.visible_range = None
        self.cursor = None
        self.update()

    def set_cursor(self, distance):
        self.cursor = distance
        self.update()

    def set_range(self, start, end):
        low, high = self.full_range
        start, end = max(low, start), min(high, end)
        if end - start > 2:
            self.visible_range = (start, end)
        self.update()

    def reset_range(self):
        self.visible_range = None
        self.update()

    def distance_at(self, x):
        low, high = self.visible_range or self.full_range
        return low + max(0, min(1, (x - 70) / max(1, self.width() - 90))) * (high - low)

    def mouseMoveEvent(self, event):
        self.cursor = self.distance_at(event.pos().x())
        self.cursorChanged.emit(self.cursor)
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.drag_start = self.distance_at(event.pos().x())

    def mouseReleaseEvent(self, event):
        if self.drag_start is not None:
            end = self.distance_at(event.pos().x())
            if abs(end - self.drag_start) > 5:
                start, end = sorted((self.drag_start, end))
                self.set_range(start, end)
                self.rangeSelected.emit(start, end)
            self.drag_start = None

    def mouseDoubleClickEvent(self, event):
        self.reset_range()

    def wheelEvent(self, event):
        low, high = self.visible_range or self.full_range
        center = self.distance_at(event.position().x() if hasattr(event, "position") else event.pos().x())
        factor = .8 if event.angleDelta().y() > 0 else 1.25
        self.set_range(center - (center - low) * factor, center + (high - center) * factor)
        event.accept()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), self.palette().base())
        painter.setRenderHint(QPainter.Antialiasing)
        text_color = self.palette().text().color()
        grid_color = self.palette().mid().color()
        if not self.rows:
            painter.setPen(text_color)
            painter.drawText(self.rect(), Qt.AlignCenter, "选择驾驶记录和圈次以显示遥测")
            return
        low, high = self.visible_range or self.full_range
        height = (self.height() - 30) / len(self.rows)
        for row_index, (title, unit, series) in enumerate(self.rows):
            top = row_index * height
            rect = QRectF(70, top + 25, max(1, self.width() - 90), max(1, height - 40))
            numbers = [point[1] for _, _, _, points in series for point in points
                       if point and low <= point[0] <= high]
            minimum, maximum = (min(numbers), max(numbers)) if numbers else (0, 1)
            if unit == "%":
                minimum, maximum = 0, 100
            if maximum - minimum < 1e-6:
                minimum, maximum = minimum - .5, maximum + .5
            padding = (maximum - minimum) * .05
            minimum, maximum = minimum - padding, maximum + padding

            def point_at(x, y):
                return QPointF(rect.left() + (x - low) / (high - low) * rect.width(),
                               rect.bottom() - (y - minimum) / (maximum - minimum) * rect.height())

            painter.setPen(text_color)
            painter.drawText(QRectF(6, top + 2, self.width() - 12, 21), Qt.AlignLeft, f"{title}  ({unit})")
            legend_x = 210
            for name, color, dashed, _ in series:
                painter.setPen(QPen(QColor(color), 1.5, Qt.DashLine if dashed else Qt.SolidLine))
                painter.drawLine(QPointF(legend_x, top + 12), QPointF(legend_x + 18, top + 12))
                painter.setPen(text_color)
                painter.drawText(QPointF(legend_x + 23, top + 16), name)
                legend_x += 110
            for tick in range(5):
                y = rect.top() + rect.height() * tick / 4
                painter.setPen(grid_color)
                painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
                painter.setPen(text_color)
                value = maximum - (maximum - minimum) * tick / 4
                painter.drawText(QRectF(2, y - 8, 61, 16), Qt.AlignRight | Qt.AlignVCenter, f"{value:.1f}")
            for tick in range(6):
                x = rect.left() + rect.width() * tick / 5
                painter.setPen(grid_color)
                painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
                if row_index == len(self.rows) - 1:
                    painter.setPen(text_color)
                    painter.drawText(QRectF(x - 32, rect.bottom() + 3, 64, 18), Qt.AlignCenter,
                                     f"{low + (high - low) * tick / 5:.0f}")
            painter.save()
            painter.setClipRect(rect)
            for _, color, dashed, points in series:
                path, connected = QPainterPath(), False
                for point in points:
                    if point is None:
                        connected = False
                        continue
                    xy = point_at(*point)
                    if connected:
                        path.lineTo(xy)
                    else:
                        path.moveTo(xy)
                    connected = True
                painter.setPen(QPen(QColor(color), 1.5, Qt.DashLine if dashed else Qt.SolidLine))
                painter.drawPath(path)
            if self.cursor is not None:
                x = point_at(self.cursor, 0).x()
                painter.setPen(QPen(text_color, 1, Qt.DashLine))
                painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
            painter.restore()
            if not numbers:
                painter.setPen(text_color)
                painter.drawText(rect, Qt.AlignCenter, "该通道没有可用数据")
        painter.setPen(text_color)
        painter.drawText(QRectF(70, self.height() - 20, self.width() - 90, 20), Qt.AlignCenter,
                         f"赛道距离 (m){f'    光标 {self.cursor:.1f} m' if self.cursor is not None else ''}")
