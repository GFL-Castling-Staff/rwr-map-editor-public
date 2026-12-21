"""terrain.cfg 解析。"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

#: 缺省高度上限。仅在完全没有 terrain.cfg 时兜底，校验器会另行报警。
FALLBACK_MAX_HEIGHT = 25.0


def parse_terrain_cfg(text: str) -> dict[str, str]:
    """解析 ``Key=Value`` 文本，保序，忽略空行与 ``#`` 注释行。"""
    values: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", ";")):
            continue
        key, sep, value = stripped.partition("=")
        if not sep:
            continue
        values[key.strip()] = value.strip()
    return values


@dataclass
class TerrainConfig:
    """一张地图生效的 terrain.cfg。"""

    values: dict[str, str] = field(default_factory=dict)
    path: Path | None = None
    #: 来源：``map``（地图目录自带）/ ``package``（包级回退）/ ``missing``（没有）
    source: str = "missing"

    # -- 原始访问 ---------------------------------------------------------

    def get(self, key: str, default: str | None = None) -> str | None:
        return self.values.get(key, default)

    def get_float(self, key: str) -> float | None:
        raw = self.values.get(key)
        try:
            return float(raw) if raw is not None else None
        except ValueError:
            return None

    def get_int(self, key: str) -> int | None:
        value = self.get_float(key)
        return int(value) if value is not None else None

    @property
    def exists(self) -> bool:
        return self.source != "missing"

    # -- 有语义的字段 -----------------------------------------------------

    @property
    def page_size(self) -> int | None:
        """高度图边长（像素），如 1025 / 513。"""
        return self.get_int("PageSize")

    @property
    def page_world_x(self) -> float | None:
        return self.get_float("PageWorldX")

    @property
    def page_world_z(self) -> float | None:
        return self.get_float("PageWorldZ")

    @property
    def max_height(self) -> float | None:
        """灰度 255 对应的高度（米）。"""
        return self.get_float("MaxHeight")

    @property
    def heightmap_image(self) -> str:
        return self.get("Heightmap.image") or "terrain5_heightmap.png"

    @property
    def world_size(self) -> tuple[float, float] | None:
        """世界尺寸（米）。"""
        x, z = self.page_world_x, self.page_world_z
        return (x, z) if x is not None and z is not None else None

    @property
    def meters_per_heightmap_pixel(self) -> float | None:
        """高度图 1 像素对应多少米。"""
        size, world = self.page_size, self.page_world_x
        if not size or size <= 1 or world is None:
            return None
        return world / (size - 1)

    def height_of(self, gray: float) -> float:

        return gray * (self.max_height or FALLBACK_MAX_HEIGHT) / 255.0

    def gray_of(self, height: float) -> float:
        """高度（米）→ 灰度。"""
        return height * 255.0 / (self.max_height or FALLBACK_MAX_HEIGHT)


def load_terrain_config(
    map_dir: str | os.PathLike[str], package_dir: str | os.PathLike[str] | None = None
) -> TerrainConfig:
    """加载一张地图生效的 terrain.cfg，地图目录优先、包级回退。"""
    map_path = Path(map_dir) / "terrain.cfg"
    if map_path.is_file():
        return TerrainConfig(
            values=parse_terrain_cfg(map_path.read_text(encoding="utf-8", errors="replace")),
            path=map_path,
            source="map",
        )

    if package_dir is not None:
        pkg_path = Path(package_dir) / "terrain.cfg"
        if pkg_path.is_file():
            return TerrainConfig(
                values=parse_terrain_cfg(
                    pkg_path.read_text(encoding="utf-8", errors="replace")
                ),
                path=pkg_path,
                source="package",
            )

    return TerrainConfig()
