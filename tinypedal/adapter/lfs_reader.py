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

"""LFS 本车遥测与 InSim 多车位置；未提供的通道沿用显示层约定的不可用值。

赛事圈时由 InSim 确认；排名、刹车温度及轮胎压力尚未提供，
不要将显示兼容值用于数据分析；导出直接使用带缺失状态的原始快照。
"""

from __future__ import annotations

import math

from ..constant import DATA
from ..formatter import strip_invalid_char
from . import _reader
from .lfs_insim import CarState
from .lfs_udp import Dashboard, Physics, Telemetry

EMPTY_PHYSICS = Physics()
EMPTY_DASHBOARD = Dashboard()
EMPTY_CAR = CarState()


def map_heading(heading: float) -> float:
    """将 LFS 从 +Y 逆时针计量的朝向换成 TinyPedal 导航角。"""
    return heading + math.pi / 2


class DataAdapter:
    __slots__ = ("source",)

    def __init__(self, source: Telemetry):
        self.source = source

    @property
    def sim(self):
        return self.source.snapshot().physics or EMPTY_PHYSICS

    @property
    def gauge(self):
        return self.source.snapshot().dashboard or EMPTY_DASHBOARD

    def pedals(self):
        snapshot = self.source.snapshot()
        if snapshot.physics is not None and snapshot.physics.inputs is not None:
            inputs = snapshot.physics.inputs
            return inputs[0], inputs[1], inputs[3]
        gauge = snapshot.dashboard or EMPTY_DASHBOARD
        return gauge.throttle, gauge.brake, gauge.clutch

    def local_velocity(self):
        sim = self.sim
        x, y, z = sim.velocity
        return (x * math.cos(sim.heading) + y * math.sin(sim.heading),
                x * math.sin(sim.heading) - y * math.cos(sim.heading), z)

    def wheel_values(self, field: str, scale: float = 1):
        wheels = self.sim.wheels
        return tuple(getattr(wheel, field) * scale for wheel in wheels) if wheels else DATA.WHEELS_ZERO

    def opponent(self, index: int) -> CarState:
        cars = self.source.snapshot().opponents
        return cars[index - 1] if 1 <= index <= len(cars) else EMPTY_CAR


