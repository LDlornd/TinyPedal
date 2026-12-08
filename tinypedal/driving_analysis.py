# SPDX-License-Identifier: GPL-3.0-or-later
"""可追溯的圈切分、距离对齐和分段指标；不依赖 GUI 或远程模型。"""

from __future__ import annotations

import bisect
import math
import statistics
from dataclasses import asdict, dataclass, field

from .driving_data import Recording, parse_setup, write_lap_bundle
from .driving_recording import utc_now

ANALYSIS_VERSION = 1


@dataclass
class Lap:
    number: int
    start: int
    end: int
    duration: float | None
    complete: bool
    official_valid: bool | None
    reasons: list[str] = field(default_factory=list)
    timing_source: str = "source_clock"

    @property
    def eligible(self):
        return self.complete and not self.reasons and self.official_valid is not False and bool(self.duration)

    @property
    def status(self):
        if self.reasons:
            return " / ".join(self.reasons)
        if not self.complete:
            return "不完整"
        return "有效" if self.official_valid else "完整 · 官方有效性未知"


def distance_channel(recording):
    return "indexed_distance_m" if "indexed_distance_m" in recording.columns else "lap_distance_m"


def split_laps(recording: Recording) -> list[Lap]:
    distance = distance_channel(recording)
    boundaries = [0]
    for index in range(1, recording.count):
        previous = recording.value("lap_segment", index - 1)
        current = recording.value("lap_segment", index)
        before, after = recording.value(distance, index - 1), recording.value(distance, index)
        # 圈数包可能晚于物理过线；有距离尺时不能因此再切出一个短圈。
        has_distance = before is not None and after is not None
        if (recording.value("break_before", index) == 1
                or (has_distance and before - after > 100)
                or (not has_distance and current != previous)):
            boundaries.append(index)
    boundaries.append(recording.count)
    laps = []
    for position, (start, end) in enumerate(zip(boundaries, boundaries[1:])):
        if end - start < 2:
            continue
        first_distance, last_distance = recording.value(distance, start), recording.value(distance, end - 1)
        length = recording.value("track_length_m", start)
        if not length:
            length = recording.metadata.get("initial_conditions", {}).get("track_length_m")
        if not length:
            length = recording.metadata.get("manual_lfs_settings", {}).get("track_length")
        length = length if isinstance(length, (float, int)) and length > 0 else None
        near_start = first_distance is not None and first_distance < (length * .03 if length else 60)
        near_end = last_distance is not None and (last_distance > length * .95 if length else last_distance > 200)
        start_crossing = start > 0 and recording.value("break_before", start) != 1
        end_crossing = end < recording.count and recording.value("break_before", end) != 1
        complete = bool(near_start and near_end and start_crossing and end_crossing)
        reasons = []
        if not complete:
            reasons.append("不完整/中断")
        start_time, end_time = recording.value("source_time_s", start), recording.value("source_time_s", end - 1)
        duration = end_time - start_time if start_time is not None and end_time is not None else None
        if duration is not None and duration <= 0:
            duration = None
        official_valid, timing_source = None, "source_clock"
        if complete:
            next_time = recording.value("source_time_s", end)
            if next_time is not None and start_time is not None:
                duration = next_time - start_time
            # 圈时包可能略晚于过线，最多等新圈一秒，避免关联更后面的圈。
            for offset in range(end, min(recording.count, end + 100)):
                stamp = recording.value("source_time_s", offset)
                if stamp is None or next_time is None or stamp - next_time > 1:
                    break
                previous_lap_time = recording.value("last_lap_time_s", offset)
                valid = recording.value("last_lap_valid", offset)
                if valid is not None:
                    official_valid = bool(valid)
                if previous_lap_time and duration and abs(abs(previous_lap_time) - duration) < max(.5, duration * .01):
                    duration = abs(previous_lap_time)
                    timing_source = "game_last_lap"
                    official_valid = bool(valid) if valid is not None else None
                    if previous_lap_time < 0:
                        official_valid = False
        if official_valid is False:
            reasons.append("官方无效")
        if any(recording.value("in_pits", index) == 1 or recording.value("in_garage", index) == 1
               for index in range(start, end)):
            reasons.append("进出站")
        backwards, gap, impact, teleport = False, False, False, False
        for index in range(start + 1, end):
            d0, d1 = recording.value(distance, index - 1), recording.value(distance, index)
            t0, t1 = recording.value("source_time_s", index - 1), recording.value("source_time_s", index)
            backwards |= d0 is not None and d1 is not None and d1 < d0 - 2
            gap |= t0 is None or t1 is None or not 0 < t1 - t0 <= .25
            speed = recording.value("speed_m_s", index)
            if d0 is not None and d1 is not None and t0 is not None and t1 is not None and speed is not None:
                teleport |= d1 - d0 > max(50, abs(speed) * max(0, t1 - t0) * 3 + 10)
            hit0, hit1 = recording.value("impact_time_s", index - 1), recording.value("impact_time_s", index)
            impact |= hit0 is not None and hit1 is not None and hit1 > hit0
        if backwards:
            reasons.append("距离倒退")
        if gap:
            reasons.append("采样缺口")
        if impact:
            reasons.append("碰撞")
        if teleport:
            reasons.append("位置跳变")
        completed = recording.value("lap_completed", start)
        laps.append(Lap(int(completed) + 1 if completed is not None else position + 1,
                        start, end, duration, complete, official_valid, reasons, timing_source))
    return laps


