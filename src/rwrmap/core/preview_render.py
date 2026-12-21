"""无头预览出图：地形底图 + 物件图层，落成一张 PNG。"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

from PIL import Image, ImageDraw

from rwrmap.core.map_dir import MapDirectory
from rwrmap.core.render_model import (
    POINT,
    POLYGON,
    POLYLINE,
    SceneModel,
    Shape,
    build_scene,
    default_mode,
)
from rwrmap.core.terrain_materials import terrain_layers
from rwrmap.core.terrain_render import DEFAULT_SIZE, TerrainRender, render_terrain


@dataclass
class PreviewRender:
    """一次预览出图的产物。"""

    image: Image.Image
    terrain: TerrainRender
    scene: SceneModel
    drawn: int
    mode: str | None = None


def render_preview(
    map_dir: MapDirectory,
    *,
    size: int = DEFAULT_SIZE,
    shading: bool = True,
    contours: bool = False,
    categories: Iterable[str] | None = None,
    layer_prefix: Sequence[str] | None = None,
    mode: str | None = None,
    all_modes: bool = False,
    scene: SceneModel | None = None,
    terrain: TerrainRender | None = None,
) -> PreviewRender:
    """渲染"地形 + 物件"的俯视预览图。"""
    # objects.svg 只解析一次：场景和地形材质声明都从它来（23MB 的图解析要 1.3s）
    objects = None
    layers = None
    if scene is None or terrain is None:
        objects = map_dir.load_objects()
        layers = terrain_layers(objects)
    if scene is None:
        scene = build_scene(objects, world_size=map_dir.world_size or (1024.0, 1024.0))
    terrain = terrain or render_terrain(
        map_dir, size=size, shading=shading, contours=contours, layers=layers
    )
    if not all_modes and mode is None:
        mode = default_mode(map_dir.map_config.include_layers, scene)

    canvas = terrain.image.convert("RGBA")
    overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    world_w, world_h = scene.world_size
    scale_x = canvas.width / world_w
    scale_y = canvas.height / world_h

    def to_px(point: tuple[float, float]) -> tuple[float, float]:
        return (point[0] * scale_x, point[1] * scale_y)

    shapes = scene.draw_order(
        scene.filtered(categories=categories, layer_prefix=layer_prefix, mode=mode)
    )
    for shape in shapes:
        _draw_shape(draw, shape, to_px, min(scale_x, scale_y))

    return PreviewRender(
        image=Image.alpha_composite(canvas, overlay).convert("RGB"),
        terrain=terrain,
        scene=scene,
        drawn=len(shapes),
        mode=mode,
    )


def _draw_shape(draw: ImageDraw.ImageDraw, shape: Shape, to_px, scale: float) -> None:
    style = shape.style
    points = [to_px(p) for p in shape.points]

    if shape.kind == POINT:
        x, y = points[0]
        radius = max(1.0, style.radius * scale)
        box = (x - radius, y - radius, x + radius, y + radius)
        draw.ellipse(box, fill=style.fill, outline=style.outline)
        if shape.heading is not None and shape.category == "vehicle":
            _draw_heading(draw, x, y, radius, shape.heading, style.outline or (255, 255, 255, 220))
        return

    if shape.kind == POLYGON and len(points) >= 3:
        if style.fill:
            draw.polygon(points, fill=style.fill)
        if style.outline:
            draw.line([*points, points[0]], fill=style.outline, width=_w(style.width, scale))
        return

    if len(points) >= 2 and style.outline:
        draw.line(points, fill=style.outline, width=_w(style.width, scale), joint="curve")


def _draw_heading(draw, x, y, radius, heading_deg, color) -> None:

    angle = math.radians(heading_deg + 90.0)  # 0° 指向 +y
    length = radius * 2.2
    draw.line(
        [(x, y), (x + length * math.cos(angle), y + length * math.sin(angle))],
        fill=color,
        width=1,
    )


def _w(width: float, scale: float) -> int:
    return max(1, round(width * scale / 2))


def save_preview(
    map_dir: MapDirectory, path: str | os.PathLike[str], **kwargs
) -> Path:
    """渲染并存盘。"""
    out = Path(path)
    render_preview(map_dir, **kwargs).image.save(out)
    return out


def save_comparison(
    map_dir: MapDirectory, path: str | os.PathLike[str], *, size: int = DEFAULT_SIZE, **kwargs
) -> Path:

    render = render_preview(map_dir, size=size, **kwargs)
    gap = 10
    official_meta = map_dir.map_view
    canvas = Image.new("RGB", (size * 2 + gap, size), (24, 24, 24))
    canvas.paste(render.image, (0, 0))
    if official_meta is not None:
        with Image.open(official_meta.path) as raw:
            official = raw.convert("RGB").resize((size, size), Image.LANCZOS)
        canvas.paste(official, (size + gap, 0))
    out = Path(path)
    canvas.save(out)
    return out