class State(_reader.State, DataAdapter):
    __slots__ = ()

    def active(self) -> bool:
        snapshot = self.source.snapshot()
        return bool(snapshot.track_name) and snapshot.physics is not None

    def paused(self) -> bool:
        return not self.active()

    def resets(self) -> int:
        return self.source.snapshot().generation

    def version(self) -> str:
        if self.source.error:
            return "LFS UDP: " + self.source.error
        snapshot = self.source.snapshot()
        if not snapshot.track_name:
            if self.source.config["enable_auto_track_name"]:
                port = self.source.config["insim_port"]
                return f"LFS InSim: {snapshot.track_error} (/insim {port})"
            return "LFS UDP: set track_name in API Options"
        if snapshot.physics is None:
            return "LFS UDP: waiting"
        protocol = "OutSim 1ff" if snapshot.physics.inputs is not None else "OutSim legacy"
        timing = "timing ready" if snapshot.timing_ready else "timing: cross start/finish"
        if not snapshot.race.player_id:
            timing = "timing: waiting for local InSim player"
        traffic = f"traffic: {len(snapshot.opponents)}"
        return protocol + " | " + snapshot.track_name + " | " + timing + " | " + traffic

    def capture(self) -> _reader.TelemetryFrame | None:
        """导出使用同一物理快照；缺失通道保留 None，不使用显示兼容值。"""
        snapshot = self.source.snapshot()
        sim, gauge = snapshot.physics, snapshot.dashboard
        if sim is None or not snapshot.track_name:
            return None
        pedals = sim.inputs
        capacity = self.source.config["fuel_capacity"]
        length = snapshot.track_length
        values = {
            "lap_completed": snapshot.race.completed if snapshot.race.last_laptime > 0 else None,
            "lap_time_s": snapshot.current_laptime if snapshot.timing_ready else None,
            "last_lap_time_s": snapshot.last_laptime or None,
            "outsim_time_ms": sim.time_ms,
            "outgauge_time_ms": gauge.time_ms if gauge else None,
            "speed_m_s": math.sqrt(sum(value * value for value in sim.velocity)),
            "gear": sim.gear if sim.gear is not None else (gauge.gear - 1 if gauge else None),
            "rpm": sim.engine_rad_s * 30 / math.pi if sim.engine_rad_s is not None else (gauge.rpm if gauge else None),
            "throttle_raw": pedals[0] if pedals else (gauge.throttle if gauge else None),
            "brake_raw": pedals[1] if pedals else (gauge.brake if gauge else None),
            "clutch_raw": pedals[3] if pedals else (gauge.clutch if gauge else None),
            "steering": pedals[2] if pedals else None,
            "handbrake": pedals[4] if pedals else None,
            "fuel_fraction": gauge.fuel_fraction if gauge else None,
            "fuel_l": gauge.fuel_fraction * capacity if gauge and capacity > 0 else None,
            "water_temperature_c": gauge.water_c if gauge else None,
            "oil_temperature_c": gauge.oil_c if gauge else None,
            "steering_torque_nm": sim.steering_torque_nm,
            "max_torque_at_rpm_nm": sim.max_torque_nm,
            "lap_distance_m": sim.lap_distance_m,
            "lap_progress": max(0.0, min(1.0, sim.indexed_distance_m / length))
            if sim.indexed_distance_m is not None and length > 0 else None,
            "indexed_distance_m": sim.indexed_distance_m,
            "yaw_rad": map_heading(sim.heading),
            "map_x_m": sim.position[0],
            "map_y_m": sim.position[1],
            "height_m": sim.position[2],
            "accel_lateral_m_s2": sim.acceleration[0],
            "accel_braking_m_s2": -sim.acceleration[1],
            "accel_vertical_m_s2": sim.acceleration[2],
            "raw_heading_rad": sim.heading,
            "raw_pitch_rad": sim.pitch,
            "raw_roll_rad": sim.roll,
            "track_length_m": length if length > 0 else None,
            "sector_index": snapshot.race.sector_index if snapshot.race.player_id else None,
            "in_pits": snapshot.race.in_pits if snapshot.race.player_id else None,
            "steering_range_deg": self.source.config["steering_range"] or None,
            "turbo_pressure_pa": gauge.turbo_bar * 100000 if gauge else None,
            "oil_pressure_pa": gauge.oil_pressure_bar * 100000 if gauge else None,
        }
        for index, axis in enumerate(("x", "y", "z")):
            values[f"raw_position_{axis}_m"] = sim.position[index]
            values[f"raw_velocity_{axis}_m_s"] = sim.velocity[index]
            values[f"raw_acceleration_{axis}_m_s2"] = sim.acceleration[index]
            values[f"raw_angular_velocity_{axis}_rad_s"] = sim.angular_velocity[index]
        for name, wheel in zip(("fl", "fr", "rl", "rr"), sim.wheels):
            values.update({
                f"suspension_{name}_mm": wheel.suspension_m * 1000,
                f"rotation_{name}_rad_s": -wheel.rotation_rad_s,
                f"load_{name}_n": wheel.load_n,
                f"slip_angle_{name}_rad": math.atan(wheel.tan_slip_angle),
                f"air_temperature_{name}_c": wheel.air_temperature_c,
                f"slip_ratio_{name}_fraction": wheel.slip_ratio,
                f"slip_fraction_{name}_fraction": wheel.slip_fraction_byte / 255,
                f"touching_{name}_bool": bool(wheel.touching),
                f"steer_{name}_rad": wheel.steer_rad,
                f"force_x_{name}_n": wheel.force_x_n,
                f"force_y_{name}_n": wheel.force_y_n,
                f"lean_{name}_rad": wheel.lean_rad,
            })
        return _reader.TelemetryFrame(sim.time_ms / 1000, snapshot.generation, values)


class Brake(_reader.Brake, DataAdapter):
    __slots__ = ()

    def compound_name(self, index: int | None = None) -> tuple[str, str]:
        return ("",) * 2

    def bias_front(self, index: int | None = None) -> float:
        return 0.0

    def migration(self, index: int | None = None) -> float:
        return 0.0

    def pressure(self, index: int | None = None, scale: float = 1) -> tuple[float, ...]:
        return DATA.WHEELS_ZERO

    def temperature(self, index: int | None = None) -> tuple[float, ...]:
        return DATA.TYRE_AVERAGE_NA

    def wear(self, index: int | None = None) -> tuple[float, ...]:
        return DATA.WHEELS_ZERO