def best_lap(laps):
    candidates = [lap for lap in laps if lap.eligible]
    return min(candidates, key=lambda lap: lap.duration) if candidates else None


def values_in_lap(recording, lap, channel):
    column = recording.columns.get(channel)
    return [value for value in column[lap.start:lap.end] if math.isfinite(value)] if column is not None else []


def channel_stats(recording, lap, channel):
    values = values_in_lap(recording, lap, channel)
    return {"count": len(values), "min": min(values), "max": max(values),
            "mean": statistics.fmean(values)} if values else None


def conditions_for_lap(recording, lap):
    result = recording.metadata.get("initial_conditions", {}).copy()
    elapsed = recording.value("elapsed_s", lap.start)
    if elapsed is not None:
        for change in recording.conditions:
            when = change.get("elapsed_s")
            context = change.get("context")
            if isinstance(when, (int, float)) and when <= elapsed and isinstance(context, dict):
                result.update(context)
    return result


def setup_for_lap(recording, lap):
    if recording.metadata.get("setup_file"):
        return recording.setup_parameters
    lines = conditions_for_lap(recording, lap).get("setup_lines")
    if isinstance(lines, list) and all(isinstance(line, str) for line in lines):
        return parse_setup("\n".join(lines).encode("utf-8"), ".svm")
    return recording.setup_parameters


def export_lap(recording: Recording, lap: Lap, filename: str) -> str:
    """导出所选圈及分析所用的状态、条件和调教快照，不重新切圈或重采样。"""
    metadata = recording.metadata
    details = {
        "export_format": "tinypedal_single_lap_csv", "export_version": 1,
        "exported_utc": utc_now(),
        **{key: metadata.get(key) for key in (
            "session_name", "driving_session_id", "game", "track", "vehicle", "stint_number")},
        "lap": asdict(lap), "lap_status": lap.status,
        "source_recording_folder": recording.path,
        "source_samples_sha256": recording.samples_sha256,
        "source_sample_start_inclusive": lap.start, "source_sample_end_exclusive": lap.end,
        "source_time_start_s": recording.value("source_time_s", lap.start),
        "source_time_last_sample_s": recording.value("source_time_s", lap.end - 1),
        "data_handling": "Original CSV header and sample bytes preserved; no resampling, interpolation, "
                         "smoothing, renumbering or timestamp normalization.",
        "fields": metadata.get("fields", {}),
        "conditions_at_lap_start": conditions_for_lap(recording, lap),
        "setup_parameters_at_lap_start": setup_for_lap(recording, lap),
        "source_metadata": metadata, "source_warnings": recording.warnings,
        "source_conditions": recording.conditions, "source_events": recording.events,
    }
    return write_lap_bundle(recording, lap.start, lap.end, details, filename)


