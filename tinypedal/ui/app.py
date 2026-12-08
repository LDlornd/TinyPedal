#  TinyPedal is an open-source overlay application for racing simulation.
#  Copyright (C) 2022-2026 TinyPedal developers, see contributors.md file
#
#  This file is part of TinyPedal.
#
#  This program is free software: you can redistribute it and/or modify
#  it under the terms of the GNU General Public License as published by
#  the Free Software Foundation, either version 3 of the License, or
#  (at your option) any later version.
#
#  This program is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#  GNU General Public License for more details.
#
#  You should have received a copy of the GNU General Public License
#  along with this program.  If not, see <https://www.gnu.org/licenses/>.

"""
Main application window
"""

import logging
from typing import Callable

from PySide2.QtCore import Qt, Slot
from PySide2.QtWidgets import (
    QApplication,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QStatusBar,
    QSystemTrayIcon,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

import tinypedal

from .. import api, app_signal, cfg, mctrl, wctrl, recorder
from ..automatic_recording import AutomaticRecording
from ..constant import APP, CONFIG
from ..i18n import tr
from ._common import BaseDialog, UIScaler
from ._style import set_style_palette, set_style_window
from .hotkey_view import HotkeyList
from .menu import APIMenu, ConfigMenu, HelpMenu, OverlayMenu, ToolsMenu, WindowMenu
from .module_view import ModuleList
from .notification import NotifyBar
from .pace_notes_view import PaceNotesControl
from .preset_view import PresetList
from .spectate_view import SpectateList
from .driving_workspace import WorkspaceView

logger = logging.getLogger(__name__)


class TabView(QWidget):
    """Tab view"""

    def __init__(self, parent):
        super().__init__(parent)
        # Notify bar
        notify_bar = NotifyBar(self)
        notify_bar.presetlocked.clicked.connect(self.select_preset_tab)
        notify_bar.spectate.clicked.connect(self.select_spectate_tab)
        notify_bar.pacenotes.clicked.connect(self.select_pacenotes_tab)
        notify_bar.hotkey.clicked.connect(self.select_hotkey_tab)

        # Tabs
        widget_tab = ModuleList(self, wctrl)
        module_tab = ModuleList(self, mctrl)
        preset_tab = PresetList(self)
        spectate_tab = SpectateList(self)
        pacenotes_tab = PaceNotesControl(self)
        hotkey_tab = HotkeyList(self)

        self._tabs = QTabWidget(self)
        self._tabs.addTab(widget_tab, tr("Widget"))  # 0
        self._tabs.addTab(module_tab, tr("Module"))  # 1
        self._tabs.addTab(preset_tab, tr("Preset"))  # 2
        self._tabs.addTab(spectate_tab, tr("Spectate"))  # 3
        self._tabs.addTab(pacenotes_tab, tr("Pacenotes"))  # 4
        self._tabs.addTab(hotkey_tab, tr("Hotkey"))  # 5
        self._tabs.currentChanged.connect(self.refresh)

        # Main view
        layout_main = QVBoxLayout()
        layout_main.setContentsMargins(0, 0, 0, 0)
        layout_main.setSpacing(0)
        layout_main.addWidget(self._tabs)
        layout_main.addWidget(notify_bar)
        self.setLayout(layout_main)

        # Connect app signal
        app_signal.updates.connect(notify_bar.updates.checking)
        app_signal.refresh.connect(notify_bar.refresh)

        app_signal.refresh.connect(widget_tab.refresh)
        app_signal.refresh.connect(module_tab.refresh)
        app_signal.refresh.connect(preset_tab.refresh)
        app_signal.refresh.connect(spectate_tab.refresh)
        app_signal.refresh.connect(pacenotes_tab.refresh)
        app_signal.refresh.connect(hotkey_tab.refresh)

    def refresh(self):
        """Refresh tab area"""
        # Workaround to correct tab scroll area size after height changed
        width = self.width()
        height = self.height()
        self.resize(width, height - 1)
        self.resize(width, height + 1)

    def select_preset_tab(self):
        """Select preset tab"""
        self._tabs.setCurrentIndex(2)

    def select_spectate_tab(self):
        """Select spectate tab"""
        self._tabs.setCurrentIndex(3)

    def select_pacenotes_tab(self):
        """Select pace notes tab"""
        self._tabs.setCurrentIndex(4)

    def select_hotkey_tab(self):
        """Select hotkey tab"""
        self._tabs.setCurrentIndex(5)


class StatusButtonBar(QStatusBar):
    """Status button bar"""

    def __init__(self, parent):
        super().__init__(parent)
        self.button_api = QPushButton("")
        self.button_api.setObjectName("statusBarButtonAPI")
        self.button_api.clicked.connect(self.refresh)
        self.button_api.setToolTip(tr("Config Telemetry API"))

        self.button_style = QPushButton("")
        self.button_style.clicked.connect(self.toggle_color_theme)
        self.button_style.setToolTip(tr("Toggle Window Color Theme"))

        self.button_dpiscale = QPushButton("")
        self.button_dpiscale.clicked.connect(self.toggle_dpi_scaling)
        self.button_dpiscale.setToolTip(tr("Toggle High DPI Scaling"))
        self._last_dpi_scaling = cfg.application["enable_high_dpi_scaling"]

        self.addPermanentWidget(self.button_api)
        self.addWidget(self.button_style)
        self.addWidget(self.button_dpiscale)

        app_signal.refresh.connect(self.refresh)

    @Slot(bool)  # type: ignore[operator]
    def refresh(self):
        """Refresh status bar"""
        if cfg.api["enable_active_state_override"]:
            text_api_status = tr("overriding")
        else:
            text_api_status = api.read.state.version()
        self.button_api.setText(tr("API: {0} ({1})").format(api.alias, text_api_status))

        self.button_style.setText(tr("UI: {0}").format(cfg.application['window_color_theme']))

        if cfg.application["enable_high_dpi_scaling"]:
            text_dpi = tr("Auto")
        else:
            text_dpi = tr("Off")
        if self._last_dpi_scaling != cfg.application["enable_high_dpi_scaling"]:
            text_need_restart = "*"
        else:
            text_need_restart = ""
        self.button_dpiscale.setText(tr("Scale: {0}{1}").format(text_dpi, text_need_restart))

    def toggle_dpi_scaling(self):
        """Toggle DPI scaling"""
        if cfg.application["enable_high_dpi_scaling"]:
            state = tr("Disable")
            desc = tr("not be scaled under high DPI screen resolution.")
        else:
            state = tr("Enable")
            desc = tr("be auto-scaled according to system DPI scaling setting.")
        msg_text = (
            tr("{0} <b>High DPI Scaling</b> and restart <b>TinyPedal</b>?<br><br><b>Window</b> and <b>Overlay</b> size and position will {1}").format(state, desc)
        )
        restart_msg = QMessageBox.question(
            self, tr("High DPI Scaling"), msg_text,
            buttons=QMessageBox.Yes | QMessageBox.No,
            defaultButton=QMessageBox.No,
        )
        if restart_msg != QMessageBox.Yes:
            return

        cfg.application["enable_high_dpi_scaling"] = not cfg.application["enable_high_dpi_scaling"]
        cfg.save(config_type=CONFIG.TYPE_CONFIG)
        app_signal.restart.emit(True)

    def toggle_color_theme(self):
        """Toggle color theme"""
        if cfg.application["window_color_theme"] == "Dark":
            cfg.application["window_color_theme"] = "Light"
        else:
            cfg.application["window_color_theme"] = "Dark"
        cfg.save(config_type=CONFIG.TYPE_CONFIG)
        app_signal.refresh.emit(True)


class AppWindow(QMainWindow):
    """Main application window"""

    def __init__(self):
        super().__init__()
        self.setWindowTitle(tr("{0} v{1}").format(APP.TINYPEDAL, APP.VERSION))
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self.last_style = None
        self.closing = False

        # Load style before UI
        self.refresh()

        # Status bar
        self.setStatusBar(StatusButtonBar(self))

        # Menu bar
        self.set_menu_bar()

        # Tab view
        self.automatic_recording = AutomaticRecording(api, recorder, cfg, self)
        self.setCentralWidget(WorkspaceView(TabView(self), self.automatic_recording, self))
        self.recording_status = QLabel()
        self.statusBar().addPermanentWidget(self.recording_status)
        self.automatic_recording.changed.connect(self.refresh_recording_status)

        # Tray icon
        self.set_tray_icon()

        # Window state
        self.set_window_state()
        self.__connect_signal()

    @Slot(bool)  # type: ignore[operator]
    def refresh(self):
        """Refresh GUI"""
        # Window style
        style = cfg.application["window_color_theme"]
        if self.last_style != style:
            self.last_style = style
            set_style_palette(self.last_style)
            self.setStyleSheet(set_style_window(QApplication.font().pointSize()))
            logger.info("GUI: loading window color theme: %s", style)

    def set_menu_bar(self):
        """Set menu bar"""
        logger.info("GUI: loading window menu")
        menu = self.menuBar()
        # Overlay menu
        menu_overlay = OverlayMenu(tr("Overlay"), self)
        menu.addMenu(menu_overlay)
        # API menu
        menu_api = APIMenu(tr("API"), self)
        menu.addMenu(menu_api)
        self.statusBar().button_api.setMenu(menu_api)
        # Config menu
        menu_config = ConfigMenu(tr("Config"), self)
        menu.addMenu(menu_config)
        # Tools menu
        menu_tools = ToolsMenu(tr("Tools"), self)
        menu.addMenu(menu_tools)
        # Window menu
        menu_window = WindowMenu(tr("Window"), self)
        menu.addMenu(menu_window)
        # Help menu
        menu_help = HelpMenu(tr("Help"), self)
        menu.addMenu(menu_help)

    def set_tray_icon(self):
        """Set tray icon"""
        logger.info("GUI: loading tray icon")
        tray_icon = QSystemTrayIcon(self)
        # Config tray icon
        tray_icon.setIcon(self.windowIcon())
        tray_icon.setToolTip(self.windowTitle())
        tray_icon.activated.connect(self.tray_doubleclick)
        # Add tray menu
        tray_menu = OverlayMenu(tr("Overlay"), self, True)
        tray_icon.setContextMenu(tray_menu)
        tray_icon.show()

    def tray_doubleclick(self, active_reason: QSystemTrayIcon.ActivationReason):
        """Tray doubleclick"""
        if active_reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.show_app()

    def set_window_state(self):
        """Set initial window state"""
        self.setMinimumSize(UIScaler.size(23), UIScaler.size(36))
        self.setWindowFlag(Qt.WindowMaximizeButtonHint, True)

        if cfg.application["remember_size"]:
            self.resize(
                cfg.application["window_width"],
                cfg.application["window_height"],
            )

        if cfg.application["remember_position"]:
            self.load_window_position()

        if cfg.compatibility["enable_window_position_correction"]:
            self.verify_window_position()

        if cfg.application["show_at_startup"]:
            self.showNormal()
        elif not cfg.application["minimize_to_tray"]:
            self.showMinimized()

    def load_window_position(self):
        """Load window position"""
        logger.info("GUI: loading window setting")
        app_pos_x = cfg.application["position_x"]
        app_pos_y = cfg.application["position_y"]
        # Save new x,y position if preset value at 0,0
        if 0 == app_pos_x == app_pos_y:
            self.save_window_state()
        else:
            self.move(app_pos_x, app_pos_y)

    def verify_window_position(self):
        """Verify window position"""
        # Get screen size from the screen where app window located
        screen_geo = self.screen().geometry()
        # Limiting position value if out of screen range
        app_pos_x = min(
            max(self.x(), screen_geo.left()),
            screen_geo.right() - self.minimumWidth(),
        )
        app_pos_y = min(
            max(self.y(), screen_geo.top()),
            screen_geo.bottom() - self.minimumHeight(),
        )
        # Re-adjust position only if mismatched
        if self.x() != app_pos_x or self.y() != app_pos_y:
            self.move(app_pos_x, app_pos_y)
            logger.info("GUI: window position corrected")

    def save_window_state(self):
        """Save window state"""
        save_changes = False

        if cfg.application["remember_position"]:
            last_pos = cfg.application["position_x"], cfg.application["position_y"]
            new_pos = self.x(), self.y()
            if last_pos != new_pos:
                cfg.application["position_x"] = new_pos[0]
                cfg.application["position_y"] = new_pos[1]
                save_changes = True

        if cfg.application["remember_size"]:
            last_size = cfg.application["window_width"], cfg.application["window_height"]
            new_size = self.width(), self.height()
            if last_size != new_size:
                cfg.application["window_width"] = new_size[0]
                cfg.application["window_height"] = new_size[1]
                save_changes = True

        if save_changes:
            cfg.save(0, config_type=CONFIG.TYPE_CONFIG)

    def show_app(self):
        """Show app window"""
        self.showNormal()
        self.activateWindow()
        app_signal.refresh.emit(True)

    @Slot(bool)  # type: ignore[operator]
    def restart_app(self):
        """Restart app"""
        self.save_window_state()
        self.automatic_recording.close()
        self.centralWidget().shutdown()
        tinypedal.restart()

    @Slot(bool)  # type: ignore[operator]
    def quit_app(self):
        """Quit manager"""
        if self.closing:  # one-time quit only
            return
        self.closing = True
        self.save_window_state()
        self.automatic_recording.close()
        self.centralWidget().shutdown()
        self.__break_signal()
        self.findChild(QSystemTrayIcon).hide()  # workaround tray icon not removed after exited
        tinypedal.close()
        QApplication.quit()

    def refresh_recording_status(self):
        status = recorder.status
        if status.active:
            text = f"● 记录中 · {status.samples} 帧"
        elif self.automatic_recording.error:
            text = "记录失败 · 详情见驾驶分析"
        else:
            text = "自动记录待命" if cfg.user.config["driving_recording"]["auto_record"] else "记录已停止"
        self.recording_status.setText(text)

    def closeEvent(self, event):
        """Minimize to tray"""
        if cfg.application["minimize_to_tray"]:
            event.ignore()
            self.hide()
        else:
            self.quit_app()

    @Slot(bool)  # type: ignore[operator]
    def reload_preset(self, reload_preset: bool):
        """Reload current preset"""
        # Close any config dialog first
        for _widget in self.findChildren(BaseDialog):
            _widget.interrupt()
        tinypedal.reload(reload_preset)
        app_signal.refresh.emit(True)

    @Slot(object)  # type: ignore[operator]
    def hotkey_command(self, hotkey_func: Callable):
        """Hotkey command must be run in main thread"""
        hotkey_func()

    def __connect_signal(self):
        """Connect signal"""
        app_signal.hotkey.connect(self.hotkey_command)
        app_signal.refresh.connect(self.refresh)
        app_signal.restart.connect(self.restart_app)
        app_signal.quitapp.connect(self.quit_app)
        app_signal.reload.connect(self.reload_preset)
        logger.info("GUI: connect signals")

    def __break_signal(self):
        """Disconnect signal"""
        app_signal.hotkey.disconnect()
        app_signal.updates.disconnect()
        app_signal.refresh.disconnect()
        app_signal.restart.disconnect()
        app_signal.quitapp.disconnect()
        app_signal.reload.disconnect()
        logger.info("GUI: disconnect signals")