class ElectricMotor(_reader.ElectricMotor, DataAdapter):
    __slots__ = ()

    def state(self, index: int | None = None) -> int:
        return 0

    def battery_charge(self, index: int | None = None) -> float:
        return 0.0

    def rpm(self, index: int | None = None) -> float:
        return 0.0

    def torque(self, index: int | None = None) -> float:
        return 0.0

    def motor_temperature(self, index: int | None = None) -> float:
        return DATA.ABS_ZERO_CELSIUS

    def water_temperature(self, index: int | None = None) -> float:
        return DATA.ABS_ZERO_CELSIUS

    def regeneration_level(self, index: int | None = None) -> float:
        return 0.0


class Engine(_reader.Engine, DataAdapter):
    __slots__ = ()

    def gear(self, index: int | None = None) -> int:
        return self.sim.gear if self.sim.gear is not None else self.gauge.gear - 1

    def gear_max(self, index: int | None = None) -> int:
        return 0

    def rpm(self, index: int | None = None) -> float:
        return self.sim.engine_rad_s * 30 / math.pi if self.sim.engine_rad_s is not None else self.gauge.rpm

    def rpm_max(self, index: int | None = None) -> float:
        return self.source.config["engine_rpm_max"]

    def torque(self, index: int | None = None) -> float:
        return 0.0

    def turbo(self, index: int | None = None) -> float:
        return self.gauge.turbo_bar * 100000

    def oil_temperature(self, index: int | None = None) -> float:
        return self.gauge.oil_c if self.source.snapshot().dashboard is not None else DATA.ABS_ZERO_CELSIUS

    def water_temperature(self, index: int | None = None) -> float:
        return self.gauge.water_c if self.source.snapshot().dashboard is not None else DATA.ABS_ZERO_CELSIUS

    def exhaust_temperature(self, index: int | None = None) -> float:
        return DATA.ABS_ZERO_CELSIUS

    def lift_and_coast_progress(self, index: int | None = None) -> float:
        return 0.0

    def fuel(self, index: int | None = None) -> float:
        if index not in (None, 0):
            return 0.0
        return self.gauge.fuel_fraction * self.source.config["fuel_capacity"]

    def fuel_fraction(self, index: int | None = None) -> float:
        if index not in (None, 0):
            return 0.0
        return self.gauge.fuel_fraction

    def tank_capacity(self, index: int | None = None) -> float:
        return self.source.config["fuel_capacity"]

    def virtual_energy(self, index: int | None = None) -> float:
        return 0.0

    def max_virtual_energy(self) -> float:
        return 0.0

    def absolute_refill(self) -> float:
        return 0.0


class Inputs(_reader.Inputs, DataAdapter):
    __slots__ = ()

    def throttle(self, index: int | None = None) -> float:
        return self.pedals()[0] if index in (None, 0) else 0.0

    def throttle_raw(self, index: int | None = None) -> float:
        return self.throttle(index)

    def brake(self, index: int | None = None) -> float:
        return self.pedals()[1] if index in (None, 0) else 0.0

    def brake_raw(self, index: int | None = None) -> float:
        return self.brake(index)

    def clutch(self, index: int | None = None) -> float:
        return self.pedals()[2] if index in (None, 0) else 0.0

    def clutch_raw(self, index: int | None = None) -> float:
        return self.clutch(index)

    def steering(self, index: int | None = None) -> float:
        if index not in (None, 0):
            return 0.0
        return self.sim.inputs[2] if self.sim.inputs is not None else 0.0

    def steering_range(self, index: int | None = None) -> float:
        return self.source.config["steering_range"]

    def force_feedback(self) -> float:
        return 0.0


class Lap(_reader.Lap, DataAdapter):
    __slots__ = ()

    def completed(self, index: int | None = None) -> int:
        return self.source.snapshot().timed_laps if index in (None, 0) else 0

    def track_length(self) -> float:
        return self.source.snapshot().track_length

    def distance(self, index: int | None = None) -> float:
        if index not in (None, 0):
            return -1.0
        snapshot = self.source.snapshot()
        # 未定位圈起点时不让录制模块从半圈开始建立参考数据。
        if snapshot.physics is None or not snapshot.timing_ready:
            return -1.0
        # IndexedDistance 是固定赛道尺，CurrentLapDist 会随每圈行驶线路变化。
        distance = snapshot.physics.indexed_distance_m
        return distance if distance is not None else -1.0

    def progress(self, index: int | None = None) -> float:
        return max(0.0, min(1.0, self.distance(index) / self.track_length())) if self.track_length() > 0 else 0.0

    def maximum(self) -> int:
        return DATA.MAX_LAPS

    def remaining(self, index: int | None = None) -> float:
        return 0.0

    def sector_index(self, index: int | None = None) -> int:
        return self.source.snapshot().race.sector_index if index in (None, 0) else 0

    def safety_car_distance(self) -> float:
        return 0.0

    def safety_car_active(self) -> bool:
        return False


