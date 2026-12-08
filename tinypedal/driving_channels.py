# SPDX-License-Identifier: GPL-3.0-or-later
"""驾驶分析的扩展通道；保留旧字段单位，能力未知时不生成兼容零值。"""

from __future__ import annotations

import math

from .constant import API

WHEELS = ("fl", "fr", "rl", "rr")
RF_GAMES = (API.NAME_RF2, API.NAME_LMU, API.NAME_LMULEGACY)

EXTRA_CHANNELS = {
    "track_length_m": ("m", "赛道长度；人工配置与游戏来源见元数据"),
    "sector_index": ("index", "当前计时区段，从 0 开始"),
    "last_lap_valid": ("bool", "上一圈官方有效性，不代表当前圈"),
    "in_pits": ("bool", "车辆在维修区"),
    "in_garage": ("bool", "车辆在车库"),
    "yellow_flag": ("bool", "赛道黄旗"),
    "blue_flag": ("bool", "本车蓝旗"),
    "penalty_count": ("count", "处罚计数"),
    "offroad_wheels": ("count", "离开赛道路面的车轮数量"),
    "impact_time_s": ("s", "游戏最后碰撞时间，非本机接收时间"),
    "throttle_processed": ("fraction", "游戏处理后的油门"),
    "brake_processed": ("fraction", "游戏处理后的刹车"),
    "clutch_processed": ("fraction", "游戏处理后的离合，保持适配器语义"),
    "steering_range_deg": ("deg", "方向盘总转角；可能来自人工配置"),
    "tc_level": ("level", "TC 设置档位"),
    "tc_cut_level": ("level", "TC 切断档位"),
    "tc_slip_level": ("level", "TC 滑移档位"),
    "abs_level": ("level", "ABS 设置档位"),
    "tc_active": ("bool", "TC 正在介入"),
    "abs_active": ("bool", "ABS 正在介入"),
    "engine_map": ("level", "发动机映射档位，非物理扭矩"),
    "brake_migration_level": ("level", "制动迁移档位"),
    "front_arb_level": ("level", "前防倾杆档位"),
    "rear_arb_level": ("level", "后防倾杆档位"),
    "pit_limiter_active": ("bool", "维修区限速器状态"),
    "drs_status": ("enum", "0 不可用，1 可用，2 允许，3 已激活"),
    "auto_clutch": ("bool", "自动离合辅助"),
    "engine_torque_nm": ("N*m", "实际发动机扭矩"),
    "turbo_pressure_pa": ("Pa", "增压压力，保持游戏绝对/相对压力语义"),
    "oil_pressure_pa": ("Pa", "机油压力"),
    "exhaust_temperature_c": ("degC", "排气温度"),
    "battery_charge": ("fraction", "电池剩余电量"),
    "motor_state": ("enum", "0 不可用，1 关闭，2 放电，3 回收"),
    "motor_rpm": ("rpm", "电机转速"),
    "motor_torque_nm": ("N*m", "电机扭矩"),
    "motor_temperature_c": ("degC", "电机温度"),
    "motor_water_temperature_c": ("degC", "电机冷却水温"),
    "regen_kw": ("kW", "游戏回收功率设置"),
    "virtual_energy": ("fraction", "剩余虚拟能量"),
    "air_temperature_c": ("degC", "环境气温"),
    "track_temperature_c": ("degC", "赛道温度"),
    "raininess": ("fraction", "降雨，可能由游戏枚举映射"),
    "wetness": ("fraction", "湿滑程度，可能由游戏枚举映射"),
    "grip_level": ("fraction", "游戏抓地等级映射，不是摩擦系数"),
    "wind_speed_m_s": ("m/s", "风速"),
    "wind_direction_deg": ("deg", "适配器风向"),
    "session_remaining_s": ("s", "场次剩余时间"),
    "downforce_front_n": ("N", "前轴下压力"),
    "downforce_rear_n": ("N", "后轴下压力"),
    "aero_damage": ("fraction", "空气动力损伤，来自游戏辅助接口"),
    "velocity_lateral_m_s": ("m/s", "适配器横向速度；坐标语义见元数据"),
    "velocity_longitudinal_m_s": ("m/s", "适配器纵向速度；坐标语义见元数据"),
    "velocity_vertical_m_s": ("m/s", "适配器垂直速度"),
    "path_lateral_m": ("m", "LMU 相对很近似的中心路径的横向位置，不是相对 AI 路径"),
    "track_edge_m": ("m", "LMU 车辆所在侧边缘相对近似中心路径的有符号偏移，不是车到边缘距离"),
    "track_edge_clearance_m": ("m", "LMU 车中心到本侧近似边缘的余量；负值表示车中心越过该边缘，不代表官方违规"),
}

