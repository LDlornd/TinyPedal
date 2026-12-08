# SPDX-License-Identifier: GPL-3.0-or-later
"""HUD 与驾驶分析两个入口；分离窗口搬移视图而不复制采集状态。"""

from PySide2.QtCore import Qt
from PySide2.QtWidgets import QMainWindow, QPushButton, QTabWidget, QVBoxLayout, QWidget

from .driving_analysis import DrivingAnalysis, plain_label


class DetachedAnalysis(QMainWindow):
    def __init__(self, workspace):
        super().__init__(workspace.window(), Qt.Window)
        self.workspace = workspace
        self.setWindowTitle("驾驶分析 — TinyPedal")
        self.resize(1380, 850)

    def closeEvent(self, event):
        self.workspace.attach_analysis()
        event.accept()


class WorkspaceView(QTabWidget):
    def __init__(self, hud, automatic, parent=None):
        super().__init__(parent)
        self.hud = hud
        self.addTab(hud, "HUD")
        self.analysis_page = QWidget()
        self.analysis_layout = QVBoxLayout(self.analysis_page)
        self.analysis_layout.setContentsMargins(0, 0, 0, 0)
        self.analysis = DrivingAnalysis(automatic, self.analysis_page)
        self.analysis.detachRequested.connect(self.toggle_detached)
        self.analysis_layout.addWidget(self.analysis)
        self.detached = None
        self.placeholder = QWidget()
        placeholder_layout = QVBoxLayout(self.placeholder)
        placeholder_layout.addWidget(plain_label("驾驶分析已在独立窗口打开。HUD 与自动记录继续运行。"))
        return_button = QPushButton("返回主窗口")
        return_button.clicked.connect(self.attach_analysis)
        placeholder_layout.addWidget(return_button)
        placeholder_layout.addStretch()
        self.analysis_layout.addWidget(self.placeholder)
        self.placeholder.hide()
        self.addTab(self.analysis_page, "驾驶分析")
        self.currentChanged.connect(self.workspace_changed)

    def workspace_changed(self, index):
        if index == 1 and self.detached is None:
            window = self.window()
            screen = window.screen().availableGeometry()
            window.resize(min(screen.width(), max(window.width(), 1320)),
                          min(screen.height(), max(window.height(), 800)))

    def toggle_detached(self):
        if self.detached is not None:
            self.attach_analysis()
            return
        self.analysis_layout.removeWidget(self.analysis)
        self.detached = DetachedAnalysis(self)
        self.detached.setCentralWidget(self.analysis)
        self.placeholder.show()
        self.detached.show()

    def attach_analysis(self):
        if self.detached is None:
            return
        window, self.detached = self.detached, None
        window.takeCentralWidget()
        self.analysis_layout.insertWidget(0, self.analysis)
        self.analysis.show()
        self.placeholder.hide()
        window.hide()
        window.deleteLater()
        self.setCurrentIndex(1)

    def select_preset_tab(self):
        self.setCurrentIndex(0)
        self.hud.select_preset_tab()

    def select_spectate_tab(self):
        self.setCurrentIndex(0)
        self.hud.select_spectate_tab()

    def select_pacenotes_tab(self):
        self.setCurrentIndex(0)
        self.hud.select_pacenotes_tab()

    def select_hotkey_tab(self):
        self.setCurrentIndex(0)
        self.hud.select_hotkey_tab()

    def shutdown(self):
        self.analysis.shutdown()
        if self.detached is not None:
            self.detached.hide()
