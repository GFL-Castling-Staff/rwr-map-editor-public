"""地图目录模型与完整性扫描。"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from rwrmap.core.map_config import InitMatch, MapConfig, load_init_match, load_map_config
from rwrmap.core.objects_svg import ObjectsSvg
from rwrmap.core.png_meta import PngError, PngMeta, read_png_meta
from rwrmap.core.resources import ResourceIndex
from rwrmap.core.terrain_cfg import TerrainConfig, load_terrain_config

#: 少了就不成其为地图的文件
REQUIRED_FILES = ("objects.svg", "map_config.xml")


PIXELS_PER_METER = 2.0


@dataclass(frozen=True)
class MapIssue:
    """一条完整性问题。

    :param severity: ``error`` 地图基本不可用 / ``warning`` 会出现意外行为 /
        ``info`` 只是值得知道
    """

    code: str
    severity: str
    message: str
    path: Path | None = None
    line: int | None = None

    def __str__(self) -> str:
        where = f" [{self.path.name}]" if self.path else ""
        return f"{self.severity.upper():7s} {self.code}{where}: {self.message}"


@dataclass
class MapDirectory:
    """一张地图的目录。"""

    path: Path
    package_dir: Path | None = None
    map_config: MapConfig = field(default_factory=MapConfig)
    terrain: TerrainConfig = field(default_factory=TerrainConfig)
    init_match: InitMatch = field(default_factory=InitMatch)
    #: 文件名（小写）→ PNG 元数据
    images: dict[str, PngMeta] = field(default_factory=dict)
    #: 读 PNG 时出的错（损坏文件等）
    image_errors: dict[str, str] = field(default_factory=dict)

    # -- 加载 -------------------------------------------------------------

    @classmethod
    def load(
        cls,
        path: str | os.PathLike[str],
        package_dir: str | os.PathLike[str] | None = None,
        *,
        read_images: bool = True,
    ) -> MapDirectory:
        """加载地图目录。**不会**读 objects.svg，需要时调 :meth:`load_objects`。

        ``package_dir`` 不给时按 ``<图>/../..`` 推断（maps/ 的上一级）。
        """
        p = Path(path)
        pkg = Path(package_dir) if package_dir is not None else _infer_package(p)

        images: dict[str, PngMeta] = {}
        errors: dict[str, str] = {}
        if read_images:
            for png in sorted(p.glob("*.png")):
                try:
                    images[png.name.lower()] = read_png_meta(png)
                except (PngError, OSError) as exc:
                    errors[png.name.lower()] = str(exc)

        return cls(
            path=p,
            package_dir=pkg,
            map_config=load_map_config(p / "map_config.xml"),
            terrain=load_terrain_config(p, pkg),
            init_match=load_init_match(p / "init_match.xml"),
            images=images,
            image_errors=errors,
        )

    def load_objects(self) -> ObjectsSvg:
        """读入 objects.svg（惰性，调用方自己缓存）。"""
        return ObjectsSvg.load(self.objects_svg_path)

    # -- 基本属性 ---------------------------------------------------------

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def package_name(self) -> str | None:
        return self.package_dir.name if self.package_dir else None

    @property
    def objects_svg_path(self) -> Path:
        return self.path / "objects.svg"

    @property
    def heightmap(self) -> PngMeta | None:
        return self.images.get(self.terrain.heightmap_image.lower())

    @property
    def map_view(self) -> PngMeta | None:
        """标签地图那张 map.png。"""
        return self.images.get("map.png")

    @property
    def splat_alphas(self) -> dict[str, PngMeta]:
        """``terrain5_alpha_<材质>.png`` 们，键是材质名。"""
        prefix, suffix = "terrain5_alpha_", ".png"
        return {
            name[len(prefix) : -len(suffix)]: meta
            for name, meta in self.images.items()
            if name.startswith(prefix) and name.endswith(suffix)
        }

    @property
    def world_size(self) -> tuple[float, float] | None:
        """世界尺寸（米），来自 terrain.cfg 的 PageWorldX/Z。"""
        return self.terrain.world_size

    def missing_files(self) -> list[str]:
        return [f for f in REQUIRED_FILES if not (self.path / f).is_file()]

    # -- 完整性扫描 -------------------------------------------------------

    def scan(self, resources: ResourceIndex | None = None) -> list[MapIssue]:

        issues: list[MapIssue] = []
        add = issues.append

        for name in self.missing_files():
            add(MapIssue("missing_required_file", "error", f"缺少 {name}", self.path / name))

        for name, message in self.image_errors.items():
            add(MapIssue("bad_png", "error", f"PNG 读取失败：{message}", self.path / name))

        cfg = self.map_config
        if cfg.error_code:
            add(MapIssue(cfg.error_code, "error", cfg.error_message, cfg.path, cfg.error_line))

        issues.extend(self._scan_terrain())
        issues.extend(self._scan_heightmap())
        issues.extend(self._scan_svg_scale())
        issues.extend(self._scan_match())
        if resources is not None:
            issues.extend(self._scan_references(resources))
        return issues

    def unresolved_references(
        self, resources: ResourceIndex
    ) -> list[tuple[str, str]]:
        """返回 map_config 里查不到实体文件的引用，形如 ``[(kind, filename)]``。"""
        missing: list[tuple[str, str]] = []
        scoped = (
            resources.with_priority(self.package_dir)
            if self.package_dir is not None
            else resources
        )
        for kind, files in self.map_config.referenced_files.items():
            for name in files:
                if scoped.resolve(name, kind=kind, local_dirs=[self.path]) is None:
                    missing.append((kind, name))
        return missing

    def _scan_terrain(self) -> list[MapIssue]:
        if not self.terrain.exists:
            return [
                MapIssue(
                    "missing_terrain_cfg",
                    "error",
                    "地图目录和包目录都没有 terrain.cfg，"
                    "MaxHeight/PageSize 未知，高度换算无从谈起",
                    self.path / "terrain.cfg",
                )
            ]
        issues = []
        if self.terrain.max_height is None:
            issues.append(
                MapIssue("terrain_cfg_no_max_height", "error", "terrain.cfg 缺 MaxHeight",
                         self.terrain.path)
            )
        if self.terrain.page_size is None:
            issues.append(
                MapIssue("terrain_cfg_no_page_size", "error", "terrain.cfg 缺 PageSize",
                         self.terrain.path)
            )
        if self.terrain.source == "package":
            issues.append(
                MapIssue(
                    "terrain_cfg_from_package",
                    "info",
                    f"本图无 terrain.cfg，回退到包级 {self.terrain.path}"
                    f"（MaxHeight={self.terrain.max_height}）",
                    self.terrain.path,
                )
            )
        return issues

    def _scan_heightmap(self) -> list[MapIssue]:
        name = self.terrain.heightmap_image
        meta = self.heightmap
        if meta is None:
            return [
                MapIssue(
                    "missing_heightmap",
                    "error",
                    f"terrain.cfg 指定的高度图 {name} 不存在",
                    self.path / name,
                )
            ]

        issues = []
        if not meta.is_grayscale or meta.color_type != 0:
            issues.append(
                MapIssue("heightmap_not_grayscale", "warning",
                         f"高度图应为灰度图，实际是 {meta.color_type_name}", meta.path)
            )
        if meta.bit_depth != 8:
            issues.append(
                MapIssue("heightmap_bit_depth", "warning",
                         f"高度图位深为 {meta.bit_depth}，预期为 8 位", meta.path)
            )
        if meta.has_gama:

            issues.append(
                MapIssue("heightmap_has_gama", "warning",
                         f"高度图带 gAMA 块（gamma={meta.gamma}），"
                         "与预期尺寸不符，可能导致加载失败", meta.path)
            )
        if meta.width != meta.height:
            issues.append(
                MapIssue("heightmap_not_square", "warning",
                         f"高度图不是正方形：{meta.width}×{meta.height}", meta.path)
            )
        page = self.terrain.page_size
        if page is not None and meta.width != page:
            issues.append(
                MapIssue("heightmap_size_mismatch", "error",
                         f"高度图 {meta.width}×{meta.height} 与 terrain.cfg 的 "
                         f"PageSize={page} 不符", meta.path)
            )
        return issues

    def _scan_svg_scale(self) -> list[MapIssue]:
        """SVG 页面尺寸必须与世界尺寸成 2 px/m（否则坐标换算整体错位）。"""
        world = self.terrain.page_world_x
        svg = self.objects_svg_path
        if world is None or not svg.is_file():
            return []
        width = _svg_width(svg)
        if width is None:
            return [
                MapIssue("svg_no_width", "warning", "objects.svg 根元素没有 width",
                         svg)
            ]
        expected = world * PIXELS_PER_METER
        if abs(width - expected) > 0.5:
            return [
                MapIssue(
                    "svg_scale_mismatch",
                    "error",
                    f"objects.svg 宽 {width:g}px 与 PageWorldX={world:g}m 不匹配"
                    f"（应为 {expected:g}px，即 {PIXELS_PER_METER:g} 像素/米），"
                    "所有物件坐标都会错位",
                    svg,
                )
            ]
        return []

    def _scan_match(self) -> list[MapIssue]:
        if not self.init_match.exists:

            return [
                MapIssue(
                    "missing_init_match",
                    "warning",
                    "缺 init_match.xml：游戏不会崩，但快速比赛的默认配置会接管"
                    "（兵力/XP 倍率等全部走默认值）",
                    self.path / "init_match.xml",
                )
            ]
        issues = []
        if self.init_match.start_game is None:
            issues.append(
                MapIssue("init_match_no_start_game", "warning",
                         "init_match.xml 里没有 class=\"start_game\" 的命令",
                         self.init_match.path)
            )
        declared = self.map_config.min_factions
        actual = self.init_match.faction_count

        if self.init_match.start_game is not None and declared is not None and actual < declared:
            issues.append(
                MapIssue(
                    "faction_count_mismatch",
                    "warning",
                    f"init_match 里配了 {actual} 个 faction，"
                    f"少于 map_config 的 min_factions={declared}。"
                    "普通快速比赛会为缺少的阵营补默认设置，兵力或 AI 参数可能不符合预期；"
                    "这不等于直接开局命令的致命 faction count mismatch。",
                    self.init_match.path,
                )
            )
        return issues

    def _scan_references(self, resources: ResourceIndex) -> list[MapIssue]:
        """map_config 引用的文件在给定的包集合里找不到时报警。"""
        return [
            MapIssue(
                "reference_unresolved",
                "warning",
                f'map_config 的 <{kind} file="{name}"> 在给定的包集合里找不到',
                self.path / "map_config.xml",
            )
            for kind, name in self.unresolved_references(resources)
        ]

    # -- 清单 -------------------------------------------------------------

    def inventory(self) -> dict:

        heightmap = self.heightmap
        issues = self.scan()
        return {
            "package": self.package_name,
            "name": self.name,
            "path": str(self.path),
            "world_size": self.world_size,
            "terrain": {
                "source": self.terrain.source,
                "page_size": self.terrain.page_size,
                "max_height": self.terrain.max_height,
                "meters_per_heightmap_pixel": self.terrain.meters_per_heightmap_pixel,
            },
            "heightmap": heightmap.describe() if heightmap else None,
            "map_view": self.map_view.describe() if self.map_view else None,
            "splat_layers": sorted(self.splat_alphas),
            "include_layers": self.map_config.include_layers,
            "factions": {
                "min": self.map_config.min_factions,
                "max": self.map_config.max_factions,
                "files": self.map_config.faction_files,
            },
            "init_match": {
                "exists": self.init_match.exists,
                "max_soldiers": self.init_match.max_soldiers,
                "faction_count": self.init_match.faction_count,
            },
            "png_count": len(self.images),
            "objects_svg_bytes": (
                self.objects_svg_path.stat().st_size
                if self.objects_svg_path.is_file()
                else None
            ),
            "issues": {
                level: [i.code for i in issues if i.severity == level]
                for level in ("error", "warning", "info")
            },
        }


# 批量


def scan_package(
    package_dir: str | os.PathLike[str], *, read_images: bool = True
) -> list[MapDirectory]:
    """加载一个包 ``<包>/maps/`` 下的全部地图目录。"""
    pkg = Path(package_dir)
    maps_dir = pkg / "maps"
    if not maps_dir.is_dir():
        return []
    return [
        MapDirectory.load(d, pkg, read_images=read_images)
        for d in sorted(maps_dir.iterdir())
        if d.is_dir()
    ]


def _infer_package(map_path: Path) -> Path | None:
    """``<包>/maps/<图>`` → ``<包>``。"""
    parent = map_path.parent
    return parent.parent if parent.name == "maps" else None


def _svg_width(path: Path) -> float | None:

    import re

    with path.open("rb") as fh:
        head = fh.read(4096)
    match = re.search(rb'<svg\b[^>]*?\bwidth="([^"]*)"', head, re.S)
    if not match:
        return None
    try:
        return float(re.sub(rb"[a-zA-Z%]+$", b"", match.group(1)))
    except ValueError:
        return None
