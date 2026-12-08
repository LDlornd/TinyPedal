# SPDX-License-Identifier: GPL-3.0-or-later
"""读取和导入驾驶记录包；列式保存数值，不修改原始数据。"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
import shutil
import tempfile
import uuid
import zipfile
from array import array
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from .telemetry_sample import CHANNELS
from .driving_recording import save_json

MAX_BUNDLE_BYTES = 512 * 1024 * 1024
MAX_SAMPLES = 500000
MAX_JSON_BYTES = 8 * 1024 * 1024
NAN = float("nan")

LAP_INFO_LIMITS = {"name": 120, "driver": 120, "vehicle": 120, "notes": 4000}


def lap_info_path(library, recording, lap):
    """用原始数据摘要和圈的采样范围定位标注，文件改名后仍可恢复。"""
    identity = f"{recording.samples_sha256}:{lap.start}:{lap.end}"
    key = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    return Path(library).expanduser() / "lap_info" / f"{key}.json"


def validate_lap_info(info):
    if not isinstance(info, dict):
        raise ValueError("标注信息必须是 JSON 对象。")
    result = {}
    for key, limit in LAP_INFO_LIMITS.items():
        value = info.get(key, "")
        if not isinstance(value, str) or len(value) > limit:
            raise ValueError(f"标注信息 {key} 必须是文字，且不能超过 {limit} 字符。")
        result[key] = value.strip()
    return result


def load_lap_info(library, recording, lap):
    path = lap_info_path(library, recording, lap)
    try:
        with path.open("rb") as stream:
            raw = stream.read(32769)
    except FileNotFoundError:
        return {}
    if len(raw) > 32768:
        raise ValueError("参考圈信息文件超过 32 KiB。")
    return validate_lap_info(json.loads(raw.decode("utf-8")))


def save_lap_info(library, recording, lap, info):
    info = validate_lap_info(info)
    path = lap_info_path(library, recording, lap)
    path.parent.mkdir(parents=True, exist_ok=True)
    save_json(path, info)
    return info


def recording_info_path(library, path):
    """整段记录的人工信息按本地路径保存，允许分别标记重复导入的副本。"""
    key = hashlib.sha256(os.path.normcase(str(Path(path).resolve())).encode("utf-8")).hexdigest()
    return Path(library).expanduser() / "recording_info" / f"{key}.json"


def load_recording_info(library, path, metadata):
    defaults = {"name": str(metadata.get("comparison_label") or ""),
                "driver": str(metadata.get("driver") or metadata.get("game_driver") or ""),
                "vehicle": str(metadata.get("vehicle") or ""),
                "notes": str(metadata.get("notes") or "")}
    try:
        with recording_info_path(library, path).open("rb") as stream:
            raw = stream.read(32769)
    except FileNotFoundError:
        return defaults
    if len(raw) > 32768:
        raise ValueError("记录信息文件超过 32 KiB。")
    return validate_lap_info(json.loads(raw.decode("utf-8")))


def save_recording_info(library, path, info):
    info = validate_lap_info(info)
    destination = recording_info_path(library, path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    save_json(destination, info)
    return info


def session_name_path(library, metadata):
    identity = metadata.get("driving_session_id") or metadata.get("session_id")
    if not isinstance(identity, str) or not identity:
        raise ValueError("该旧记录没有场次标识，无法修改场次名称。")
    key = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    return Path(library).expanduser() / "session_info" / f"{key}.json"


def load_session_name(library, metadata):
    default = metadata.get("session_name") or "旧记录（未分组）"
    if not metadata.get("driving_session_id") and not metadata.get("session_id"):
        return default
    path = session_name_path(library, metadata)
    try:
        with path.open("rb") as stream:
            raw = stream.read(4097)
    except FileNotFoundError:
        return default
    if len(raw) > 4096:
        raise ValueError("场次名称文件过大。")
    value = json.loads(raw.decode("utf-8"))
    if (not isinstance(value, dict) or not isinstance(value.get("name"), str)
            or not value["name"].strip() or len(value["name"]) > 200):
        raise ValueError("场次名称必须是文字。")
    return value["name"]


def save_session_name(library, metadata, name):
    name = name.strip()
    if not name or len(name) > 200:
        raise ValueError("场次名称需要填写 1 至 200 个字符。")
    path = session_name_path(library, metadata)
    path.parent.mkdir(parents=True, exist_ok=True)
    save_json(path, {"name": name})


def validate_session_metadata(metadata):
    for key in ("driving_session_id", "session_name", "session_started_utc", "stint_id", "stint_start", "stint_end"):
        if key in metadata and not isinstance(metadata[key], str):
            raise ValueError(f"{key} 必须是文字。")
    for key in ("stint_number", "stint_part"):
        if key in metadata and (type(metadata[key]) is not int or metadata[key] < 1):
            raise ValueError(f"{key} 必须是正整数。")


@dataclass
class Recording:
    path: str
    metadata: dict
    columns: dict[str, array]
    count: int
    events: list[dict] = field(default_factory=list)
    conditions: list[dict] = field(default_factory=list)
    summary: dict = field(default_factory=dict)
    setup_parameters: dict = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    samples_sha256: str = ""

    def value(self, channel: str, index: int):
        column = self.columns.get(channel)
        if column is None or not 0 <= index < len(column):
            return None
        value = column[index]
        return value if math.isfinite(value) else None


class DigestReader(io.RawIOBase):
    """在 CSV 解码时计算原始字节摘要，不再额外读取一遍大型文件。"""

    def __init__(self, source, digest):
        self.source, self.digest = source, digest

    def readable(self):
        return True

    def readinto(self, buffer):
        data = self.source.read(len(buffer))
        self.digest.update(data)
        buffer[:len(data)] = data
        return len(data)


@contextmanager
def bundle_files(path):
    """ZIP 不解压；文件名和总解压大小受限，也拒绝重复成员。"""
    source = Path(path).expanduser().resolve()
    if source.is_file() and source.suffix.lower() == ".zip":
        with zipfile.ZipFile(source) as archive:
            infos = [item for item in archive.infolist() if not item.is_dir()]
            if len(infos) > 32 or sum(item.file_size for item in infos) > MAX_BUNDLE_BYTES:
                raise ValueError("记录包过大：最多 32 个文件、512 MiB 解压数据。")
            metadata_names = [item.filename for item in infos if PurePosixPath(item.filename).name == "metadata.json"]
            if len(metadata_names) != 1:
                raise ValueError("ZIP 中必须有且只有一份 metadata.json。")
            prefix = str(PurePosixPath(metadata_names[0]).parent)
            prefix = "" if prefix == "." else prefix + "/"
            files = {}
            for item in infos:
                parts = PurePosixPath(item.filename).parts
                if ".." in parts or item.filename.startswith(("/", "\\")) or "\\" in item.filename:
                    raise ValueError("ZIP 包含不安全路径。")
                if not item.filename.startswith(prefix):
                    raise ValueError("ZIP 包含多个记录目录。")
                name = item.filename[len(prefix):]
                if "/" in name or ":" in name or name in files:
                    raise ValueError("ZIP 包含嵌套目录或重复文件。")
                files[name] = item
            yield files, lambda name: archive.open(files[name], "r")
    else:
        folder = source if source.is_dir() else source.parent
        if not (folder / "metadata.json").is_file():
            raise ValueError("请选择 TinyPedal 记录目录或包含 metadata.json 的 ZIP。")
        files = {item.name: item for item in folder.iterdir() if item.is_file() and not item.is_symlink()
                 and item.suffix.lower() in (".csv", ".json", ".jsonl", ".txt", ".set", ".svm")}
        if sum(item.stat().st_size for item in files.values()) > MAX_BUNDLE_BYTES:
            raise ValueError("记录包超过 512 MiB；请按场次拆分。")
        yield files, lambda name: files[name].open("rb")


def read_json(open_file, name):
    with open_file(name) as stream:
        raw = stream.read(MAX_JSON_BYTES + 1)
    if len(raw) > MAX_JSON_BYTES:
        raise ValueError(f"{name} 超过 JSON 大小限制。")
    value = json.loads(raw.decode("utf-8-sig"), parse_constant=lambda value: None)
    if not isinstance(value, dict):
        raise ValueError(f"{name} 必须是 JSON 对象。")
    return value


def read_json_lines(open_file, name):
    result = []
    with open_file(name) as stream:
        total = 0
        for line in stream:
            total += len(line)
            if total > MAX_JSON_BYTES:
                raise ValueError(f"{name} 超过 8 MiB。")
            if line.strip():
                value = json.loads(line.decode("utf-8-sig"), parse_constant=lambda value: None)
                if not isinstance(value, dict):
                    raise ValueError(f"{name} 中每行必须是 JSON 对象。")
                result.append(value)
    return result


def flatten_setup(value, prefix="", output=None):
    """保留原生参数路径与数值；游戏档位不换算成未经验证的物理量。"""
    if output is None:
        output = {}
    if len(output) > 10000 or len(prefix) > 512:
        raise ValueError("调教参数层级或数量超出限制。")
    if isinstance(value, dict):
        for key, item in value.items():
            flatten_setup(item, f"{prefix}.{key}" if prefix else str(key), output)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            flatten_setup(item, f"{prefix}[{index}]", output)
    elif value is None or isinstance(value, (str, int, float, bool)):
        output[prefix] = value
    return output


def parse_setup(raw: bytes, suffix: str):
    if suffix == ".json":
        return flatten_setup(json.loads(raw.decode("utf-8-sig"), parse_constant=lambda value: None))
    if suffix == ".set":
        # LFS 二进制设置需独立协议适配，保留文件但不猜测参数偏移。
        return {}
    text = raw.decode("utf-8-sig", errors="replace")
    result, section = {}, ""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1]
        elif "=" in line and not line.startswith(("//", ";", "#")):
            key, value = line.split("=", 1)
            result[f"{section}.{key.strip()}".strip(".")] = value.split("//", 1)[0].strip()
    return result


def load_recording(path: str) -> Recording:
    with bundle_files(path) as (files, open_file):
        if "samples.csv" not in files:
            raise ValueError("记录包缺少 samples.csv。")
        metadata = read_json(open_file, "metadata.json")
        validate_session_metadata(metadata)
        if metadata.get("schema_version") not in (1, 2):
            raise ValueError("不支持的记录版本；目前支持 TinyPedal schema 1 和 2。")
        if not isinstance(metadata.get("fields", {}), dict):
            raise ValueError("通道字段定义必须是对象。")
        for key, definition in metadata.get("fields", {}).items():
            if not isinstance(definition, dict):
                raise ValueError(f"通道 {key} 的字段定义必须是对象。")
            if key in CHANNELS and definition.get("unit") not in (None, CHANNELS[key][0]):
                raise ValueError(f"通道 {key} 单位不匹配；请先显式转换后再导入。")
        for key in ("game", "track", "vehicle", "started_utc", "status"):
            if key in metadata and not isinstance(metadata[key], str):
                raise ValueError(f"{key} 必须是文字。")
        for key in ("initial_conditions", "driver_profile", "manual_lfs_settings"):
            if key in metadata and not isinstance(metadata[key], dict):
                raise ValueError(f"{key} 必须是对象。")
        warnings = []
        columns, count = {}, 0
        numeric_fields = set(CHANNELS) | {
            "sample_index", "elapsed_s", "source_time_s", "source_generation",
            "segment_index", "lap_segment", "break_before",
        }
        digest = hashlib.sha256()
        with open_file("samples.csv") as binary, io.TextIOWrapper(
            io.BufferedReader(DigestReader(binary, digest)), encoding="utf-8-sig", newline=""
        ) as stream:
            reader = csv.DictReader(stream)
            headers = reader.fieldnames or []
            if len(headers) != len(set(headers)) or len(headers) > 1000:
                raise ValueError("CSV 字段重复或过多。")
            required = {"source_time_s", "lap_distance_m", "lap_segment", "speed_m_s"}
            if not required.issubset(headers):
                raise ValueError("CSV 缺少必要字段：" + ", ".join(sorted(required - set(headers))))
            keys = [key for key in headers if key in numeric_fields]
            invalid_count = 0
            for row in reader:
                if count >= MAX_SAMPLES:
                    raise ValueError("记录超过 500000 帧，请拆分场次。")
                if None in row:
                    raise ValueError(f"CSV 第 {count + 2} 行列数不正确。")
                for key in keys:
                    raw = row.get(key)
                    value = NAN
                    if raw not in (None, ""):
                        try:
                            value = {"True": 1.0, "False": 0.0}.get(raw)
                            if value is None:
                                value = float(raw)
                            if not math.isfinite(value):
                                value = NAN
                                invalid_count += 1
                        except ValueError:
                            invalid_count += 1
                            value = NAN
                    if key not in columns and math.isfinite(value):
                        columns[key] = array("d", [NAN]) * count
                    if key in columns:
                        columns[key].append(value)
                count += 1
        if not count:
            raise ValueError("记录中没有采样数据。")
        if metadata.get("samples_sha256") and digest.hexdigest() != metadata["samples_sha256"]:
            raise ValueError("samples.csv 校验和不匹配，文件可能已被修改；未用于分析。")
        if invalid_count:
            warnings.append(f"{invalid_count} 个非法数值已标为缺失，未使用零填充。")
        if metadata.get("status") != "completed":
            warnings.append("此记录尚未正常结束或采集失败；首尾片段可能不完整。")
        events = read_json_lines(open_file, "events.jsonl") if "events.jsonl" in files else []
        conditions = read_json_lines(open_file, "conditions.jsonl") if "conditions.jsonl" in files else []
        summary = read_json(open_file, "summary.json") if "summary.json" in files else {}
        parameters = {}
        setup = metadata.get("setup_file")
        if isinstance(setup, dict):
            name = setup.get("name")
            if isinstance(name, str) and name in files and Path(name).name == name:
                with open_file(name) as stream:
                    raw = stream.read(MAX_JSON_BYTES + 1)
                if len(raw) > MAX_JSON_BYTES:
                    warnings.append("调教文件过大，未解析。")
                elif setup.get("sha256") and hashlib.sha256(raw).hexdigest() != setup["sha256"]:
                    warnings.append("调教文件校验和不匹配，未用于分析。")
                else:
                    parameters = parse_setup(raw, Path(name).suffix.lower())
                    if not parameters:
                        warnings.append("调教文件已保留；该二进制格式尚不能解析参数。")
        if not parameters:
            lines = metadata.get("initial_conditions", {}).get("setup_lines")
            if isinstance(lines, list) and all(isinstance(line, str) for line in lines):
                parameters = parse_setup("\n".join(lines).encode("utf-8"), ".svm")
        return Recording(str(Path(path).resolve()), metadata, columns, count,
                         events, conditions, summary, parameters, warnings, digest.hexdigest())


def import_recording(path: str, library: str) -> str:
    """先验证再复制到独立 ZIP；原记录和正在写入的目录保持不变。"""
    loaded = load_recording(path)
    if loaded.metadata.get("status") == "recording":
        raise ValueError("请先停止原记录，再导入快照。")
    root = Path(library).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    destination = root / f"import_{uuid.uuid4().hex}.zip"
    write_bundle(path, destination, loaded.metadata)
    return str(destination)


def export_recording(path: str, filename: str) -> str:
    loaded = load_recording(path)
    if loaded.metadata.get("status") == "recording":
        raise ValueError("请先停止记录，再导出分析包。")
    destination = Path(filename).expanduser().resolve()
    if destination.suffix.lower() != ".zip" or destination == Path(path).resolve():
        raise ValueError("请另存为一个新的 .zip 文件。")
    write_bundle(path, destination, loaded.metadata)
    return str(destination)


def write_lap_bundle(recording: Recording, start: int, end: int, metadata: dict, filename: str) -> str:
    """按已分析的采样范围导出原始 CSV，校验成功后才替换目标 ZIP。"""
    if recording.metadata.get("status") == "recording":
        raise ValueError("请先停止记录，再导出单圈。")
    if not 0 <= start < end <= recording.count:
        raise ValueError("单圈采样范围无效，请重新选择圈次。")
    source = Path(recording.path).resolve()
    destination = Path(filename).expanduser().resolve()
    if (destination.suffix.lower() != ".zip" or destination == source
            or (source.is_dir() and source in destination.parents)):
        raise ValueError("请将单圈另存为原记录目录以外的 .zip 文件。")
    with tempfile.NamedTemporaryFile(dir=destination.parent, suffix=".tmp", delete=False) as temporary:
        temp_path = Path(temporary.name)
    try:
        with bundle_files(recording.path) as (files, open_file), zipfile.ZipFile(
            temp_path, "w", zipfile.ZIP_DEFLATED
        ) as output:
            source_digest, lap_digest = hashlib.sha256(), hashlib.sha256()
            row_bytes = []
            with open_file("samples.csv") as stream, output.open("samples.csv", "w") as target:
                def lines():
                    for line_index, raw in enumerate(stream):
                        source_digest.update(raw)
                        row_bytes.append(raw)
                        yield raw.decode("utf-8-sig" if line_index == 0 else "utf-8")

                reader = csv.reader(lines())
                headers = next(reader, None)
                if not headers:
                    raise ValueError("源 CSV 缺少表头。")
                header = b"".join(row_bytes)
                target.write(header)
                lap_digest.update(header)
                row_bytes.clear()
                count = 0
                for row in reader:
                    if not row:
                        row_bytes.clear()
                        continue
                    if start <= count < end:
                        raw = b"".join(row_bytes)
                        target.write(raw)
                        lap_digest.update(raw)
                    row_bytes.clear()
                    count += 1
                if count != recording.count or source_digest.hexdigest() != recording.samples_sha256:
                    raise ValueError("源 CSV 已发生变化，请重新载入记录后导出。")
            details = dict(metadata, csv_file="samples.csv", csv_sha256=lap_digest.hexdigest(),
                           sample_count=end - start, column_count=len(headers))
            output.writestr("lap.metadata.json", json.dumps(
                details, ensure_ascii=False, allow_nan=False, indent=2).encode("utf-8"))
            setup = recording.metadata.get("setup_file")
            if isinstance(setup, dict):
                name = setup.get("name")
                if (isinstance(name, str) and name in files
                        and name not in ("samples.csv", "lap.metadata.json")
                        and Path(name).name == name):
                    with open_file(name) as stream:
                        raw = stream.read(MAX_JSON_BYTES + 1)
                    if len(raw) > MAX_JSON_BYTES:
                        raise ValueError("附带调教文件过大，未导出。")
                    if setup.get("sha256") and hashlib.sha256(raw).hexdigest() != setup["sha256"]:
                        raise ValueError("附带调教文件校验失败，未导出。")
                    output.writestr(name, raw)
        os.replace(temp_path, destination)
    finally:
        if temp_path.exists():
            temp_path.unlink()
    return str(destination)


def write_bundle(path, destination, metadata):
    """导入和分享使用同一份白名单打包逻辑，完成后才替换目标文件。"""
    with tempfile.NamedTemporaryFile(dir=destination.parent, suffix=".tmp", delete=False) as temporary:
        temp_path = Path(temporary.name)
    try:
        with bundle_files(path) as (files, open_file), zipfile.ZipFile(temp_path, "w", zipfile.ZIP_DEFLATED) as output:
            allowed = {"metadata.json", "samples.csv", "events.jsonl", "conditions.jsonl", "summary.json", "README.txt"}
            setup = metadata.get("setup_file")
            if isinstance(setup, dict) and isinstance(setup.get("name"), str):
                allowed.add(setup["name"])
            for name in sorted(allowed & files.keys()):
                with open_file(name) as source, output.open(name, "w", force_zip64=True) as target:
                    shutil.copyfileobj(source, target, length=1024 * 1024)
        os.replace(temp_path, destination)
    finally:
        if temp_path.exists():
            temp_path.unlink()


def list_recordings(library: str):
    root = Path(library).expanduser()
    if not root.exists():
        return []
    result = []
    for path in root.iterdir():
        if (path.is_dir() and (path / "metadata.json").is_file()) or path.suffix.lower() == ".zip":
            try:
                with bundle_files(path) as (_, open_file):
                    metadata = read_json(open_file, "metadata.json")
                validate_session_metadata(metadata)
                result.append((str(path.resolve()), metadata, ""))
            except (OSError, ValueError, KeyError, zipfile.BadZipFile, RuntimeError) as error:
                result.append((str(path.resolve()), {}, str(error)))
    return sorted(result, key=lambda item: str(item[1].get("started_utc", "")), reverse=True)


def recent_feedback(library, metadata, limit=5):
    """读取同一组合近期保存的练习反馈，不把其他车手或组合的报告混入上下文。"""
    folder = Path(library).expanduser() / "analysis"
    if not folder.is_dir() or not metadata.get("driver"):
        return []
    result = []
    paths = sorted(folder.glob("*.json"), key=lambda path: path.stat().st_mtime, reverse=True)
    for path in paths[:100]:
        if path.is_symlink() or path.stat().st_size > 2 * 1024 * 1024:
            continue
        try:
            report = json.loads(path.read_text(encoding="utf-8"))
            context = report.get("context", {})
            if not isinstance(context, dict) or any(context.get(key) != metadata.get(key) for key in ("game", "track", "vehicle", "driver")):
                continue
            feedback = report.get("feedback")
            if isinstance(feedback, str) and feedback.strip():
                result.append({"created_utc": report.get("created_utc"), "feedback": feedback[:4000],
                               "lap_time_s": report.get("analysis", {}).get("lap_time_s")})
        except (OSError, ValueError, AttributeError):
            continue
        if len(result) >= limit:
            break
    return result
