# SPDX-License-Identifier: GPL-3.0-or-later
"""应用级自动记录调度；窗口仅修改配置，不拥有采集线程。"""

from __future__ import annotations

import json
import logging

from PySide2.QtCore import QObject, QTimer, Signal

from .constant import API, CONFIG
from .driving_recording import RecordingNotReady
from .telemetry_sample import sample_reader, recording_pit_state

logger = logging.getLogger(__name__)


class AutomaticRecording(QObject):
    changed = Signal()

    def __init__(self, api, recorder, config, parent=None):
        super().__init__(parent)
        self.api, self.recorder, self.config = api, recorder, config
        self.error = ""
        self._stamp = None
        self._last_stopped = ""
        self._user_paused = False
        self._pit_seen = False
        self._pit_context = None
        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self.tick)
        self.timer.start()

    @property
    def options(self):
        return self.config.user.config["driving_recording"]

    def set_enabled(self, enabled):
        self.options["auto_record"] = bool(enabled)
        self.error = ""
        self._user_paused = False
        self._pit_seen = False
        self._stamp = None
        self._last_stopped = self.recorder.status.folder
        self.config.save(config_type=CONFIG.TYPE_CONFIG)
        if not enabled and self.recorder.status.active and self.recorder.status.mode == "automatic":
            self.recorder.stop("user_stopped")
        self.changed.emit()

    def tick(self):
        status = self.recorder.status
        if status.active:
            self.changed.emit()
            return
        if status.folder and status.folder != self._last_stopped:
            self._last_stopped = status.folder
            if status.reason in ("user_stopped", "window_closed"):
                self._user_paused = True
            if status.reason == "pit_entered":
                self._pit_seen = True
            if status.error:
                self.error = status.error
        self.changed.emit()
        if not self.options["auto_record"] or self.error or self.api.read is None:
            return
        try:
            context = (self.api.name, self.api.read.session.track_name(),
                       self.api.read.vehicle.vehicle_model(), self.api.read.session.recording_identifier())
            pit_context = (context[0], context[1], context[3])
            if pit_context != self._pit_context:
                self._pit_context = pit_context
                self._pit_seen = False
            frame = sample_reader(self.api.read, self.api.name)
            pit_state = recording_pit_state(self.api.read, frame)
            if pit_state is True:
                self._pit_seen = True
                self._stamp = None
                return
            if frame is None:
                self._stamp = None
                return
            if self.api.name == API.NAME_LFS and context[2] in ("", "LFS", "Unknown"):
                # OutSim 可能先于车型数据恢复，等车型确认后再关联场次。
                return
            stamp = (frame.generation, frame.source_time_s)
            if stamp == self._stamp:
                return
            previous_stamp, self._stamp = self._stamp, stamp
            if previous_stamp is None or self._user_paused or pit_state is None:
                return
            if not self.options["driver_name"].strip():
                self._pit_seen = False
                return
            self.recorder.start(
                self.api.read, self.api.name, self.options["last_output_path"],
                self.options["driver_name"], "", "",
                self.options["sampling_interval"], api_config=self.config.api.copy(),
                mode="automatic", driver_profile=json.loads(self.options["driver_profile_json"]),
                start_reason="pit_exit" if self._pit_seen else "mid_session",
            )
            self._pit_seen = False
        except RecordingNotReady:
            self._stamp = None
        except (OSError, ValueError, RuntimeError, AttributeError, IndexError) as error:
            self.error = str(error)
            logger.exception("Automatic recording stopped; user action required")
            self.changed.emit()

    def close(self):
        self.timer.stop()
        self.recorder.stop("application_closed")