for _wheel in WHEELS:
    for _name, _unit, _description in (
        ("brake_pressure", "fraction", "归一化制动压力，不是 Pa"),
        ("brake_thickness", "mm", "刹车片剩余厚度"),
        ("tyre_remaining", "fraction", "轮胎剩余比例，1 为新胎"),
        ("carcass_temperature", "c", "胎体温度"),
        ("ride_height", "mm", "动态离地高度"),
        ("camber", "rad", "动态车轮外倾角"),
        ("toe", "rad", "车轮束角，保持适配器语义"),
        ("suspension_force", "n", "悬架力"),
        ("suspension_damage", "fraction", "悬架损伤"),
        ("tyre_deflection", "mm", "轮胎垂直变形"),
        ("wheel_detached", "bool", "车轮脱落"),
    ):
        EXTRA_CHANNELS[f"{_name}_{_wheel}_{_unit}"] = (
            {"c": "degC", "n": "N"}.get(_unit, _unit), _description)
    for _layer in ("surface", "inner"):
        for _part in ("inner", "center", "outer"):
            EXTRA_CHANNELS[f"{_layer}_temperature_{_wheel}_{_part}_c"] = (
                "degC", f"{_layer} 轮胎温度 {_part}，不由平均温度复制")


def clean_number(value, name=""):
    if not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    if "temperature" in name and value <= -273.15:
        return None
    if name.endswith("_level") or name == "engine_map":
        return value if value >= 0 else None
    if name in ("aero_damage", "grip_level") or name.startswith(("brake_thickness_", "tyre_remaining_", "suspension_damage_")):
        return value if value >= 0 else None
    return value


