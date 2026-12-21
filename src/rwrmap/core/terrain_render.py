"""地形底图渲染（无头，纯 Pillow，禁止 import Qt）。

复刻引擎的地形观感到"示意级"：

1. **底色**：``dirt.png``（无 alpha 的基础地面）
2. **splat 叠加**：每张 ``terrain5_alpha_<材质>.png`` 是该材质的 8bit 灰度遮罩，
   拿对应材质贴图（地图目录优先、其次 ``<包>/textures/``）的平均色按遮罩合成
3. **高度明暗**：从 heightmap 算方向光晕渲染（hillshade），叠 soft-light
4. **等高线**（可选）：把 heightmap 按固定米数分带后取边缘

技术栈限定 Pillow、没有 numpy，所以梯度用 :mod:`PIL.ImageChops` 的整幅位移相减来算。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageChops, ImageEnhance, ImageFilter, ImageStat

from rwrmap.core.map_dir import MapDirectory
from rwrmap.core.terrain_materials import TerrainLayer, terrain_layers

#: 渲染底图的默认边长（像素）。世界是方的，所以一个数就够。
DEFAULT_SIZE = 1024

#: 找不到材质贴图时的兜底颜色
FALLBACK_MATERIAL_COLOR = (128, 128, 128)

#: 光照方向（度，0=正北，顺时针）与强度
LIGHT_AZIMUTH = 315.0
SHADE_STRENGTH = 3.0


@dataclass
class TerrainRender:
    """一次地形渲染的产物与用到的素材记录（便于测试与排错）。"""

    image: Image.Image
    size: int
    #: 材质名 → 取到的平均色
    material_colors: dict[str, tuple[int, int, int]] = field(default_factory=dict)
    #: 没找到贴图、只能用兜底色的材质
    missing_textures: list[str] = field(default_factory=list)
    has_shading: bool = False
    has_contours: bool = False


def render_terrain(
    map_dir: MapDirectory,
    *,
    size: int = DEFAULT_SIZE,
    shading: bool = True,
    contours: bool = False,
    contour_interval_m: float = 5.0,
    layers: list[TerrainLayer] | None = None,
    images: dict[str, Image.Image] | None = None,
) -> TerrainRender:
    """渲染地形底图，返回 RGB 图像（正方形，上北下南，与 SVG 同向）。

    ``layers``：地表材质层声明。不给就现读 objects.svg（要多解析一遍，调用方若
    已经有 :class:`ObjectsSvg` 应当自己算好传进来）。
    """
    if layers is None:
        layers = _load_layers(map_dir)
    base, material_colors, missing = _render_splats(map_dir, size, layers, images=images)

    result = TerrainRender(
        image=base,
        size=size,
        material_colors=material_colors,
        missing_textures=missing,
    )

    heightmap = (images or {}).get("terrain5_heightmap.png")
    if heightmap is None:
        heightmap = _open_heightmap(map_dir)
    if heightmap is None:
        return result

    if shading:
        shade = hillshade(heightmap, size=size)
        result.image = ImageChops.soft_light(result.image, shade.convert("RGB"))
        result.has_shading = True

    if contours:
        max_height = map_dir.terrain.max_height
        if max_height:
            lines = contour_mask(heightmap, max_height, contour_interval_m, size=size)
            dark = Image.new("RGB", result.image.size, (60, 55, 45))
            result.image = Image.composite(dark, result.image, lines)
            result.has_contours = True

    return result


# splat 合成


def _load_layers(map_dir: MapDirectory) -> list[TerrainLayer]:
    """读 objects.svg 拿材质声明；读不到就退回空表（调用方按磁盘文件兜底）。"""
    if not map_dir.objects_svg_path.is_file():
        return []
    try:
        return terrain_layers(map_dir.load_objects())
    except Exception:  # 解析失败不该让地形渲染整个挂掉
        return []


def _render_splats(
    map_dir: MapDirectory, size: int, layers: list[TerrainLayer], *, images=None
) -> tuple[Image.Image, dict[str, tuple[int, int, int]], list[str]]:
    """按 materials 层的声明顺序叠加地表材质。"""
    colors: dict[str, tuple[int, int, int]] = {}
    missing: list[str] = []

    ordered = [layer for layer in layers if layer.alpha]
    base_material = next(
        (layer.material for layer in layers if not layer.alpha), "dirt"
    )
    if not layers:
        # 没有声明表时退回"磁盘上有哪些就画哪些"，顺序只能按字母序
        ordered = [
            TerrainLayer(index=i, texture=f"{name}.png",
                         alpha=f"terrain5_alpha_{name}.png")
            for i, name in enumerate(sorted(map_dir.splat_alphas))
        ]

    base_color = _material_color(map_dir, base_material)
    if base_color is None:
        base_color = FALLBACK_MATERIAL_COLOR
        missing.append(base_material)
    colors[base_material] = base_color
    image = Image.new("RGB", (size, size), base_color)

    for layer in ordered:
        material = layer.alpha_material or layer.material
        meta = map_dir.splat_alphas.get(material)
        override = (images or {}).get(layer.alpha)
        if meta is None and override is None:
            missing.append(material)
            continue
        color = _material_color(map_dir, layer.material)
        if color is None:
            color = FALLBACK_MATERIAL_COLOR
            missing.append(layer.material)
        colors[material] = color
        if override is not None:
            mask = override.convert("L")
        else:
            with Image.open(meta.path) as raw:
                mask = raw.convert("L")
        if mask.size != (size, size):
            mask = mask.resize((size, size), Image.BILINEAR)
        image = Image.composite(Image.new("RGB", (size, size), color), image, mask)
    return image, colors, missing


def _material_color(
    map_dir: MapDirectory, material: str
) -> tuple[int, int, int] | None:
    """材质贴图的平均色。地图目录优先，其次 ``<包>/textures/``。"""
    path = _find_texture(map_dir, material)
    if path is None:
        return None
    return _average_color(path)


def _find_texture(map_dir: MapDirectory, material: str) -> Path | None:
    candidates = [map_dir.path / f"{material}.png"]
    if map_dir.package_dir is not None:
        candidates.append(map_dir.package_dir / "textures" / f"{material}.png")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


@lru_cache(maxsize=256)
def _average_color(path: Path) -> tuple[int, int, int]:
    """贴图的平均色。缩到 32×32 再平均，够用且快。"""
    with Image.open(path) as raw:
        thumb = raw.convert("RGBA").resize((32, 32), Image.BILINEAR)
    # 半透明像素按 alpha 加权，否则 grass.png 这类会被透明区拖暗
    alpha = thumb.getchannel("A")
    alpha_mean = ImageStat.Stat(alpha).mean[0]
    if alpha_mean <= 0:
        return FALLBACK_MATERIAL_COLOR
    weighted = ImageChops.multiply(
        thumb.convert("RGB"), Image.merge("RGB", (alpha, alpha, alpha))
    )
    return tuple(  # type: ignore[return-value]
        min(255, round(mean * 255 / alpha_mean)) for mean in ImageStat.Stat(weighted).mean
    )


# 高度


def _open_heightmap(map_dir: MapDirectory) -> Image.Image | None:
    meta = map_dir.heightmap
    if meta is None:
        return None
    with Image.open(meta.path) as raw:
        return raw.convert("L").copy()


def hillshade(
    heightmap: Image.Image,
    *,
    size: int = DEFAULT_SIZE,
    strength: float = SHADE_STRENGTH,
) -> Image.Image:
    """由高度图算方向光晕渲染，返回 L 图（128 = 平地）。

    没有 numpy，所以梯度用整幅位移相减：``ImageChops.subtract(h, h平移, offset=128)``
    得到以 128 为零点的有符号梯度。
    """
    source = heightmap
    if source.size != (size, size):
        source = source.resize((size, size), Image.BILINEAR)

    # 光从西北来：西侧与北侧更亮
    dx = ImageChops.subtract(source, ImageChops.offset(source, -1, 0), 1.0, 128)
    dy = ImageChops.subtract(source, ImageChops.offset(source, 0, -1), 1.0, 128)
    shade = ImageChops.add(dx, dy, 2.0, 0)  # (dx+dy)/2，仍以 128 为零点
    return ImageEnhance.Contrast(shade).enhance(strength)


def contour_mask(
    heightmap: Image.Image,
    max_height: float,
    interval_m: float,
    *,
    size: int = DEFAULT_SIZE,
) -> Image.Image:
    """等高线遮罩（L 图，白 = 线上）。"""
    step = max(1, round(interval_m * 255.0 / max_height))
    source = heightmap
    if source.size != (size, size):
        source = source.resize((size, size), Image.BILINEAR)
    banded = source.point(lambda v: (v // step) * step)
    edges = banded.filter(ImageFilter.FIND_EDGES)
    return edges.point(lambda v: 255 if v > 0 else 0)


def height_at(map_dir: MapDirectory, world_x: float, world_y: float) -> float | None:
    """采样某个世界坐标的地形高度（米）。预览标注物件高度时用。"""
    meta = map_dir.heightmap
    world = map_dir.world_size
    if meta is None or world is None:
        return None
    heightmap = _open_heightmap(map_dir)
    if heightmap is None:
        return None

    # （原先这里四舍五入、那边向下取整，两处取到的像素能差一格）
    from rwrmap.core.terrain_mesh import interpolate_gray

    gray = interpolate_gray(
        heightmap.tobytes(), heightmap.width, heightmap.height,
        world_x / world[0] * (heightmap.width - 1),
        world_y / world[1] * (heightmap.height - 1),
    )
    return map_dir.terrain.height_of(gray)


def save_terrain(
    map_dir: MapDirectory, path: str | os.PathLike[str], **kwargs
) -> Path:
    """渲染并存盘，方便与官方 map.png 并排比对。"""
    render = render_terrain(map_dir, **kwargs)
    out = Path(path)
    render.image.save(out)
    return out
