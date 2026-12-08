# SPDX-License-Identifier: GPL-3.0-or-later
"""读取 LFS PTH 道路和外围界线；坐标保持世界 X/Y，不依赖界面。"""

from __future__ import annotations

import math
import re
import struct
from dataclasses import dataclass
from pathlib import Path


MAX_PTH_BYTES = 16 * 1024 * 1024
NODE = struct.Struct("<4x3i7f")


@dataclass
class TrackSection:
    """同一路段的道路及外围左右界线，坐标为米；维修区保持开放端点。"""

    left: list[tuple[float, float]]
    right: list[tuple[float, float]]
    outer_left: list[tuple[float, float]]
    outer_right: list[tuple[float, float]]
    closed: bool


@dataclass
class TrackGeometry:
    """按准确赛道代码组织几何及来源，所有路段使用同一世界坐标。"""

    track: str
    source: str
    sections: list[TrackSection]


def load_lfs_geometry(installation: str, track: str) -> TrackGeometry:
    """按准确赛道代码读取主路及维修区；失败时抛出异常，不猜测替代布局。"""
    code = str(track).strip().upper()
    if not re.fullmatch(r"[A-Z]{2}[1-9][0-9]?R?", code):
        raise ValueError("LFS 边界需要标准赛道代码，例如 FE2 或 FE2R；开放布局不使用标准赛道边界。")
    if not installation.strip():
        raise ValueError("请在驾驶分析设置中选择 LFS 安装目录或 data/smx 目录。")
    root = Path(installation).expanduser()
    folder = root / "data" / "smx" if (root / "data" / "smx").is_dir() else root
    path = folder / f"{code}.pth"
    with path.open("rb") as stream:
        raw = stream.read(MAX_PTH_BYTES + 1)
    if len(raw) > MAX_PTH_BYTES:
        raise ValueError("PTH 文件超过 16 MiB。")
    # SRPATH 的本地修订 9 与旧 LFSPTH 头结构不同，不能共用偏移。
    if len(raw) < 56 or raw[:6] != b"SRPATH" or raw[6] != 0 or raw[7] > 252 or raw[12] != 9:
        raise ValueError("目前仅支持 SRPATH 格式、mini_rev 9 的 LFS PTH 文件。")
    flags = struct.unpack_from("<I", raw, 8)[0]
    counts = struct.unpack_from("<3H", raw, 16)
    if counts[0] < 3 or len(raw) != 56 + sum(counts) * NODE.size:
        raise ValueError("PTH 节点数量或文件长度不匹配。")
    sections = []
    offset = 56
    for section_index, count in enumerate(counts):
        left, right, outer_left, outer_right = [], [], [], []
        for _ in range(count):
            x, y, _height, dx, dy, dz, limit_left, limit_right, drive_left, drive_right = NODE.unpack_from(raw, offset)
            offset += NODE.size
            if not all(math.isfinite(value) for value in (dx, dy, dz, limit_left, limit_right, drive_left, drive_right)):
                raise ValueError("PTH 节点包含非有限数值。")
            length = math.hypot(dx, dy)
            if length < 0.01 or not limit_left <= drive_left < drive_right <= limit_right:
                raise ValueError("PTH 节点方向或左右界线顺序无效。")
            # 宽度是有符号的横向偏移；负值在左，正值在右。
            nx, ny = dy / length, -dx / length
            for points, distance in ((left, drive_left), (right, drive_right),
                                     (outer_left, limit_left), (outer_right, limit_right)):
                points.append((x / 65536 + nx * distance, y / 65536 + ny * distance))
        if count >= 2:
            sections.append(TrackSection(left, right, outer_left, outer_right,
                                         section_index == 0 and bool(flags & 1)))
    return TrackGeometry(code, str(path.resolve()), sections)