class Session(_reader.Session, DataAdapter):
    __slots__ = ()

    def combo_name(self) -> str:
        return strip_invalid_char(self.track_name() + " - " + (self.gauge.car or "LFS"))

    def track_name(self) -> str:
        return strip_invalid_char(self.source.snapshot().track_name)

    def identifier(self) -> tuple[int, int, int]:
        return self.source.snapshot().generation, int(self.elapsed()), 0

    def recording_identifier(self) -> int:
        return self.source.snapshot().race.session_generation

    def elapsed(self) -> float:
        return self.sim.time_ms / 1000

    def remaining(self) -> float:
        return 0.0

    def session_type(self) -> int:
        return 0

    def finish_type(self, as_lap: bool | None = None) -> int:
        return 0

    def in_race(self) -> bool:
        return False

    def private_qualifying(self) -> bool:
        return False

    def pit_open(self) -> bool:
        return False

    def pre_race(self) -> bool:
        return False

    def green_flag(self) -> bool:
        return False

    def blue_flag(self, index: int | None = None) -> bool:
        return False

    def yellow_flag(self) -> bool:
        return False

    def start_lights(self) -> int:
        return -1

    def track_temperature(self) -> float:
        return DATA.ABS_ZERO_CELSIUS

    def ambient_temperature(self) -> float:
        return DATA.ABS_ZERO_CELSIUS

    def raininess(self) -> float:
        return 0.0

    def wetness(self) -> float:
        return 0.0

    def weather_forecast(self) -> tuple[tuple[float, int, float, float], ...]:
        return ()

    def cloud_coverage(self) -> int:
        return 0

    def grip_level(self) -> float:
        return 0.0

    def track_time(self, scale: int = 1) -> float:
        return 0.0

    def time_scale(self) -> int:
        return 1

    def limits_points(self) -> float:
        return 0.0

    def cut_points(self, index: int | None = None) -> float:
        return 0.0

    def wind_direction(self) -> float:
        return 0.0

    def wind_speed(self) -> float:
        return 0.0


class Switch(_reader.Switch, DataAdapter):
    __slots__ = ()

    def tc_level(self, index: int | None = None) -> int:
        return 0

    def tc_cut_level(self, index: int | None = None) -> int:
        return 0

    def tc_slip_level(self, index: int | None = None) -> int:
        return 0

    def abs_level(self, index: int | None = None) -> int:
        return 0

    def motor_map_level(self, index: int | None = None) -> int:
        return 0

    def brake_migration_level(self, index: int | None = None) -> int:
        return 0

    def front_arb_level(self, index: int | None = None) -> int:
        return 0

    def rear_arb_level(self, index: int | None = None) -> int:
        return 0

    def wipers(self, index: int | None = None) -> int:
        return 0

    def headlights(self, index: int | None = None) -> int:
        return int(bool(self.gauge.show_lights & (1 << 1)))

    def ignition(self, index: int | None = None, stall_rpm: float = 100) -> int:
        return 0

    def speed_limiter(self, index: int | None = None) -> int:
        return int(bool(self.gauge.show_lights & (1 << 4)))

    def tc_active(self, index: int | None = None) -> bool:
        return bool(self.gauge.show_lights & (1 << 5))

    def abs_active(self, index: int | None = None) -> bool:
        return bool(self.gauge.show_lights & (1 << 10))

    def drs_status(self, index: int | None = None) -> int:
        return 0

    def auto_clutch(self) -> bool:
        return False


