# SPDX-License-Identifier: GPL-3.0-or-later
"""驾驶分析工作区；后台读取记录，独立窗口复用同一视图。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from PySide2.QtCore import Qt, QThread, QTimer, Signal
from PySide2.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog, QFormLayout, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit,
    QMenu, QMessageBox, QPlainTextEdit, QPushButton, QSizePolicy, QSplitter, QTableWidget,
    QTableWidgetItem, QTabWidget, QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .. import cfg, recorder
from ..constant import API, CONFIG
from ..driving_analysis import (
    analyse_comparison, best_lap, channel_stats, export_lap,
    lap_trace, setup_for_lap, split_laps,
)
from ..driving_data import export_recording, import_recording, list_recordings, load_recording
from ..driving_data import LAP_INFO_LIMITS, load_lap_info, save_lap_info
from ..driving_data import load_recording_info, save_recording_info
from ..driving_data import load_session_name, save_session_name
from ..driving_recording import save_json, utc_now
from ..telemetry_sample import CHANNELS
from ..track_geometry import load_lfs_geometry
from .driving_charts import CURRENT_COLOR, REFERENCE_COLOR, TelemetryChart, TrackMap
from .driving_recording import DrivingRecording
from ._style import UIScaler


def table(headers):
    widget = QTableWidget(0, len(headers))
    widget.setHorizontalHeaderLabels(headers)
    widget.setEditTriggers(QAbstractItemView.NoEditTriggers)
    widget.setSelectionBehavior(QAbstractItemView.SelectRows)
    widget.setSelectionMode(QAbstractItemView.SingleSelection)
    widget.setAlternatingRowColors(True)
    widget.verticalHeader().hide()
    widget.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
    widget.horizontalHeader().setStretchLastSection(True)
    return widget


def fill_table(widget, rows):
    widget.blockSignals(True)
    widget.setRowCount(len(rows))
    for row_index, row in enumerate(rows):
        for column_index, value in enumerate(row):
            widget.setItem(row_index, column_index, QTableWidgetItem(str(value)))
    widget.blockSignals(False)


def lap_time(value):
    return f"{int(value // 60)}:{value % 60:06.3f}" if value is not None else "—"


def plain_label(text=""):
    label = QLabel(text)
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(True)
    return label


def disclosure(text, content):
    button = QToolButton()
    button.setText(text)
    button.setCheckable(True)
    button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
    button.setArrowType(Qt.RightArrow)
    content.hide()

    def toggle(checked):
        content.setVisible(checked)
        button.setArrowType(Qt.DownArrow if checked else Qt.RightArrow)

    button.toggled.connect(toggle)
    return button


def section_label(text):
    label = plain_label(text)
    font = label.font()
    font.setBold(True)
    label.setFont(font)
    return label


def compact_label(text=""):
    label = plain_label(text)
    label.setWordWrap(False)
    label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
    return label


def recording_values(entry, info):
    path, metadata, error = entry
    status = {"completed": "已完成", "recording": "记录中", "failed": "采集失败"}
    vehicle = info.get("vehicle") or metadata.get("vehicle") or "未填写"
    raw_vehicle = metadata.get("vehicle", "")
    if raw_vehicle and raw_vehicle != vehicle:
        vehicle += f" ({raw_vehicle})"
    stint = f"Stint {metadata['stint_number']}" if metadata.get("stint_number") else "未命名 stint"
    if metadata.get("stint_part", 1) > 1:
        stint += f" / 分包 {metadata['stint_part']}"
    if metadata.get("stint_start") == "mid_session":
        stint += " · 中途开始"
    name = info.get("name") or stint
    if info.get("name") and metadata.get("stint_number"):
        name = f"{info['name']} · {stint}"
    end_status = {"pit_entry": "已进站", "user_stopped": "手动结束", "telemetry_timeout": "遥测中断",
                  "session_changed": "场次切换", "session_ended": "场次已结束",
                  "recording_limit": "继续分包", "application_closed": "应用关闭"}.get(metadata.get("stint_end"), "")
    state = "读取失败" if error else status.get(metadata.get("status"), "未知")
    if end_status:
        state += " · " + end_status
    return (metadata.get("_session_name") or metadata.get("session_name") or "旧记录（未分组）",
            name, info.get("driver") or "未填写", vehicle,
            metadata.get("track") or "未知赛道",
            str(metadata.get("started_utc", "未知时间")).replace("T", " ").split(".")[0].replace("+00:00", "") + " UTC",
            info.get("notes") or "", state,
            Path(path).name)


def recording_session_key(entry):
    path, metadata, _ = entry
    identity = metadata.get("driving_session_id") or metadata.get("session_id")
    return f"session:{identity}" if identity else f"recording:{path}"


class RecordingFilters(QWidget):
    """记录库与参考选择共用筛选口径，车辆按原始车型而非备注匹配。"""
    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QFormLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.combos = []
        for label in ("车手", "车辆", "赛道"):
            combo = QComboBox()
            combo.setMinimumContentsLength(8)
            combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            combo.setAccessibleName(label + "筛选")
            combo.addItem("全部", None)
            combo.currentIndexChanged.connect(lambda *_: self.changed.emit())
            layout.addRow(label, combo)
            self.combos.append(combo)

    @staticmethod
    def values(entry, info):
        metadata = entry[1]
        return (info.get("driver", ""), str(metadata.get("vehicle") or ""), str(metadata.get("track") or ""))

    def populate(self, entries, info):
        rows = [self.values(entry, info[entry[0]]) for entry in entries]
        for index, combo in enumerate(self.combos):
            selected = combo.currentData()
            combo.blockSignals(True)
            combo.clear()
            combo.addItem("全部", None)
            for value in sorted({row[index] for row in rows}, key=str.casefold):
                combo.addItem(value or "未填写", value)
            match = combo.findData(selected)
            combo.setCurrentIndex(match if match >= 0 else 0)
            combo.blockSignals(False)

    def matches(self, entry, info):
        return all(combo.currentData() is None or combo.currentData() == value
                   for combo, value in zip(self.combos, self.values(entry, info)))


def edit_info_dialog(parent, info, title, hint, save):
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    dialog.resize(520, 350)
    layout = QVBoxLayout(dialog)
    form = QFormLayout()
    fields = {}
    for key, label in (("name", "自定义名称"), ("driver", "车手"), ("vehicle", "车辆说明"), ("notes", "备注")):
        field = QPlainTextEdit(info[key]) if key == "notes" else QLineEdit(info[key])
        if key != "notes":
            field.setMaxLength(LAP_INFO_LIMITS[key])
        fields[key] = field
        form.addRow(label, field)
    layout.addLayout(form)
    layout.addWidget(plain_label(hint + " 备注最多 4000 字符。"))
    buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
    layout.addWidget(buttons)
    buttons.rejected.connect(dialog.reject)

    def accept():
        values = {key: field.toPlainText() if key == "notes" else field.text()
                  for key, field in fields.items()}
        try:
            save(values)
        except (OSError, ValueError) as error:
            QMessageBox.warning(dialog, "信息未保存", str(error))
            return
        dialog.accept()

    buttons.accepted.connect(accept)
    return dialog.exec_() == QDialog.Accepted


class AnalysisJob(QThread):
    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self, function, parent):
        super().__init__(parent)
        self.function = function

    def run(self):
        try:
            result = self.function()
            if not self.isInterruptionRequested():
                self.succeeded.emit(result)
        except Exception as error:
            if not self.isInterruptionRequested():
                self.failed.emit(str(error))


class AnalysisSettings(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("驾驶分析设置")
        self.resize(650, 450)
        options = cfg.user.config["driving_recording"]
        self.folder = QLineEdit(options["last_output_path"])
        browse = QPushButton("浏览")
        browse.clicked.connect(self.choose_folder)
        folder_row = QHBoxLayout()
        folder_row.addWidget(self.folder)
        folder_row.addWidget(browse)
        self.lfs_folder = QLineEdit(options["lfs_install_path"])
        self.lfs_folder.setPlaceholderText("LFS 安装目录，或包含 PTH 的 data/smx 目录")
        lfs_browse = QPushButton("浏览")
        lfs_browse.clicked.connect(self.choose_lfs_folder)
        lfs_row = QHBoxLayout()
        lfs_row.addWidget(self.lfs_folder)
        lfs_row.addWidget(lfs_browse)
        self.profile = QPlainTextEdit(options["driver_profile_json"])
        self.profile.setPlaceholderText('{"goal":"提高稳定性","device":"方向盘","notes":""}')
        form = QFormLayout()
        form.addRow("记录库", folder_row)
        form.addRow("LFS 赛道边界目录", lfs_row)
        form.addRow("驾驶档案 JSON", self.profile)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(plain_label("自动记录仅写入本地，驾驶档案在新记录开始时保存快照。"))
        layout.addWidget(buttons)

    def choose_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "选择记录库", self.folder.text())
        if folder:
            self.folder.setText(folder)

    def choose_lfs_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "选择 LFS 安装目录或 data/smx 目录", self.lfs_folder.text())
        if folder:
            self.lfs_folder.setText(folder)

    def save(self):
        try:
            if not self.folder.text().strip():
                raise ValueError("请选择记录库目录。")
            raw = self.profile.toPlainText()
            if len(raw) > 16000:
                raise ValueError("驾驶档案不能超过 16000 字符。")
            profile = json.loads(raw)
            if not isinstance(profile, dict):
                raise ValueError("驾驶档案必须是 JSON 对象。")
            if "goal" in profile and not isinstance(profile["goal"], str):
                raise ValueError("goal 必须是文字。")
            raw = json.dumps(profile, ensure_ascii=False, allow_nan=False)
            options = cfg.user.config["driving_recording"]
            if recorder.status.active and self.folder.text().strip() != options["last_output_path"]:
                raise ValueError("请先停止记录，再改变记录库位置。")
            options.update(last_output_path=self.folder.text().strip(),
                           driver_profile_json=raw, lfs_install_path=self.lfs_folder.text().strip())
            cfg.save(config_type=CONFIG.TYPE_CONFIG)
            self.accept()
        except (ValueError, OSError) as error:
            QMessageBox.warning(self, "设置未保存", str(error))


class DrivingAnalysis(QWidget):
    detachRequested = Signal()

    def __init__(self, automatic, parent=None):
        super().__init__(parent)
        self.automatic = automatic
        self.recording = self.reference = None
        self.laps = self.reference_laps = []
        self.lap = self.reference_lap = None
        self.analysis = {}
        # 历史建议仅用于保留原报告字段，当前界面不显示或生成 AI 建议。
        self.ai_result = ""
        self.ai_model_used = ""
        self._job = None
        self._entries = []
        self._record_info = {}
        self._session_expanded = {}
        self._last_status = None
        self._build_ui()
        automatic.changed.connect(self.refresh_recording_status)
        self.refresh_library()
        self.refresh_recording_status()
        QTimer.singleShot(0, self.prompt_driver_name)

    @property
    def options(self):
        return cfg.user.config["driving_recording"]

    def _build_ui(self):
        self.setObjectName("drivingAnalysis")
        self.setStyleSheet("""
            #drivingAnalysis QPushButton, #drivingAnalysis QToolButton {
                padding: 0.35em 0.65em; border-radius: 0.3em;
                border: 1px solid palette(mid); background: palette(button);
                color: palette(button-text);
            }
            #drivingAnalysis QPushButton:hover:enabled, #drivingAnalysis QToolButton:hover:enabled {
                background: palette(alternate-base);
            }
            #drivingAnalysis QPushButton:pressed, #drivingAnalysis QToolButton:checked {
                background: palette(mid);
            }
            #drivingAnalysis QPushButton:focus, #drivingAnalysis QToolButton:focus {
                border: 1px solid palette(highlight);
            }
            #drivingAnalysis QPushButton:disabled, #drivingAnalysis QToolButton:disabled {
                color: palette(mid);
            }
            #drivingAnalysis QLineEdit, #drivingAnalysis QComboBox {
                padding: 0.3em; min-height: 1.5em;
            }
            #drivingAnalysis QTableWidget { gridline-color: transparent; }
            #drivingAnalysis QTableWidget::item { padding: 0.4em; }
            #drivingAnalysis QTreeWidget::item { padding: 0.4em; }
            #drivingAnalysis QTabBar::tab { padding: 0.5em 0.65em; }
            #drivingAnalysis QPushButton#exportLap:enabled {
                font-weight: bold; border: 1px solid palette(highlight);
            }
            #drivingAnalysis QSplitter::handle { background: palette(mid); }
        """)
        gap = UIScaler.pixel(8)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(gap, gap, gap, gap)
        layout.setSpacing(gap)
        toolbar = QHBoxLayout()
        toolbar.setSpacing(gap)
        toolbar.addWidget(section_label("驾驶分析"))
        toolbar.addStretch()
        import_button = QPushButton("导入记录")
        menu = QMenu(import_button)
        menu.addAction("ZIP 分析包…", self.import_zip)
        menu.addAction("记录目录…", self.import_folder)
        import_button.setMenu(menu)
        toolbar.addWidget(import_button)
        self.export_lap_button = QPushButton("导出本圈…")
        self.export_lap_button.setObjectName("exportLap")
        self.export_lap_button.setToolTip("导出当前圈的原始 CSV 与圈次说明，用于外部分析。")
        self.export_lap_button.setEnabled(False)
        self.export_lap_button.clicked.connect(self.export_selected_lap)
        toolbar.addWidget(self.export_lap_button)
        self.auto_check = QCheckBox("自动记录")
        self.auto_check.toggled.connect(self.automatic.set_enabled)
        self.stop_button = QPushButton("停止记录")
        self.stop_button.clicked.connect(self.stop_recording)
        toolbar.addWidget(self.auto_check)
        toolbar.addWidget(self.stop_button)
        more_button = QPushButton("更多")
        more_menu = QMenu(more_button)
        self.driver_action = more_menu.addAction("车手", self.configure_driver)
        more_menu.addAction("手动记录 / 附带调教…", lambda: DrivingRecording(self).show())
        more_menu.addAction("结束当前采集场次", self.end_session)
        more_menu.addSeparator()
        more_menu.addAction("分享完整记录 ZIP…", self.export_bundle)
        more_menu.addAction("设置…", self.show_settings)
        more_menu.addAction("独立窗口 / 返回主窗口", lambda: self.detachRequested.emit())
        more_button.setMenu(more_menu)
        toolbar.addWidget(more_button)
        layout.addLayout(toolbar)
        self.status = plain_label()
        layout.addWidget(self.status)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setHandleWidth(UIScaler.pixel(4))
        splitter.setChildrenCollapsible(False)
        self.splitter = splitter
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(gap)
        library_header = QHBoxLayout()
        self.library_title = section_label("记录库")
        library_header.addWidget(self.library_title)
        library_header.addStretch()
        self.filters = RecordingFilters()
        self.filters.changed.connect(self.filter_library)
        self.filters_toggle = disclosure("筛选", self.filters)
        library_header.addWidget(self.filters_toggle)
        record_actions = QPushButton("操作")
        record_menu = QMenu(record_actions)
        record_menu.addAction("查看记录详情…", self.show_recording_details)
        record_menu.addAction("编辑记录 / stint 命名…", self.edit_recording_info)
        record_menu.addAction("场次命名…", self.rename_session)
        record_menu.addSeparator()
        record_menu.addAction("刷新记录库", self.refresh_library)
        record_actions.setMenu(record_menu)
        library_header.addWidget(record_actions)
        left_layout.addLayout(library_header)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索记录、车辆或赛道")
        self.search.setAccessibleName("搜索驾驶记录")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.filter_library)
        left_layout.addWidget(self.search)
        left_layout.addWidget(self.filters)
        self.sessions = QTreeWidget()
        self.sessions.setHeaderHidden(True)
        self.sessions.setColumnCount(1)
        self.sessions.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.sessions.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.sessions.setSelectionMode(QAbstractItemView.SingleSelection)
        self.sessions.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.sessions.setAccessibleName("驾驶记录：场次与 stint")
        self.sessions.setWordWrap(False)
        self.sessions.setTextElideMode(Qt.ElideRight)
        self.sessions.itemExpanded.connect(lambda item: self._session_expanded.update(
            {item.data(0, Qt.UserRole + 1): True}))
        self.sessions.itemCollapsed.connect(lambda item: self._session_expanded.update(
            {item.data(0, Qt.UserRole + 1): False}))
        self.sessions.itemSelectionChanged.connect(self.load_selected)
        left_layout.addWidget(self.sessions, 3)
        left_layout.addWidget(section_label("圈次"))
        self.lap_table = table(("圈", "圈时", "状态"))
        self.lap_table.itemSelectionChanged.connect(self.select_lap)
        left_layout.addWidget(self.lap_table, 2)
        splitter.addWidget(left)

        middle = QWidget()
        middle_layout = QVBoxLayout(middle)
        middle_layout.setContentsMargins(0, 0, 0, 0)
        middle_layout.setSpacing(gap)
        self.title = plain_label("选择一份本地驾驶记录")
        font = self.title.font()
        font.setPointSizeF(font.pointSizeF() * 1.25)
        font.setBold(True)
        self.title.setFont(font)
        middle_layout.addWidget(self.title)
        self.recording_context = compact_label("从左侧选择记录，再选择要分析的圈次。")
        middle_layout.addWidget(self.recording_context)
        reference_row = QHBoxLayout()
        self.reference_name = compact_label("参考：未选择")
        self.reference_combo = QComboBox()
        self.reference_combo.setAccessibleName("参考圈")
        self.reference_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.reference_combo.setMinimumContentsLength(10)
        self.reference_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.reference_combo.view().setMinimumWidth(UIScaler.pixel(480))
        self.reference_combo.currentIndexChanged.connect(self.select_reference_lap)
        reference_button = QPushButton("更换参考")
        reference_menu = QMenu(reference_button)
        reference_menu.addAction("选择其他记录…", self.load_reference)
        reference_menu.addAction("本次最佳圈", self.use_personal_best)
        self.edit_reference_action = reference_menu.addAction("编辑参考圈信息…", self.edit_reference_info)
        self.edit_reference_action.setEnabled(False)
        self.export_reference_action = reference_menu.addAction(
            "导出参考圈…", lambda: self.export_selected_lap(reference=True))
        self.export_reference_action.setEnabled(False)
        reference_button.setMenu(reference_menu)
        middle_layout.addWidget(self.reference_name)
        reference_row.addWidget(self.reference_combo, 1)
        reference_row.addWidget(reference_button)
        middle_layout.addLayout(reference_row)
        self.reference_details = QPlainTextEdit()
        self.reference_details.setReadOnly(True)
        self.reference_details.setMaximumHeight(UIScaler.size(7))
        middle_layout.addWidget(disclosure("参考圈详情", self.reference_details))
        middle_layout.addWidget(self.reference_details)
        self.tabs = QTabWidget()

        comparison = QWidget()
        comparison_layout = QVBoxLayout(comparison)
        self.chart = TelemetryChart()
        comparison_layout.addWidget(self.chart, 4)
        self.segments = table(("距离区间 (m)", "区间时间差 (s)", "当前末速", "参考末速"))
        self.segments.setMaximumHeight(180)
        self.segments.itemSelectionChanged.connect(self.select_segment)
        comparison_layout.addWidget(self.segments, 1)
        self.tabs.addTab(comparison, "圈速对比")

        vehicle = QWidget()
        vehicle_layout = QVBoxLayout(vehicle)
        self.channel_combo = QComboBox()
        for key, (unit, description) in CHANNELS.items():
            self.channel_combo.addItem(f"{key} [{unit}] · {description}", key)
        self.channel_combo.currentIndexChanged.connect(self.refresh_vehicle_chart)
        vehicle_layout.addWidget(self.channel_combo)
        self.vehicle_chart = TelemetryChart()
        self.vehicle_chart.setMinimumHeight(180)
        vehicle_layout.addWidget(self.vehicle_chart, 2)
        self.vehicle_table = table(("通道", "最小", "平均", "最大", "单位"))
        vehicle_layout.addWidget(self.vehicle_table, 2)
        self.tabs.addTab(vehicle, "车辆与轮胎")

        setup = QWidget()
        setup_layout = QVBoxLayout(setup)
        setup_layout.addWidget(plain_label("显示原生参数，不把设置档位换算成物理值。文件是否实际加载仍需确认；二进制 .set 保留原件，不猜测参数。"))
        self.setup_table = table(("参数路径", "当前记录", "参考记录", "差异"))
        setup_layout.addWidget(self.setup_table)
        self.context_text = QPlainTextEdit()
        self.context_text.setReadOnly(True)
        setup_layout.addWidget(self.context_text)
        self.tabs.addTab(setup, "调教对照")

        quality = QWidget()
        quality_layout = QVBoxLayout(quality)
        self.quality_text = QPlainTextEdit()
        self.quality_text.setReadOnly(True)
        self.quality_text.setMaximumHeight(170)
        quality_layout.addWidget(self.quality_text)
        self.quality_table = table(("通道", "本圈可用率", "单位", "含义"))
        quality_layout.addWidget(self.quality_table)
        self.tabs.addTab(quality, "数据质量")

        local_analysis = QWidget()
        local_layout = QVBoxLayout(local_analysis)
        self.insights = QPlainTextEdit()
        self.insights.setReadOnly(True)
        self.insights.setPlaceholderText("本地分析依据将在这里显示。")
        local_layout.addWidget(self.insights, 1)
        self.feedback = QPlainTextEdit()
        self.feedback.setPlaceholderText("练习反馈：尝试了什么，车辆感觉如何，下一次验证什么？")
        self.feedback.setMaximumHeight(100)
        local_layout.addWidget(self.feedback)
        local_actions = QHBoxLayout()
        feedback_button = QPushButton("保存本圈反馈与分析")
        feedback_button.clicked.connect(self.save_feedback)
        export_button = QPushButton("导出分析 JSON")
        export_button.clicked.connect(self.export_report)
        local_actions.addWidget(feedback_button)
        local_actions.addWidget(export_button)
        local_layout.addLayout(local_actions)
        self.tabs.addTab(local_analysis, "本地分析与反馈")
        middle_layout.addWidget(self.tabs, 1)
        splitter.addWidget(middle)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(gap)
        self.map = TrackMap()
        map_actions = QHBoxLayout()
        map_actions.addWidget(section_label("走线对比"))
        map_actions.addStretch()
        self.boundary_check = QCheckBox("显示边界")
        self.boundary_check.setChecked(True)
        self.boundary_check.toggled.connect(self.map.set_boundaries_visible)
        map_options = QPushButton("地图")
        map_menu = QMenu(map_options)
        map_menu.addAction("恢复整圈视图", self.map.reset_view)
        map_menu.addAction("重新读取边界", self.reload_track_geometry)
        map_options.setMenu(map_menu)
        map_actions.addWidget(self.boundary_check)
        map_actions.addWidget(map_options)
        right_layout.addLayout(map_actions)
        self.map_comparison = plain_label("选择当前圈和参考圈以比较走线。")
        right_layout.addWidget(self.map_comparison)
        right_layout.addWidget(self.map, 1)
        self.map_status = plain_label("选择驾驶记录后显示边界数据来源。")
        self.map_details = plain_label()
        self.map.detailsChanged.connect(self.map_details.setText)
        right_layout.addWidget(disclosure("边界数据来源", self.map_status))
        right_layout.addWidget(self.map_status)
        right_layout.addWidget(self.map_details)
        splitter.addWidget(right)
        splitter.setSizes([240, 560, 620])
        splitter.setStretchFactor(1, 3)
        splitter.setStretchFactor(2, 3)
        layout.addWidget(splitter, 1)
        self.message = plain_label("选择记录与圈次，开始对比；数据保存在本地。")
        layout.addWidget(self.message)
        self.chart.cursorChanged.connect(self.map.set_cursor)
        self.chart.cursorChanged.connect(self.vehicle_chart.set_cursor)
        self.vehicle_chart.cursorChanged.connect(self.map.set_cursor)
        self.map.cursorChanged.connect(self.chart.set_cursor)
        self.map.cursorChanged.connect(self.vehicle_chart.set_cursor)

    def run_job(self, function, callback, message):
        if self._job is not None:
            self.message.setText("正在处理上一项任务，请稍候。")
            return False
        self.message.setText(message)
        job = AnalysisJob(function, self)
        self._job = job
        self.refresh_export_actions()
        self.sessions.setEnabled(False)
        job.succeeded.connect(callback, Qt.QueuedConnection)
        job.failed.connect(self.show_error)
        job.finished.connect(self.job_finished)
        job.start()
        return True

    def job_finished(self):
        job, self._job = self._job, None
        self.sessions.setEnabled(True)
        self.refresh_export_actions()
        if job:
            job.deleteLater()

    def show_error(self, message):
        self.message.setText("操作失败：" + message)
        QMessageBox.warning(self, "驾驶分析", message)

    def refresh_recording_status(self):
        status = recorder.status
        self.driver_action.setText("车手：" + (self.options["driver_name"] or "点击配置"))
        self.auto_check.blockSignals(True)
        self.auto_check.setChecked(self.options["auto_record"])
        self.auto_check.blockSignals(False)
        self.stop_button.setEnabled(status.active)
        self.stop_button.setVisible(status.active)
        self.refresh_export_actions()
        if self.automatic.error:
            text = "自动记录已暂停：" + self.automatic.error + "；修正后重新勾选自动记录。"
        elif status.active:
            text = f"● 正在本地记录 · {status.samples} 帧 · 请求间隔 {self.options['sampling_interval']} ms"
        elif self.options["auto_record"] and not self.options["driver_name"].strip():
            text = "请先配置车手名，自动记录正在等待。"
        elif self.options["auto_record"]:
            text = "自动记录已启用 · 等待出站及有效维修区状态；进站自动结束 stint"
        else:
            text = "自动记录关闭 · 可手动开始记录或导入数据"
        self.status.setText(text)
        signature = (status.folder, status.active)
        if signature != self._last_status:
            self._last_status = signature
            if not status.active:
                self.refresh_library()

    def prompt_driver_name(self):
        if not self.options["driver_name"].strip():
            self.configure_driver()

    def configure_driver(self):
        name, accepted = QInputDialog.getText(self, "配置车手名", "用于之后的新记录；不会修改历史记录。", QLineEdit.Normal,
                                              self.options["driver_name"])
        if not accepted:
            return
        name = name.strip()
        if not name or len(name) > 120:
            QMessageBox.warning(self, "车手名未保存", "请填写 1 至 120 个字符的车手名。")
            return
        previous = self.options["driver_name"]
        self.options["driver_name"] = name
        try:
            cfg.save(config_type=CONFIG.TYPE_CONFIG)
        except (OSError, ValueError) as error:
            self.options["driver_name"] = previous
            self.show_error(str(error))
            return
        self.refresh_recording_status()

    def end_session(self):
        recorder.end_session()
        self.refresh_recording_status()
        self.message.setText("当前场次已结束；下一次记录将建立新场次。")

    def rename_session(self):
        path = self.selected_path(session_member=True)
        if not path:
            self.message.setText("请先选择场次或其中一段记录。")
            return
        metadata = next(entry[1] for entry in self._entries if entry[0] == path)
        try:
            current = load_session_name(self.options["last_output_path"], metadata)
            name, accepted = QInputDialog.getText(self, "场次命名", "同一 session 的所有 stint 共用此名称。", QLineEdit.Normal, current)
            if accepted:
                save_session_name(self.options["last_output_path"], metadata, name)
                self.refresh_library()
        except (OSError, ValueError) as error:
            self.show_error(str(error))

    def stop_recording(self):
        self.automatic.set_enabled(False)
        recorder.stop("user_stopped")
        self.refresh_recording_status()

    def show_settings(self):
        dialog = AnalysisSettings(self)
        if dialog.exec_() == QDialog.Accepted:
            self.refresh_library()
            self.refresh_reference_info()
            self.reload_track_geometry()

    @staticmethod
    def read_track_geometry(recording, lfs_install_path):
        game = recording.metadata.get("game")
        if game == API.NAME_LFS:
            try:
                geometry = load_lfs_geometry(lfs_install_path, recording.metadata.get("track", ""))
                return geometry, f"{geometry.track} · LFS PTH 道路界线；不代表越界处罚判定。来源：{geometry.source}"
            except (OSError, ValueError) as error:
                return None, "LFS 边界未加载：" + str(error)
        if game in (API.NAME_LMU, API.NAME_LMULEGACY):
            return None, "当前 LMU 接口没有完整左右边界。原生接口新记录可查看本侧近似边缘余量；REST 地图的 AI 路径不是边界。"
        return None, "该游戏尚未接入赛道边界数据。"

    def set_track_geometry(self, geometry, message):
        self.map.set_geometry(geometry)
        self.boundary_check.setEnabled(geometry is not None)
        self.map_status.setText(message)
        self.map_status.setToolTip(message)

    def reload_track_geometry(self):
        if self.recording is None:
            return
        recording = self.recording
        installation = self.options["lfs_install_path"]

        def loaded(result):
            if self.recording is recording:
                self.set_track_geometry(*result)

        self.run_job(lambda: self.read_track_geometry(recording, installation), loaded, "正在读取赛道边界…")

    def refresh_library(self):
        try:
            self._entries = list_recordings(self.options["last_output_path"])
            self._entries.sort(key=lambda entry: (
                str(entry[1].get("session_started_utc") or entry[1].get("started_utc", "")),
                str(entry[1].get("driving_session_id") or entry[0]),
                str(entry[1].get("started_utc", ""))), reverse=True)
            self._record_info = {}
            for path, metadata, error in self._entries:
                try:
                    metadata["_session_name"] = load_session_name(self.options["last_output_path"], metadata)
                except (OSError, ValueError) as name_error:
                    metadata["_session_name"] = "场次名称读取失败：" + str(name_error)
                try:
                    self._record_info[path] = load_recording_info(self.options["last_output_path"], path, metadata)
                except (OSError, ValueError) as info_error:
                    self._record_info[path] = {"name": "标注读取失败", "notes": str(info_error)}
            self.filters.populate(self._entries, self._record_info)
            self.filter_library()
        except (OSError, ValueError) as error:
            self.message.setText("无法读取记录库：" + str(error))

    def filter_library(self):
        search = self.search.text().strip().casefold()
        current = self.sessions.currentItem()
        selected = current.data(0, Qt.UserRole) if current else None
        selected_session = current.data(0, Qt.UserRole + 1) if current else None
        groups = {}
        for entry in self._entries:
            info = self._record_info[entry[0]]
            if (self.filters.matches(entry, info)
                    and search in " ".join(recording_values(entry, info)).casefold()):
                groups.setdefault(recording_session_key(entry), []).append(entry)
        self.library_title.setText(f"记录库 · {len(groups)} 场")
        active_filters = sum(combo.currentData() is not None for combo in self.filters.combos)
        self.filters_toggle.setText(f"筛选 ({active_filters})" if active_filters else "筛选")
        self.sessions.blockSignals(True)
        try:
            self.sessions.clear()
            selected_item = None
            for key, entries in groups.items():
                session = recording_values(entries[0], self._record_info[entries[0][0]])[0]
                parent = QTreeWidgetItem(self.sessions, [f"{session} · {len(entries)} 段"])
                parent.setData(0, Qt.UserRole + 1, key)
                parent.setToolTip(0, session + "\n展开后选择 stint；可在“操作”菜单中修改场次名。")
                font = parent.font(0)
                font.setBold(True)
                parent.setFont(0, font)
                if key == selected_session:
                    selected_item = parent
                entries.sort(key=lambda entry: (entry[1].get("stint_number", 0),
                                                entry[1].get("stint_part", 1),
                                                str(entry[1].get("started_utc", "")), entry[0]))
                for entry in entries:
                    values = recording_values(entry, self._record_info[entry[0]])
                    _, name, _, _, _, started, _, status, _ = values
                    state = " · " + status if entry[2] or entry[1].get("status") != "completed" else ""
                    item = QTreeWidgetItem(parent, [f"{name}{state}\n{started}"])
                    item.setData(0, Qt.UserRole, entry[0])
                    item.setData(0, Qt.UserRole + 2, entry[2])
                    item.setToolTip(0, "\n".join(values) + "\n" + entry[0] + "\n" + entry[2])
                    if entry[0] == selected:
                        selected_item = item
                parent.setExpanded(bool(search or active_filters) or self._session_expanded.get(key, True))
            if selected_item is not None:
                self.sessions.setCurrentItem(selected_item)
        finally:
            self.sessions.blockSignals(False)

    def selected_path(self, *, session_member=False):
        item = self.sessions.currentItem()
        if item is not None and session_member and item.childCount():
            item = item.child(0)
        if item is None:
            return None
        path = item.data(0, Qt.UserRole)
        error = item.data(0, Qt.UserRole + 2)
        if error:
            self.message.setText(error)
            return None
        return path

    def load_selected(self):
        path = self.selected_path()
        if path:
            self.load_path(path, False)

    def show_recording_details(self):
        path = self.selected_path()
        if not path:
            self.message.setText("请先选择一份记录。")
            return
        entry = next(entry for entry in self._entries if entry[0] == path)
        values = recording_values(entry, self._record_info[path])
        dialog = QDialog(self)
        dialog.setWindowTitle("记录详情")
        dialog.resize(UIScaler.pixel(640), UIScaler.pixel(420))
        layout = QVBoxLayout(dialog)
        details = QPlainTextEdit()
        details.setReadOnly(True)
        labels = ("场次", "名称", "车手", "车辆", "赛道", "开始时间", "备注", "状态", "文件")
        details.setPlainText("\n".join(f"{label}：{value}" for label, value in zip(labels, values))
                             + "\n路径：" + path)
        layout.addWidget(details)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec_()

    def load_reference(self):
        entries = [entry for entry in self._entries if not entry[2]]
        record_info = dict(self._record_info)
        if not entries:
            self.message.setText("记录库中没有可选记录，请先导入或完成一次记录。")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("选择参考记录 / stint")
        dialog.resize(1100, 600)
        layout = QVBoxLayout(dialog)
        layout.addWidget(plain_label("选择参考记录后，在主界面下拉框选择具体圈次。此操作保留当前分析记录。"))
        search = QLineEdit()
        search.setPlaceholderText("筛选名称、车手、车辆、赛道、备注或日期")
        layout.addWidget(search)
        filters = RecordingFilters()
        filters.populate(entries, record_info)
        layout.addWidget(filters)
        listing = table(("场次", "名称", "车手", "车辆", "赛道", "时间 (UTC)", "备注", "状态", "文件"))
        listing.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        listing.horizontalHeader().setStretchLastSection(False)
        for index, width in enumerate((220, 170, 110, 140, 90, 170, 200, 80, 200)):
            listing.setColumnWidth(index, width)
        layout.addWidget(listing, 1)
        details = QPlainTextEdit()
        details.setReadOnly(True)
        details.setMaximumHeight(110)
        layout.addWidget(details)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("使用所选参考记录")
        layout.addWidget(buttons)

        def selection_changed():
            item = listing.item(listing.currentRow(), 0)
            buttons.button(QDialogButtonBox.Ok).setEnabled(item is not None)
            details.setPlainText(item.toolTip() if item else "")

        def populate():
            query = search.text().strip().casefold()
            visible = [entry for entry in entries
                       if filters.matches(entry, record_info[entry[0]])
                       and query in " ".join(recording_values(entry, record_info[entry[0]])).casefold()]
            fill_table(listing, [recording_values(entry, record_info[entry[0]]) for entry in visible])
            listing.clearSelection()
            listing.setCurrentCell(-1, -1)
            for index, entry in enumerate(visible):
                item = listing.item(index, 0)
                item.setData(Qt.UserRole, entry[0])
                item.setToolTip("\n".join(recording_values(entry, record_info[entry[0]])) + "\n" + entry[0])
            selection_changed()

        def accept():
            if listing.item(listing.currentRow(), 0) is not None:
                dialog.accept()

        search.textChanged.connect(populate)
        filters.changed.connect(populate)
        listing.itemSelectionChanged.connect(selection_changed)
        listing.itemDoubleClicked.connect(lambda *_: accept())
        buttons.accepted.connect(accept)
        buttons.rejected.connect(dialog.reject)
        populate()
        if dialog.exec_() == QDialog.Accepted:
            self.load_path(listing.item(listing.currentRow(), 0).data(Qt.UserRole), True)

    def edit_recording_info(self):
        path = self.selected_path()
        if not path:
            self.message.setText("请先在左侧选择需要命名的记录。")
            return
        metadata = next(entry[1] for entry in self._entries if entry[0] == path)
        try:
            info = load_recording_info(self.options["last_output_path"], path, metadata)
        except (OSError, ValueError) as error:
            self.show_error(str(error))
            return
        if edit_info_dialog(self, info, "编辑记录信息 / stint 命名",
                            "为整段记录设置名称和说明，仅保存在本地，不改变原始数据或随 ZIP 导出。",
                            lambda values: save_recording_info(self.options["last_output_path"], path, values)):
            self.refresh_library()
            self.refresh_reference_info()
            self.message.setText("记录信息已保存，驾驶记录和参考选择列表已更新。")

    def load_path(self, path, reference):
        if recorder.status.active and Path(recorder.status.folder) == Path(path):
            self.message.setText("此场次仍在记录，请停止记录后查看完整分析。")
            return

        installation = self.options["lfs_install_path"]

        def read():
            recording = load_recording(path)
            geometry = self.read_track_geometry(recording, installation) if not reference else None
            return recording, split_laps(recording), geometry

        def loaded(result):
            recording, laps, geometry = result
            if reference:
                self.set_reference(recording, laps)
            else:
                self.recording, self.laps = recording, laps
                self.map.clear_lap()
                self.map_comparison.setText("选择当前圈和参考圈以比较走线。")
                self.set_track_geometry(*geometry)
                self.lap = None
                self.refresh_export_actions()
                fill_table(self.lap_table, [(lap.number, lap_time(lap.duration), lap.status) for lap in laps])
                self.set_reference(recording, laps)
                if laps:
                    candidates = [index for index, lap in enumerate(laps) if lap.eligible]
                    self.lap_table.selectRow(candidates[-1] if candidates else 0)
                else:
                    self.title.setText("没有可分析的圈段")
            self.message.setText(f"已读取 {recording.count} 帧、{len(laps)} 个圈段。" + " ".join(recording.warnings))

        self.run_job(read, loaded, "正在读取记录并检查圈完整性…")

    def set_reference(self, recording, laps):
        self.reference, self.reference_laps = recording, laps
        name = recording.metadata.get("session_name") or Path(recording.path).name
        stint = recording.metadata.get("stint_number")
        label = f"参考：{name}" + (f" · Stint {stint}" if stint else "")
        self.reference_name.setText(label)
        self.reference_name.setToolTip(label + "\n" + recording.path)
        self.reference_combo.blockSignals(True)
        self.reference_combo.clear()
        for index, lap in enumerate(laps):
            self.reference_combo.addItem(f"第 {lap.number} 圈", index)
        best = best_lap(laps)
        selected = laps.index(best) if best else (0 if laps else -1)
        self.reference_combo.setCurrentIndex(selected)
        self.reference_combo.blockSignals(False)
        self.reference_lap = laps[selected] if selected >= 0 else None
        self.refresh_reference_info()
        self.refresh_analysis()

    def use_personal_best(self):
        if self.recording:
            self.set_reference(self.recording, self.laps)

    def select_reference_lap(self, index):
        self.reference_lap = self.reference_laps[index] if 0 <= index < len(self.reference_laps) else None
        self.refresh_reference_info()
        self.refresh_analysis()

    def reference_info(self, lap=None):
        info = load_lap_info(self.options["last_output_path"], self.reference, lap or self.reference_lap)
        defaults = load_recording_info(self.options["last_output_path"], self.reference.path, self.reference.metadata)
        return {key: info.get(key, value) for key, value in defaults.items()}

    def refresh_reference_info(self):
        available = self.reference is not None and self.reference_lap is not None
        self.edit_reference_action.setEnabled(available)
        self.refresh_export_actions()
        if not available:
            self.reference_details.clear()
            return
        try:
            info = self.reference_info()
        except (OSError, ValueError) as error:
            self.reference_details.setPlainText("参考圈信息读取失败：" + str(error))
            return
        lap = self.reference_lap
        title = info["name"] or f"第 {lap.number} 圈"
        self.reference_details.setPlainText(
            f"{title} · 车手：{info['driver'] or '未填写'} · 车辆说明：{info['vehicle'] or '未填写'}"
            f"\n备注：{info['notes'] or '未填写'}")
        signals_blocked = self.reference_combo.blockSignals(True)
        for index, reference_lap in enumerate(self.reference_laps):
            label = f"第 {reference_lap.number} 圈 · {lap_time(reference_lap.duration)} · {reference_lap.status}"
            try:
                details = self.reference_info(reference_lap)
                label = f"{details['name']} · {label}" if details["name"] else label
                tooltip = (f"{label}\n车手：{details['driver'] or '未填写'}\n车辆：{details['vehicle'] or '未填写'}"
                           f"\n赛道：{self.reference.metadata.get('track', '')}\n备注：{details['notes']}")
            except (OSError, ValueError) as error:
                label += " · 标注读取失败"
                tooltip = str(error)
            self.reference_combo.setItemText(index, label)
            self.reference_combo.setItemData(index, tooltip, Qt.ToolTipRole)
        self.reference_combo.blockSignals(signals_blocked)

    def edit_reference_info(self):
        if self.reference is None or self.reference_lap is None:
            return
        try:
            info = self.reference_info()
        except (OSError, ValueError) as error:
            self.show_error(str(error))
            return
        recording, lap = self.reference, self.reference_lap
        if edit_info_dialog(self, info, "编辑参考圈信息",
                            "信息仅保存在当前记录库，不改变原始车型与对比条件，也不随分享 ZIP 导出。",
                            lambda values: save_lap_info(self.options["last_output_path"], recording, lap, values)):
            self.refresh_reference_info()
            self.message.setText("参考圈信息已保存。")

    def select_lap(self):
        index = self.lap_table.currentRow()
        self.lap = self.laps[index] if 0 <= index < len(self.laps) else None
        self.refresh_analysis()

    def refresh_analysis(self):
        self.refresh_export_actions()
        if not self.recording or not self.lap:
            return
        self.ai_result = ""
        self.ai_model_used = ""
        self.analysis = analyse_comparison(self.recording, self.lap, self.reference, self.reference_lap)
        self.title.setText(f"第 {self.lap.number} 圈 · {lap_time(self.lap.duration)}")
        context = f"{self.recording.metadata.get('vehicle', '')} / {self.recording.metadata.get('track', '')}"
        self.recording_context.setText(context)
        self.recording_context.setToolTip(context + "\n" + self.recording.path)
        rows = []
        for channel, title, unit, scale in (("speed_m_s", "车速", "km/h", 3.6),
                                           ("throttle_raw", "油门", "%", 100),
                                           ("brake_raw", "刹车", "%", 100),
                                           ("steering", "转向输入", "fraction", 1)):
            rows.append((title, unit, self.channel_series(channel, scale)))
        if self.recording.metadata.get("game") == API.NAME_LMU:
            rows.append(("本侧近似边缘余量（车中心）", "m", self.channel_series("track_edge_clearance_m")))
        if "delta" in self.analysis:
            rows.insert(0, ("相对时间差 · 首个共同位置归零", "s",
                            [("当前−参考", CURRENT_COLOR, False, self.analysis["delta"])]))
        self.chart.set_rows(rows)
        can_compare = self.reference is not None and self.reference_lap is not None and not self.analysis.get("blockers")
        self.map.set_laps(self.recording, self.lap,
                          self.reference if can_compare else None,
                          self.reference_lap if can_compare else None)
        if self.analysis.get("blockers"):
            self.map_comparison.setText("未叠加参考圈：" + "；".join(self.analysis["blockers"]))
        elif can_compare:
            message = f"当前第 {self.lap.number} 圈 · 参考第 {self.reference_lap.number} 圈"
            if not any(point is not None for point in self.map.reference_points):
                message += "；参考圈没有可用位置数据。"
            self.map_comparison.setText(message)
        else:
            self.map_comparison.setText("尚未选择参考圈；当前仅显示本圈轨迹。")
        self.refresh_vehicle_chart()
        self.refresh_tables()
        self.render_insights()
        self.load_feedback()

    def channel_series(self, channel, scale=1):
        series = [("当前", CURRENT_COLOR, False, lap_trace(self.recording, self.lap, channel, scale))]
        if self.reference and self.reference_lap and not self.analysis.get("blockers"):
            series.append(("参考", REFERENCE_COLOR, True,
                           lap_trace(self.reference, self.reference_lap, channel, scale)))
        return series

    def refresh_vehicle_chart(self):
        if self.recording and self.lap:
            channel = self.channel_combo.currentData()
            unit, description = CHANNELS[channel]
            self.vehicle_chart.set_rows([(description, unit, self.channel_series(channel))])

    def refresh_tables(self):
        vehicle_rows, quality_rows = [], []
        for channel, (unit, description) in CHANNELS.items():
            stats = channel_stats(self.recording, self.lap, channel)
            if stats:
                vehicle_rows.append((channel, f"{stats['min']:.3f}", f"{stats['mean']:.3f}", f"{stats['max']:.3f}", unit))
            definition = self.recording.metadata.get("fields", {}).get(channel, {})
            missing = "游戏接口未提供" if definition.get("capability") == "unsupported" else "无可用样本"
            quality_rows.append((channel, f"{stats['count'] / (self.lap.end - self.lap.start):.1%}" if stats else missing,
                                 unit, description))
        fill_table(self.vehicle_table, vehicle_rows)
        fill_table(self.quality_table, quality_rows)
        a = setup_for_lap(self.recording, self.lap)
        b = setup_for_lap(self.reference, self.reference_lap) if self.reference and self.reference_lap else {}
        fill_table(self.setup_table, [(key, a.get(key, "—"), b.get(key, "—"), "" if a.get(key) == b.get(key) else "不同/缺失")
                                     for key in sorted(a.keys() | b.keys())])
        self.context_text.setPlainText(json.dumps({"初始条件": self.recording.metadata.get("initial_conditions", {}),
                                                  "条件变化": self.recording.conditions,
                                                  "人工驾驶档案": self.recording.metadata.get("driver_profile", {})},
                                                 ensure_ascii=False, indent=2))
        hz = self.recording.summary.get("observed_source_hz")
        self.quality_text.setPlainText(
            f"格式版本：{self.recording.metadata.get('schema_version')}\n"
            f"采样一致性：{self.recording.metadata.get('capture_consistency', '未知')}\n"
            f"源时间统计频率：{f'{hz:.2f} Hz' if isinstance(hz, (int, float)) else '旧记录未提供'}\n"
            f"当前圈：{self.lap.status}；圈时来源：{self.lap.timing_source}\n"
            "空值不代表零；无样本可能是游戏未开放、协议未启用或数据缺失。\n"
            + "\n".join(self.recording.warnings + self.analysis.get("blockers", []) + self.analysis.get("conditions", [])))
        segment_rows = []
        for section in self.analysis.get("segments", []):
            a_speed = section["current"].get("exit_speed_m_s")
            b_speed = section["reference"].get("exit_speed_m_s")
            segment_rows.append((f"{section['label']} · {section['start_m']:.0f}–{section['end_m']:.0f}", f"{section['loss_s']:+.3f}",
                                 f"{a_speed * 3.6:.1f}" if a_speed is not None else "—",
                                 f"{b_speed * 3.6:.1f}" if b_speed is not None else "—"))
        fill_table(self.segments, segment_rows)

    def select_segment(self):
        index = self.segments.currentRow()
        sections = self.analysis.get("segments", [])
        if 0 <= index < len(sections):
            section = sections[index]
            self.chart.set_range(max(0, section["start_m"] - 100), section["end_m"] + 100)
            self.chart.set_cursor(section["start_m"])
            self.map.set_cursor(section["start_m"])

    def render_insights(self):
        parts = ["驾驶观察 · 本地计算", *self.analysis.get("observations", []), "", "调教判断",
                 *self.analysis.get("setup_advice", []), "", "比较条件", *self.analysis.get("blockers", []),
                 *self.analysis.get("conditions", [])]
        if self.analysis.get("segmentation_description"):
            parts += ["", "分段方式：" + self.analysis["segmentation_description"]]
        self.insights.setPlainText("\n".join(parts))

    def import_zip(self):
        path, _ = QFileDialog.getOpenFileName(self, "导入 TinyPedal 分析包", "", "Telemetry (*.zip)")
        if path:
            self.import_path(path)

    def import_folder(self):
        path = QFileDialog.getExistingDirectory(self, "导入 TinyPedal 记录目录")
        if path:
            self.import_path(path)

    def import_path(self, path):
        library = self.options["last_output_path"]

        def imported(destination):
            self.refresh_library()
            self.message.setText("导入完成，请在记录库中选择：" + Path(destination).name)

        self.run_job(lambda: import_recording(path, library), imported, "正在验证并复制记录包，原文件保持不变…")

    def export_bundle(self):
        if not self.recording:
            self.message.setText("请先选择一份记录。")
            return
        path, _ = QFileDialog.getSaveFileName(self, "分享完整记录（包含原始名称与备注）", "telemetry.zip", "ZIP (*.zip)")
        if path:
            source = self.recording.path
            self.run_job(lambda: export_recording(source, path),
                         lambda filename: self.message.setText("记录包已导出：" + filename), "正在打包原始记录…")

    def refresh_export_actions(self):
        ready = self._job is None
        self.export_lap_button.setEnabled(bool(ready and self.recording and self.lap
                                              and self.recording.metadata.get("status") != "recording"))
        self.export_reference_action.setEnabled(bool(ready and self.reference and self.reference_lap
                                                    and self.reference.metadata.get("status") != "recording"))

    def export_selected_lap(self, checked=False, *, reference=False):
        recording, lap = (self.reference, self.reference_lap) if reference else (self.recording, self.lap)
        if recording is None or lap is None:
            self.message.setText("请先选择要导出的圈次。")
            return
        if self._job is not None:
            self.message.setText("正在处理上一项任务，请稍候。")
            return
        stint = recording.metadata.get("stint_number")
        prefix = f"stint{stint}" if stint else "telemetry"
        title = f"导出{'参考' if reference else '当前'}第 {lap.number} 圈 · {lap.status}（CSV + 说明）"
        path, _ = QFileDialog.getSaveFileName(self, title, f"{prefix}_lap{lap.number}.zip", "单圈数据 ZIP (*.zip)")
        if path:
            self.run_job(lambda: export_lap(recording, lap, path),
                         lambda filename: self.message.setText("单圈已导出：" + filename),
                         f"正在导出第 {lap.number} 圈原始数据…")

    def report(self):
        return {"created_utc": utc_now(), "source_session_id": self.recording.metadata.get("session_id"),
                "context": {key: self.recording.metadata.get(key) for key in ("game", "track", "vehicle", "driver")},
                "source_samples_sha256": self.recording.samples_sha256,
                "source_started_utc": self.recording.metadata.get("started_utc"),
                "source_lap": self.lap.number, "source_lap_start": self.lap.start,
                "reference_session_id": self.reference.metadata.get("session_id") if self.reference else None,
                "reference_samples_sha256": self.reference.samples_sha256 if self.reference else None,
                "reference_lap": self.reference_lap.number if self.reference_lap else None,
                "analysis": {key: value for key, value in self.analysis.items() if key != "delta"},
                "ai_text": self.ai_result, "ai_model": self.ai_model_used or None,
                "feedback": self.feedback.toPlainText()}

    def export_report(self):
        if not self.recording or not self.lap:
            return
        path, _ = QFileDialog.getSaveFileName(self, "导出分析", "driving-analysis.json", "JSON (*.json)")
        if path:
            try:
                save_json(Path(path), self.report())
                self.message.setText("分析已导出：" + path)
            except (OSError, ValueError) as error:
                self.show_error(str(error))

    def feedback_path(self):
        identity = [self.recording.samples_sha256]
        identity.append(self.lap.start)
        key = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode("utf-8")).hexdigest()[:24]
        return Path(self.options["last_output_path"]).expanduser() / "analysis" / f"{key}.json"

    def save_feedback(self):
        if not self.recording or not self.lap:
            return
        try:
            path = self.feedback_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            save_json(path, self.report())
            self.message.setText("本圈反馈与分析已保存，原始遥测保持不变。")
        except (OSError, ValueError) as error:
            self.show_error(str(error))

    def load_feedback(self):
        self.feedback.clear()
        path = self.feedback_path()
        if path.is_file():
            try:
                if path.stat().st_size > 2 * 1024 * 1024:
                    raise ValueError("反馈文件过大")
                previous = json.loads(path.read_text(encoding="utf-8"))
                self.feedback.setPlainText(str(previous.get("feedback", "")))
                if (self.reference and self.reference_lap
                        and previous.get("reference_samples_sha256") == self.reference.samples_sha256
                        and previous.get("reference_lap") == self.reference_lap.number):
                    self.ai_result = str(previous.get("ai_text", ""))
                    self.ai_model_used = str(previous.get("ai_model") or "")
            except (OSError, ValueError, AttributeError) as error:
                self.message.setText("历史反馈未读取：" + str(error))

    def shutdown(self):
        if self._job is not None:
            self._job.requestInterruption()
            self._job.wait()
