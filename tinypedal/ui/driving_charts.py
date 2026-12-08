# SPDX-License-Identifier: GPL-3.0-or-later
"""基于 Qt 的距离图表与实跑轨迹；保留缺口，绘图不改变分析数据。"""

from __future__ import annotations

import math

from PySide2.QtCore import QPointF, QRectF, Qt, Signal
from PySide2.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide2.QtWidgets import QWidget

from ..driving_analysis import distance_channel
from ..constant import API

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


def map_lap_trace(recording, lap):
    """两圈共用地图采样：返回距离/X/Y 轨迹及边缘余量，缺口用 None 切断。"""
    points, edge_samples = [], []
    is_lfs = recording.metadata.get("game") == API.NAME_LFS
    distance = distance_channel(recording)
    stride = max(1, (lap.end - lap.start) // 3000)
    previous_segment = None
    for index in range(lap.start, lap.end, stride):
        segment = recording.value("segment_index", index)
        x, y, d = (recording.value(name, index) for name in ("map_x_m", "map_y_m", distance))
        if is_lfs:
            raw_x, raw_y = (recording.value(name, index) for name in ("raw_position_x_m", "raw_position_y_m"))
            if raw_x is not None and raw_y is not None:
                x, y = raw_x, raw_y
        if (x is None or y is None or d is None or recording.value("break_before", index) == 1
                or segment != previous_segment):
            points.append(None)
        if x is not None and y is not None and d is not None:
            points.append((d, x, y))
            edge_samples.append((d, recording.value("track_edge_clearance_m", index)))
        previous_segment = segment
    return points, edge_samples


class TrackMap(QWidget):
    cursorChanged = Signal(float)
    detailsChanged = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(340, 360)
        self.points = []
        self.reference_points = []
        self.cursor = None
        self.screen_points = []
        self.reference_screen_points = []
        self.geometry = None
        self.show_boundaries = True
        self.edge_samples = []
        self.is_lmu = False
        self.zoom = 1.0
        self.pan = QPointF()
        self.drag_position = None
        self.setToolTip("点击轨迹联动遥测光标；滚轮缩放，右键或中键拖动，双击恢复整圈。")

    def set_geometry(self, geometry):
        self.geometry = geometry
        self.reset_view()

    def reset_view(self):
        self.zoom = 1.0
        self.pan = QPointF()
        self.update()

    def clear_lap(self):
        self.points = []
        self.reference_points = []
        self.edge_samples = []
        self.screen_points = []
        self.reference_screen_points = []
        self.cursor = None
        self.is_lmu = False
        self.detailsChanged.emit("")
        self.update()

    def set_boundaries_visible(self, visible):
        self.show_boundaries = visible
        self.update()

    def set_laps(self, recording, lap, reference=None, reference_lap=None):
        self.points, self.edge_samples = map_lap_trace(recording, lap)
        self.reference_points = []
        self.screen_points = []
        self.reference_screen_points = []
        self.is_lmu = recording.metadata.get("game") == API.NAME_LMU
        if reference is not None and reference_lap is not None:
            self.reference_points, _ = map_lap_trace(reference, reference_lap)
        self.cursor = None
        self.detailsChanged.emit("LMU：移动光标查看车中心到本侧近似边缘的余量。" if self.is_lmu else "")
        self.update()

    def set_cursor(self, distance):
        self.cursor = distance
        if self.is_lmu and self.edge_samples:
            position, clearance = min(self.edge_samples, key=lambda item: abs(item[0] - distance))
            detail = (f"最近采样 {position:.1f} m · 本侧近似边缘余量 {clearance:+.2f} m（车中心）"
                      if clearance is not None else "此处没有边缘余量；旧记录未采集的通道需要重新录制。")
            self.detailsChanged.emit(detail)
        self.update()

    def mousePressEvent(self, event):
        if event.button() in (Qt.MiddleButton, Qt.RightButton):
            self.drag_position = event.pos()
        elif event.button() == Qt.LeftButton and (self.screen_points or self.reference_screen_points):
            point, distance = min(self.screen_points + self.reference_screen_points, key=lambda item:
                                  (item[0].x() - event.pos().x()) ** 2 + (item[0].y() - event.pos().y()) ** 2)
            self.set_cursor(distance)
            self.cursorChanged.emit(distance)

    def mouseMoveEvent(self, event):
        if self.drag_position is not None:
            self.pan += QPointF(event.pos() - self.drag_position)
            self.drag_position = event.pos()
            self.update()

    def mouseReleaseEvent(self, event):
        self.drag_position = None

    def mouseDoubleClickEvent(self, event):
        self.reset_view()

    def wheelEvent(self, event):
        if event.angleDelta().y() == 0:
            return
        zoom = max(1.0, min(40.0, self.zoom * (1.25 if event.angleDelta().y() > 0 else .8)))
        ratio = zoom / self.zoom
        anchor = event.posF() - QPointF(self.width() / 2, self.height() / 2)
        self.pan = self.pan * ratio + anchor * (1 - ratio)
        self.zoom = zoom
        if zoom == 1:
            self.pan = QPointF()
        self.update()
        event.accept()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.fillRect(self.rect(), QColor("#181B20"))
        painter.setPen(QColor("#EEEEEE"))
        has_boundaries = self.geometry is not None and self.show_boundaries
        painter.drawText(10, 20, "白：赛道边界 · 青：当前圈 · 橙虚线：参考圈" if has_boundaries
                         else "青：当前圈 · 橙虚线：参考圈")
        points = [point for trace in (self.points, self.reference_points) for point in trace if point]
        self.screen_points = []
        self.reference_screen_points = []
        geometry_points = [point for section in self.geometry.sections
                           for line in (section.left, section.right)
                           for point in line] if has_boundaries else []
        if not points and not geometry_points:
            painter.drawText(self.rect(), Qt.AlignCenter, "无位置数据")
            return
        bounds = [(point[1], point[2]) for point in points] + geometry_points
        xs, ys = [point[0] for point in bounds], [point[1] for point in bounds]
        low_x, low_y, high_y = min(xs), min(ys), max(ys)
        width, height = max(1, max(xs) - low_x), max(1, max(ys) - low_y)
        scale = min((self.width() - 30) / width, (self.height() - 55) / height)
        offset_x = (self.width() - width * scale) / 2
        offset_y = 35 + (self.height() - 55 - height * scale) / 2

        def screen_point(x, y):
            center = QPointF(self.width() / 2, self.height() / 2)
            # 世界 Y 向上，屏幕 Y 向下；边界和两圈轨迹统一在这里转换。
            base = QPointF(offset_x + (x - low_x) * scale, offset_y + (high_y - y) * scale)
            return center + (base - center) * self.zoom + self.pan

        painter.save()
        painter.setClipRect(QRectF(0, 30, self.width(), self.height() - 30))
        if has_boundaries:
            for section in self.geometry.sections:
                area = QPainterPath()
                # 环形道路用两个闭环挖出中间区域，避免把整个赛道内部涂满。
                if section.closed:
                    area.setFillRule(Qt.OddEvenFill)
                    for line in (section.left, section.right):
                        area.moveTo(screen_point(*line[0]))
                        for point in line[1:]:
                            area.lineTo(screen_point(*point))
                        area.closeSubpath()
                else:
                    outline = section.left + list(reversed(section.right))
                    area.moveTo(screen_point(*outline[0]))
                    for point in outline[1:]:
                        area.lineTo(screen_point(*point))
                    area.closeSubpath()
                painter.fillPath(area, QColor(128, 128, 128, 50))
                for line in (section.left, section.right):
                    boundary = QPainterPath()
                    boundary.moveTo(screen_point(*line[0]))
                    for point in line[1:]:
                        boundary.lineTo(screen_point(*point))
                    if section.closed:
                        boundary.closeSubpath()
                    painter.setPen(QPen(QColor("#FFFFFF"), 1.5))
                    painter.drawPath(boundary)
        for trace, screen_points, color, dashed in (
                (self.reference_points, self.reference_screen_points, REFERENCE_COLOR, True),
                (self.points, self.screen_points, CURRENT_COLOR, False)):
            path, connected = QPainterPath(), False
            for point in trace:
                if point is None:
                    connected = False
                    continue
                distance, x, y = point
                xy = screen_point(x, y)
                screen_points.append((xy, distance))
                if connected:
                    path.lineTo(xy)
                else:
                    path.moveTo(xy)
                connected = True
            painter.setPen(QPen(QColor(color), 2.5 if dashed else 2,
                                Qt.DashLine if dashed else Qt.SolidLine))
            painter.drawPath(path)
            if self.cursor is not None and screen_points:
                distances = [point[1] for point in screen_points]
                if min(distances) <= self.cursor <= max(distances):
                    xy, _ = min(screen_points, key=lambda item: abs(item[1] - self.cursor))
                    painter.setBrush(Qt.NoBrush if dashed else QColor(color))
                    painter.setPen(QPen(QColor(color), 2))
                    radius = 7 if dashed else 4
                    painter.drawEllipse(xy, radius, radius)
        painter.restore()