class Timing(_reader.Timing, DataAdapter):
    __slots__ = ()

    def elapsed(self, index: int | None = None) -> float:
        if index not in (None, 0):
            snapshot = self.source.snapshot()
            car = snapshot.opponents[index - 1] if 1 <= index <= len(snapshot.opponents) else EMPTY_CAR
            # MCI 没有游戏时间戳，使用到达时间投影到 OutSim 时钟，供原有插值使用。
            if snapshot.physics is not None and car.received:
                return snapshot.physics.time_ms / 1000 + car.received - snapshot.received
            return 0.0
        return self.sim.time_ms / 1000

    def is_last_valid(self, index: int | None = None) -> bool:
        return self.last_laptime(index) > 0

    def current_laptime(self, index: int | None = None) -> float:
        return self.source.snapshot().current_laptime if index in (None, 0) else 0.0

    def last_laptime(self, index: int | None = None) -> float:
        return self.source.snapshot().last_laptime if index in (None, 0) else 0.0

    def best_laptime(self, index: int | None = None) -> float:
        return self.source.snapshot().race.best_laptime if index in (None, 0) else 0.0

    def reference_laptime(self, index: int | None = None, laptime: float = 0) -> float:
        if 0 < laptime < DATA.MAX_SECONDS:
            return laptime
        return self.best_laptime(index) or DATA.MAX_SECONDS

    def estimated_laptime(self, index: int | None = None) -> float:
        return DATA.MAX_SECONDS

    def estimated_time_into(self, index: int | None = None) -> float:
        return 0.0

    def last_sector(self, index: int | None = None) -> float:
        return self.source.snapshot().race.last_sector if index in (None, 0) else 0.0


class Tyre(_reader.Tyre, DataAdapter):
    __slots__ = ()

    def compound_name(self, index: int | None = None) -> tuple[str, ...]:
        return ("",) * 4

    def compound_class(self, index: int | None = None) -> tuple[str, ...]:
        return ("",) * 4

    def surface_temperature_avg(self, index: int | None = None) -> tuple[float, ...]:
        return DATA.TYRE_AVERAGE_NA

    def surface_temperature_ico(self, index: int | None = None) -> tuple[float, ...]:
        return DATA.TYRE_ICO_NA

    def inner_temperature_avg(self, index: int | None = None) -> tuple[float, ...]:
        return DATA.TYRE_AVERAGE_NA

    def inner_temperature_ico(self, index: int | None = None) -> tuple[float, ...]:
        return DATA.TYRE_ICO_NA

    def pressure(self, index: int | None = None) -> tuple[float, ...]:
        return DATA.WHEELS_ZERO

    def load(self, index: int | None = None) -> tuple[float, ...]:
        return self.wheel_values("load_n")

    def wear(self, index: int | None = None) -> tuple[float, ...]:
        return DATA.WHEELS_NA

    def puncture(self, index: int | None = None, threshold: float = 0.01) -> tuple[bool, ...]:
        return DATA.WHEELS_FALSE

    def carcass_temperature(self, index: int | None = None) -> tuple[float, ...]:
        return DATA.TYRE_AVERAGE_NA

    def vertical_deflection(self, index: int | None = None) -> tuple[float, ...]:
        return DATA.WHEELS_ZERO

    def slip_angle(self, index: int | None = None) -> tuple[float, ...]:
        return tuple(math.atan(wheel.tan_slip_angle) for wheel in self.sim.wheels) if self.sim.wheels else DATA.WHEELS_ZERO