def comparison_conditions(current, reference, current_lap=None, reference_lap=None):
    blockers, warnings = [], []
    current_context = conditions_for_lap(current, current_lap) if current_lap else current.metadata.get("initial_conditions", {})
    reference_context = conditions_for_lap(reference, reference_lap) if reference_lap else reference.metadata.get("initial_conditions", {})
    for key, label in (("game", "游戏"), ("track", "赛道/布局"), ("vehicle", "车型")):
        a, b = current.metadata.get(key), reference.metadata.get(key)
        if not a or not b or a != b:
            blockers.append(f"{label}不同或未知：{a or '未知'} / {b or '未知'}")
    for key, label in (("game_build", "游戏版本"), ("physics_version", "物理版本"), ("bop", "BoP")):
        a = current_context.get(key)
        b = reference_context.get(key)
        if a is None or b is None:
            warnings.append(f"{label}未知")
        elif a != b:
            warnings.append(f"{label}不同")
    for key, label in (("tyre_compounds", "胎种"),):
        a = current_context.get(key)
        b = reference_context.get(key)
        if not a or not b or not all(a) or not all(b):
            warnings.append(f"{label}未知")
        elif a != b:
            warnings.append(f"{label}不同")
    a_setup, b_setup = current.metadata.get("setup_file"), reference.metadata.get("setup_file")
    if not a_setup or not b_setup:
        warnings.append("调教一致性未确认")
    elif a_setup.get("sha256") != b_setup.get("sha256"):
        warnings.append("调教文件不同")
    if current_lap and reference_lap:
        for channel, label, tolerance in (("fuel_l", "载油量", 5), ("track_temperature_c", "赛道温度", 3),
                                           ("wetness", "湿滑程度", .05)):
            a = channel_stats(current, current_lap, channel)
            b = channel_stats(reference, reference_lap, channel)
            if not a or not b:
                warnings.append(f"{label}未知")
            elif abs(a["mean"] - b["mean"]) > tolerance:
                warnings.append(f"{label}存在差异（{a['mean']:.2f} / {b['mean']:.2f}）")
        if current_lap.official_valid is None or reference_lap.official_valid is None:
            warnings.append("圈的官方有效性未完全确认")
    warnings.append("交通、轮胎寿命及驾驶辅助条件需要核对")
    return blockers, warnings


def lap_trace(recording, lap, channel, scale=1.0):
    """返回距离与数值；空值和时间缺口切断线段，不跨缺口补值。"""
    result = []
    distance = distance_channel(recording)
    first_time = recording.value("source_time_s", lap.start)
    previous_time = previous_distance = None
    for index in range(lap.start, lap.end):
        x = recording.value(distance, index)
        stamp = recording.value("source_time_s", index)
        y = (stamp - first_time if stamp is not None and first_time is not None else None
             ) if channel == "lap_elapsed_s" else recording.value(channel, index)
        if (x is None or y is None or stamp is None or
                (previous_time is not None and not 0 < stamp - previous_time <= .25) or
                (previous_distance is not None and x < previous_distance)):
            result.append(None)
        if x is not None and y is not None and stamp is not None:
            result.append((x, y * scale))
        previous_time, previous_distance = stamp, x
    return result


def interpolate_trace(trace, positions):
    """按连续段线性插值，不外推，不连接断流两端。"""
    segments, segment = [], []
    for point in trace + [None]:
        if point is None:
            if len(segment) > 1:
                segments.append(segment)
            segment = []
        elif not segment or point[0] > segment[-1][0]:
            segment.append(point)
    result = [None] * len(positions)
    for segment in segments:
        xs = [point[0] for point in segment]
        for index, position in enumerate(positions):
            if result[index] is not None or not xs[0] <= position <= xs[-1]:
                continue
            offset = bisect.bisect_left(xs, position)
            if offset == 0:
                result[index] = segment[0][1]
            else:
                x0, y0 = segment[offset - 1]
                x1, y1 = segment[offset]
                result[index] = y0 + (y1 - y0) * (position - x0) / (x1 - x0)
    return result