def sample_shared_extra(read, game):
    """只采集已经核对实现的共享接口；LFS 在原子快照中单独提供。"""
    if game == API.NAME_LFS:
        return {}
    values = {
        "track_length_m": read.lap.track_length(),
        "sector_index": read.lap.sector_index(),
        "last_lap_valid": read.timing.is_last_valid(),
        "in_pits": read.vehicle.in_pits(), "in_garage": read.vehicle.in_garage(),
        "yellow_flag": read.session.yellow_flag(), "blue_flag": read.session.blue_flag(),
        "penalty_count": read.vehicle.number_penalties(),
        "throttle_processed": read.inputs.throttle(), "brake_processed": read.inputs.brake(),
        "clutch_processed": read.inputs.clutch(), "steering_range_deg": read.inputs.steering_range(),
        "pit_limiter_active": read.switch.speed_limiter(),
        "air_temperature_c": read.session.ambient_temperature(),
        "track_temperature_c": read.session.track_temperature(),
        "raininess": read.session.raininess(), "wetness": read.session.wetness(),
        "grip_level": read.session.grip_level(), "wind_speed_m_s": read.session.wind_speed(),
        "wind_direction_deg": read.session.wind_direction(),
        "session_remaining_s": read.session.remaining(),
        "velocity_lateral_m_s": read.vehicle.velocity_lateral(),
        "velocity_longitudinal_m_s": read.vehicle.velocity_longitudinal(),
        "velocity_vertical_m_s": read.vehicle.velocity_vertical(),
    }
    wheel_groups = [
        ("brake_pressure", "fraction", read.brake.pressure()),
        ("brake_thickness", "mm", read.brake.wear()),
        ("carcass_temperature", "c", read.tyre.carcass_temperature()),
        ("suspension_damage", "fraction", read.wheel.suspension_damage()),
    ]
    if game in RF_GAMES:
        # 这几个共享读取方法仅用于 HUD 占位，不能记录成真实无风/零抓地。
        values["wind_speed_m_s"] = None
        values["wind_direction_deg"] = None
        if game != API.NAME_LMU:
            values["grip_level"] = None
        values.update({
            "engine_torque_nm": read.engine.torque(), "turbo_pressure_pa": read.engine.turbo(),
            "impact_time_s": read.vehicle.impact_time(), "offroad_wheels": read.wheel.offroad(),
            "drs_status": read.switch.drs_status(),
            "downforce_front_n": read.vehicle.downforce_front(),
            "downforce_rear_n": read.vehicle.downforce_rear(),
            "aero_damage": read.vehicle.aero_damage(), "motor_state": read.emotor.state(),
        })
        if values["motor_state"]:
            values.update({
                "battery_charge": read.emotor.battery_charge(), "motor_rpm": read.emotor.rpm(),
                "motor_torque_nm": read.emotor.torque(),
                "motor_temperature_c": read.emotor.motor_temperature(),
                "motor_water_temperature_c": read.emotor.water_temperature(),
            })
        wheel_groups.extend((
            ("tyre_remaining", "fraction", read.tyre.wear()),
            ("ride_height", "mm", read.wheel.ride_height()),
            ("camber", "rad", read.wheel.camber()), ("toe", "rad", read.wheel.toe()),
            ("suspension_force", "n", read.wheel.suspension_force()),
            ("tyre_deflection", "mm", read.tyre.vertical_deflection()),
            ("wheel_detached", "bool", read.wheel.is_detached()),
        ))
        for layer, temperatures in (("surface", read.tyre.surface_temperature_ico()),
                                    ("inner", read.tyre.inner_temperature_ico())):
            for wheel_index, wheel in enumerate(WHEELS):
                for part_index, part in enumerate(("inner", "center", "outer")):
                    values[f"{layer}_temperature_{wheel}_{part}_c"] = temperatures[wheel_index * 3 + part_index]
    if game in (API.NAME_ACC, API.NAME_LMU):
        values.update({
            "tc_level": read.switch.tc_level(), "tc_cut_level": read.switch.tc_cut_level(),
            "abs_level": read.switch.abs_level(), "tc_active": read.switch.tc_active(),
            "abs_active": read.switch.abs_active(), "engine_map": read.switch.motor_map_level(),
        })
    if game in (API.NAME_RF2, API.NAME_LMULEGACY, API.NAME_ACC):
        values["auto_clutch"] = read.switch.auto_clutch()
    if game == API.NAME_LMU:
        lateral, edge = (clean_number(value) for value in read.vehicle.track_position())
        values.update({
            "path_lateral_m": lateral, "track_edge_m": edge,
            "track_edge_clearance_m": abs(edge) - abs(lateral)
            if lateral is not None and edge is not None and edge != 0 else None,
            "tc_slip_level": read.switch.tc_slip_level(),
            "brake_migration_level": read.switch.brake_migration_level(),
            "front_arb_level": read.switch.front_arb_level(),
            "rear_arb_level": read.switch.rear_arb_level(),
            "virtual_energy": read.engine.virtual_energy(), "regen_kw": read.emotor.regeneration_level(),
        })
    if game == API.NAME_ACC:
        values["exhaust_temperature_c"] = read.engine.exhaust_temperature()
    for name, unit, samples in wheel_groups:
        for wheel, value in zip(WHEELS, samples):
            values[f"{name}_{wheel}_{unit}"] = value
    return {key: clean_number(value, key) for key, value in values.items()}