class Vehicle(_reader.Vehicle, DataAdapter):
    __slots__ = ()

    def incidents(self, index: int | None = None) -> int:
        return 0

    def is_player(self, index: int = 0) -> bool:
        return index == 0

    def is_driving(self) -> bool:
        return self.source.snapshot().physics is not None

    def player_index(self) -> int:
        return 0

    def slot_id(self, index: int | None = None) -> int:
        return self.source.snapshot().race.player_id if index in (None, 0) else self.opponent(index).player_id

    def driver_name(self, index: int | None = None) -> str:
        return self.source.config["driver_name"] if index in (None, 0) else self.opponent(index).driver_name

    def team_name(self, index: int | None = None) -> str:
        return ""

    def vehicle_model(self, index: int | None = None) -> str:
        return (self.gauge.car or "LFS") if index in (None, 0) else (self.opponent(index).car or "LFS")

    def class_name(self, index: int | None = None) -> str:
        return self.vehicle_model(index)

    def same_class(self, index: int | None = None) -> bool:
        return self.class_name(index) == self.class_name()

    def total_vehicles(self) -> int:
        snapshot = self.source.snapshot()
        return 1 + len(snapshot.opponents) if snapshot.physics is not None else 0

    def place(self, index: int | None = None) -> int:
        return 0

    def qualification(self, index: int | None = None) -> int:
        return 0

    def in_pits(self, index: int | None = None) -> bool:
        return self.source.snapshot().race.in_pits if index in (None, 0) else self.opponent(index).in_pits

    def in_garage(self, index: int | None = None) -> bool:
        return False

    def in_paddock(self, index: int | None = None) -> int:
        return int(self.in_pits(index))

    def number_pitstops(self, index: int | None = None) -> int:
        return 0

    def number_penalties(self, index: int | None = None) -> int:
        return 0

    def penalty_type(self, index: int | None = None) -> int:
        return 0

    def pit_request(self, index: int | None = None) -> bool:
        return False

    def pit_stop_time(self) -> float:
        return 0.0

    def repair_time(self) -> float:
        return 0.0

    def finish_state(self, index: int | None = None) -> int:
        return 0

    def orientation_yaw(self, index: int | None = None) -> float:
        return map_heading(self.sim.heading if index in (None, 0) else self.opponent(index).heading)

    def position_xyz(self, index: int | None = None) -> tuple[float, float, float]:
        return self.sim.position if index in (None, 0) else self.opponent(index).position

    def position_longitudinal(self, index: int | None = None) -> float:
        return self.position_xyz(index)[1]

    def position_lateral(self, index: int | None = None) -> float:
        # 绘图直接使用 (Y, X) 作为屏幕 (x, y)，屏幕 y 向下，不再额外取反。
        return self.position_xyz(index)[0]

    def position_vertical(self, index: int | None = None) -> float:
        return self.position_xyz(index)[2]

    def acceleration_lateral(self, index: int | None = None) -> float:
        return self.sim.acceleration[0]

    def acceleration_longitudinal(self, index: int | None = None) -> float:
        return -self.sim.acceleration[1]

    def acceleration_vertical(self, index: int | None = None) -> float:
        return self.sim.acceleration[2]

    def velocity_lateral(self, index: int | None = None) -> float:
        return self.local_velocity()[0]

    def velocity_longitudinal(self, index: int | None = None) -> float:
        return self.local_velocity()[1]

    def velocity_vertical(self, index: int | None = None) -> float:
        return self.local_velocity()[2]

    def speed(self, index: int | None = None) -> float:
        if index not in (None, 0):
            return self.opponent(index).speed
        return math.sqrt(sum(value * value for value in self.sim.velocity))

    def downforce_front(self, index: int | None = None) -> float:
        return 0.0

    def downforce_rear(self, index: int | None = None) -> float:
        return 0.0

    def damage_severity(self, index: int | None = None) -> tuple[float, ...]:
        return (0.0,) * 8

    def aero_damage(self, index: int | None = None) -> float:
        return -1.0

    def integrity(self, index: int | None = None) -> float:
        return 0.0

    def is_detached(self, index: int | None = None) -> bool:
        return False

    def impact_time(self, index: int | None = None) -> float:
        return 0.0

    def impact_position(self, index: int | None = None) -> tuple[float, float]:
        return 0.0, 0.0

    def setup(self) -> tuple[str, ...]:
        return ()


class Wheel(_reader.Wheel, DataAdapter):
    __slots__ = ()

    def track_front(self, index: int | None = None) -> float:
        return 0.0

    def track_rear(self, index: int | None = None) -> float:
        return 0.0

    def wheelbase(self, index: int | None = None) -> float:
        return 0.0

    def camber(self, index: int | None = None) -> tuple[float, ...]:
        return DATA.WHEELS_ZERO

    def toe(self, index: int | None = None) -> tuple[float, ...]:
        return DATA.WHEELS_ZERO

    def rotation(self, index: int | None = None) -> tuple[float, ...]:
        return self.wheel_values("rotation_rad_s", -1)

    def ride_height(self, index: int | None = None) -> tuple[float, ...]:
        return DATA.WHEELS_ZERO

    def third_spring_deflection(self, index: int | None = None) -> tuple[float, ...]:
        return DATA.WHEELS_ZERO

    def suspension_deflection(self, index: int | None = None) -> tuple[float, ...]:
        return self.wheel_values("suspension_m", 1000)

    def suspension_force(self, index: int | None = None) -> tuple[float, ...]:
        return DATA.WHEELS_ZERO

    def suspension_damage(self, index: int | None = None) -> tuple[float, ...]:
        return DATA.WHEELS_ZERO

    def position_vertical(self, index: int | None = None) -> tuple[float, ...]:
        return DATA.WHEELS_ZERO

    def is_detached(self, index: int | None = None) -> tuple[bool, ...]:
        return DATA.WHEELS_FALSE

    def offroad(self, index: int | None = None) -> int:
        return 0