def delta_trace(current, current_lap, reference, reference_lap):
    points = [point[0] for point in lap_trace(current, current_lap, "speed_m_s") if point]
    if not points:
        return []
    step = max(2.0, (max(points) - min(points)) / 2000)
    positions = [min(points) + index * step for index in range(int((max(points) - min(points)) / step) + 1)]
    a = interpolate_trace(lap_trace(current, current_lap, "lap_elapsed_s"), positions)
    b = interpolate_trace(lap_trace(reference, reference_lap, "lap_elapsed_s"), positions)
    origin = next((va - vb for va, vb in zip(a, b) if va is not None and vb is not None), None)
    return [(x, va - vb - origin) if va is not None and vb is not None and origin is not None else None
            for x, va, vb in zip(positions, a, b)]


def comparison_sections(reference, lap, low, high):
    """用参考圈轨迹的转向变化估计弯段；无位置数据时使用固定距离区间。"""
    positions = [low + index * 10 for index in range(int((high - low) / 10) + 1)]
    xs = interpolate_trace(lap_trace(reference, lap, "map_x_m"), positions)
    ys = interpolate_trace(lap_trace(reference, lap, "map_y_m"), positions)
    groups, group = [], []
    previous_sign = None
    for index in range(2, len(positions) - 2):
        samples = [(xs[offset], ys[offset]) for offset in (index - 2, index, index + 2)]
        if any(x is None or y is None for x, y in samples):
            angle = 0
        else:
            (x0, y0), (x1, y1), (x2, y2) = samples
            ax, ay, bx, by = x1 - x0, y1 - y0, x2 - x1, y2 - y1
            angle = math.atan2(ax * by - ay * bx, ax * bx + ay * by) if math.hypot(ax, ay) > 2 and math.hypot(bx, by) > 2 else 0
        active, sign = abs(angle) > .10, angle > 0
        if group and (not active or sign != previous_sign):
            if len(group) >= 2:
                groups.append((group[0], group[-1]))
            group = []
        if active:
            group.append(positions[index])
            previous_sign = sign
    if len(group) >= 2:
        groups.append((group[0], group[-1]))
    if 2 <= len(groups) <= 40:
        boundaries = [low] + [(left[1] + right[0]) / 2 for left, right in zip(groups, groups[1:])] + [high]
        return boundaries, "reference_path_curvature", "自动弯段（含连接直道，编号不是官方弯号）"
    boundaries = [low] + [float(x) for x in range(int(low // 200 + 1) * 200, int(high), 200)] + [high]
    return boundaries, "distance_200m", "200 m 距离区间（轨迹不足以可靠分弯）"


def segment_metrics(recording, lap, start_m, end_m):
    distance = distance_channel(recording)
    selected = [index for index in range(lap.start, lap.end)
                if recording.value(distance, index) is not None
                and start_m <= recording.value(distance, index) <= end_m]
    if len(selected) < 2:
        return {}
    result = {"sample_count": len(selected)}
    for channel in ("speed_m_s", "brake_raw", "throttle_raw", "steering", "tc_active", "abs_active"):
        pairs = [(recording.value(distance, index), recording.value(channel, index)) for index in selected
                 if recording.value(channel, index) is not None]
        if not pairs:
            continue
        values = [pair[1] for pair in pairs]
        result[channel] = {"min": min(values), "max": max(values), "mean": statistics.fmean(values)}
        if channel == "brake_raw":
            result["braking_start_m"] = next((x for x, y in pairs if y > .05), None)
        if channel == "throttle_raw":
            result["full_throttle_fraction"] = sum(y >= .95 for y in values) / len(values)
    speeds = [(recording.value(distance, index), recording.value("speed_m_s", index)) for index in selected
              if recording.value("speed_m_s", index) is not None]
    if speeds:
        result["minimum_speed_m_s"] = min(y for _, y in speeds)
        result["exit_speed_m_s"] = speeds[-1][1]
    return result


def analyse_comparison(current, lap, reference=None, ref_lap=None):
    """定位可复核的分段损失，不将自动弯段编号当作官方弯号。"""
    result = {"analysis_version": ANALYSIS_VERSION, "lap": lap.number,
              "lap_time_s": lap.duration, "lap_status": lap.status,
              "segments": [], "conditions": [], "blockers": [],
              "observations": [], "setup_advice": []}
    if not reference or not ref_lap:
        result["observations"].append("选择一条完整参考圈后，显示距离对齐和分段差异。")
        return result
    blockers, warnings = comparison_conditions(current, reference, lap, ref_lap)
    result.update(reference_lap=ref_lap.number, reference_time_s=ref_lap.duration,
                  conditions=warnings, blockers=blockers)
    if blockers:
        result["observations"].append("参考记录的游戏、车辆或赛道不匹配，未计算建议。")
        return result
    delta = delta_trace(current, lap, reference, ref_lap)
    result["delta"] = delta
    available = [point for point in delta if point]
    if not available:
        result["observations"].append("两圈没有可连续对齐的距离范围。")
        return result
    if not lap.eligible or not ref_lap.eligible:
        result["observations"].append("当前圈或参考圈包含不完整/异常片段，仅展示曲线，不生成训练结论。")
        return result
    low, high = available[0][0], available[-1][0]
    boundaries, method, description = comparison_sections(reference, ref_lap, low, high)
    result.update(segmentation_method=method, segmentation_description=description)
    times = interpolate_trace(delta, boundaries)
    for index, (start, end) in enumerate(zip(boundaries, boundaries[1:])):
        if times[index] is None or times[index + 1] is None:
            continue
        current_metrics = segment_metrics(current, lap, start, end)
        reference_metrics = segment_metrics(reference, ref_lap, start, end)
        result["segments"].append({"label": f"C{index + 1}" if method == "reference_path_curvature" else f"S{index + 1}",
                                   "start_m": start, "end_m": end,
                                   "loss_s": times[index + 1] - times[index],
                                   "current": current_metrics, "reference": reference_metrics})
    worst = sorted(result["segments"], key=lambda item: item["loss_s"], reverse=True)[:3]
    for section in worst:
        if section["loss_s"] <= .02:
            continue
        text = f"{section['start_m']:.0f}–{section['end_m']:.0f} m 多用 {section['loss_s']:.3f} s。"
        a, b = section["current"], section["reference"]
        if "exit_speed_m_s" in a and "exit_speed_m_s" in b:
            text += f"区间末速差 {(a['exit_speed_m_s'] - b['exit_speed_m_s']) * 3.6:+.1f} km/h。"
        text += "先查看此前的制动、走线与给油过程，再决定练习动作。"
        result["observations"].append(text)
    if not result["observations"]:
        result["observations"].append("未发现超过 0.02 s 的区间损失；这不是车辆已达到极限的证据。")
    pressures = [channel_stats(current, lap, f"pressure_{wheel}_kpa") for wheel in ("fl", "fr", "rl", "rr")]
    result["setup_advice"].append("先保持调教不变复现驾驶差异；需要相近条件的多圈 A/B 对照才能判断调整效果。")
    if not all(pressures):
        result["setup_advice"].append("四轮胎压不完整，无法据此建议具体胎压。")
    if not setup_for_lap(current, lap):
        result["setup_advice"].append("当前调教参数缺失或格式未解析，不能生成具体参数改动。")
    return result


def evidence_for_ai(recording, lap, reference, ref_lap, analysis, laps=()):
    """只发送当前选择的证据摘要；不包含姓名、路径、凭据或完整原始轨迹。"""
    context_keys = ("game", "track", "vehicle", "schema_version")
    profile = recording.metadata.get("driver_profile", {})
    recent = [item for item in laps if item.eligible and item.start <= lap.start][-5:]
    return {
        "context": {key: recording.metadata.get(key) for key in context_keys},
        "current_lap": lap.number, "reference_lap": ref_lap.number,
        "analysis": {key: value for key, value in analysis.items() if key != "delta"},
        "driver_profile_manual": {key: profile[key] for key in
                                  ("goal", "device", "experience", "steering_range_deg", "pedal_calibration", "aids", "notes")
                                  if key in profile},
        "recent_complete_laps": [{"lap": item.number, "time_s": item.duration, "official_valid": item.official_valid}
                                 for item in recent],
        "setup_current": setup_for_lap(recording, lap),
        "setup_reference": setup_for_lap(reference, ref_lap),
        "data_warnings": recording.warnings + reference.warnings,
        "method": analysis.get("segmentation_description", "距离区间，不是官方弯号；差异不证明因果"),
    }
