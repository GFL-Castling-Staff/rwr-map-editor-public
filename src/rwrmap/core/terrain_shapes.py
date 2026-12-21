from __future__ import annotations

import base64
import io
import math
from dataclasses import dataclass
from xml.sax.saxutils import escape

from PIL import Image, ImageOps

from rwrmap.core.commands import ChangeSet, Command
from rwrmap.core.terrain_materials import terrain_layers
from rwrmap.core.transform import parse_transform, world_to_svg

MARKER = "data-rwrmap-terrain"


def targets(objects):
    """高度及本图已声明的遮罩；材质名称来自数据，不自设材质表。"""
    result = {"height": "高度"}
    for entry in terrain_layers(objects):
        if entry.alpha_material:
            result[f"alpha_{entry.alpha_material}"] = entry.material
    return result


def shape_objects(objects):
    return [obj for obj in objects.objects
            if obj.layer.path and (obj.layer.path[0] == "height" or obj.layer.path[0].startswith("alpha_"))
            and obj.tag in {"path", "rect", "circle", "ellipse", "polygon", "polyline"}]


def shape_style(layer, value):
    if not isinstance(value, int) or not 0 <= value <= 255:
        raise ValueError("灰度或叠加强度须为 0–255 的整数")
    if layer == "height":
        return f"fill:#{value:02x}{value:02x}{value:02x};stroke:none;fill-opacity:1"
    return f"fill:#ffffff;stroke:none;fill-opacity:{value / 255:.8f}"


def _new_id(objects, prefix):
    ids = {el.get("id") for el in objects.document.root.iter()}
    number = 1
    while f"{prefix}{number}" in ids:
        number += 1
    return f"{prefix}{number}"


def _baseline(map_dir, layer, objects, baseline_pngs=None):
    """没有矢量源时内嵌现有栅格；只复制到 SVG，不修改原 PNG。"""
    from rwrmap.core.bake import load_recipe
    if layer == "height":
        meta = map_dir.heightmap
        if meta is None:
            raise ValueError("没有 height 矢量源或原高度图，不能推测地形底图")
    else:
        recipe = load_recipe(map_dir, svg_bytes=objects.document.to_bytes())
        splat = next((s for s in recipe.splats if s.layer == layer), None)
        if recipe.source != "defaults" and splat is None:
            raise ValueError("process.bat 未配置该遮罩的烘焙输出，请先补齐配方")
        meta = map_dir.splat_alphas.get(layer[len("alpha_"):])
        if meta is None:
            return ""
    original = (baseline_pngs or {}).get(meta.path.name)
    with Image.open(io.BytesIO(original) if original is not None else meta.path) as raw:
        grey = raw.convert("L")
        if layer == "height":
            image = grey.convert("RGB")
        else:
            if splat is not None and splat.negate:
                grey = ImageOps.invert(grey)
            image = Image.new("RGBA", grey.size, "white")
            image.putalpha(grey)
        stream = io.BytesIO()
        image.save(stream, format="PNG")
    data = base64.b64encode(stream.getvalue()).decode("ascii")
    w, h = map_dir.world_size or (1024, 1024)
    return (f'<image data-rwrmap-baseline="1" x="0" y="0" width="{w * 2:g}" height="{h * 2:g}" '
            f'preserveAspectRatio="none" xmlns:xlink="http://www.w3.org/1999/xlink" '
            f'xlink:href="data:image/png;base64,{data}"/>')


@dataclass
class _CreateShape(Command):
    layer_name: str
    object_id: str
    xml: str
    baseline: str
    raster: bool = False

    def __post_init__(self):
        self.structural = True
        self.label = "绘制地形形状"

    def targets(self, objects):
        layer = objects.layer_by_path((self.layer_name,))
        return [layer.element if layer else objects.document.root]

    def run(self, objects):
        layer = objects.layer_by_path((self.layer_name,))
        if layer is None:
            layer_xml = (f'<g inkscape:groupmode="layer" inkscape:label="{escape(self.layer_name)}" '
                         f'id="{_new_id(objects, "terrain_layer_svg")}" style="display:none">'
                         f'{self.baseline}{self.xml}</g>')
            el = objects.document.append_child(objects.document.root, "\n" + layer_xml + "\n")
            objects.adopt_root_layer(el)
        else:
            el = objects.document.append_child(layer.element, "\n" + self.xml + "\n")
            if not self.raster:
                objects.adopt(el, layer)
        return ChangeSet(added=(self.object_id,))


def create_shape(session, map_dir, layer_name, points, value, *, baseline_pngs=None):
    """世界坐标多边形转图层局部坐标，一次命令包含必要的图层初始化。"""
    objects = session.objects
    if layer_name not in targets(objects):
        raise ValueError("请选择高度或本图已声明的地形材质")
    if len(points) < 3 or len(set(points)) < 3:
        raise ValueError("闭合形状至少需要三个不同的点")
    world = map_dir.world_size
    if world is None:
        raise ValueError("地图缺少明确的世界尺寸")
    if any(not math.isfinite(v) for point in points for v in point):
        raise ValueError("地形坐标必须为有限数")
    if any(not (0 <= x <= world[0] and 0 <= y <= world[1]) for x, y in points):
        raise ValueError("地形形状须位于地图范围内")
    area = sum(x * points[(i + 1) % len(points)][1] -
               points[(i + 1) % len(points)][0] * y for i, (x, y) in enumerate(points))
    if abs(area) < 1e-6:
        raise ValueError("形状没有面积，请勿将所有点放在一条线上")
    style = shape_style(layer_name, value)
    layer = objects.layer_by_path((layer_name,))
    if layer is not None and layer.element.getparent() is not objects.document.root:
        raise ValueError("地形源必须是 SVG 顶层图层")
    matrix = layer.ctm if layer else parse_transform(objects.document.root.get("transform"))
    local = [matrix.inverse().apply(*world_to_svg(*point)) for point in points]
    d = "M " + " L ".join(f"{x:.6f},{y:.6f}" for x, y in local) + " Z"
    oid = _new_id(objects, "terrain_shape")
    xml = (f'<path id="{oid}" {MARKER}="1" d="{d}" style="{style}" '
           f'data-rwrmap-value="{value}"><title>地形形状 {oid}</title></path>')
    baseline = "" if layer else _baseline(map_dir, layer_name, objects, baseline_pngs)
    session.execute(_CreateShape(layer_name, oid, xml, baseline))
    return oid


@dataclass
class SetShapeValue(Command):
    object_id: str
    value: int

    def targets(self, objects):
        obj = objects.object_by_id(self.object_id)
        if obj is None or obj not in shape_objects(objects):
            raise ValueError("请选择地形形状")
        return [obj.element]

    def run(self, objects):
        obj = objects.object_by_id(self.object_id)
        old_style = obj.element.get("style", "")
        kept = [part for part in old_style.split(";")
                if part.strip() and part.split(":", 1)[0].strip() not in {"fill", "stroke", "fill-opacity"}]
        objects.document.set_attr(obj.element, "style", ";".join(kept + [shape_style(obj.layer.path[0], self.value)]))
        objects.document.set_attr(obj.element, "data-rwrmap-value", str(self.value))
        return ChangeSet(changed=(self.object_id,))