def session_context(read, game):
    """慢变信息单独保存；用户补充条件不混入游戏测量。"""
    return {
        "track_length_m": clean_number(read.lap.track_length()),
        "tyre_compounds": list(read.tyre.compound_name()) if game != API.NAME_LFS else None,
        "brake_compounds": list(read.brake.compound_name()) if game != API.NAME_LFS else None,
        "setup_lines": list(read.vehicle.setup()) if game in RF_GAMES else None,
        "session_identifier": list(read.session.identifier()) if game != API.NAME_LFS else None,
        "game_build": None, "physics_version": None, "bop": None,
        "source": "adapter", "setup_verified_loaded": False,
    }


def channel_definitions(channels, game):
    """机器可读字段说明；来源质量与缺失状态和数值分别保存。"""
    definitions = {}
    lfs_only = ("raw_", "outsim_", "outgauge_", "indexed_", "handbrake", "steering_torque_",
                "max_torque_", "air_temperature_fl_", "air_temperature_fr_", "air_temperature_rl_",
                "air_temperature_rr_", "slip_ratio_", "slip_fraction_", "touching_", "steer_", "force_", "lean_")
    for name, (unit, description) in channels.items():
        capability = "conditional"
        source = "adapter"
        quality = "adapter_value"
        if name in ("path_lateral_m", "track_edge_m", "track_edge_clearance_m"):
            capability = "conditional" if game == API.NAME_LMU else "unsupported"
            source = "LMU scoring mPathLateral/mTrackEdge"
            quality = "derived_from_approximate_path" if name == "track_edge_clearance_m" else "approximate_path"
        if game != API.NAME_LFS and name.startswith(lfs_only):
            capability = "unsupported"
        if game == API.NAME_LFS:
            shared = {"track_length_m", "sector_index", "in_pits", "steering_range_deg", "turbo_pressure_pa", "oil_pressure_pa"}
            if name in EXTRA_CHANNELS and name not in shared:
                capability = "unsupported"
            if name.startswith(("pressure_", "surface_temperature_", "brake_temperature_")) or name == "brake_bias_front":
                capability = "unsupported"
            source = "LFS OutSim/OutGauge/InSim"
            if name in ("fuel_l", "steering_range_deg"):
                quality = "manual_calibration"
            if name in ("lap_time_s", "lap_progress", "track_length_m"):
                quality = "derived_or_manual"
        if game == API.NAME_ACC:
            if name.startswith(("load_", "ride_height_", "camber_", "tyre_remaining_", "tyre_deflection_",
                                "suspension_force_", "wheel_detached_", "surface_temperature_fl_",
                                "surface_temperature_fr_", "surface_temperature_rl_", "surface_temperature_rr_",
                                "inner_temperature_", "motor_", "downforce_")):
                capability = "unsupported"
            if name in ("oil_temperature_c", "fuel_fraction", "engine_torque_nm", "turbo_pressure_pa", "battery_charge",
                        "regen_kw", "virtual_energy", "drs_status", "offroad_wheels", "impact_time_s", "aero_damage",
                        "tc_slip_level", "brake_migration_level", "front_arb_level", "rear_arb_level", "oil_pressure_pa"):
                capability = "unsupported"
            if name in ("throttle_processed", "brake_processed", "steering_range_deg", "grip_level", "wetness", "raininess"):
                quality = "derived"
        if game in RF_GAMES:
            if name in ("wind_speed_m_s", "wind_direction_deg", "exhaust_temperature_c", "oil_pressure_pa"):
                capability = "unsupported"
            if game != API.NAME_LMU and name in ("tc_level", "tc_cut_level", "tc_slip_level", "abs_level", "tc_active",
                                                "abs_active", "engine_map", "brake_migration_level", "front_arb_level",
                                                "rear_arb_level", "regen_kw", "virtual_energy", "grip_level"):
                capability = "unsupported"
            if game == API.NAME_LMU and name == "auto_clutch":
                capability = "unsupported"
            if name.startswith("slip_angle_"):
                quality = "derived"
        definitions[name] = {"unit": unit, "description": description,
                             "dtype": "bool" if unit == "bool" else "number",
                             "capability": capability, "source": source, "quality": quality,
                             "missing_value": None}
    return definitions
