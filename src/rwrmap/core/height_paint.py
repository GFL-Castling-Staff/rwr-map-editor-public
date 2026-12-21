"""原生分辨率灰度笔刷和高度图导入。每笔存一张裁至影响范围的透明 PNG。"""

import base64
import io
import math
from pathlib import Path

from lxml import etree
from PIL import Image, ImageDraw

from rwrmap.core.terrain_shapes import _CreateShape, _baseline, _new_id
from rwrmap.core.transform import parse_transform

MARK = "data-rwrmap-height-patch"
PREFIX = "terrain_raster_"


def resolution(map_dir):
    from rwrmap.core.bake import load_recipe
    size = load_recipe(map_dir).heightmap_size or map_dir.terrain.page_size
    if not size or not 2 <= size <= 4097 or not map_dir.world_size:
        raise ValueError("高度图需要有效世界尺寸和 2–4097 的输出边长")
    return size


def import_png(path, size):
    with Image.open(Path(path)) as image:
        if image.format != "PNG" or image.mode not in ("L", "I;16", "I", "1"):
            raise ValueError("仅接受 8 或 16 位灰度 PNG")
        if max(image.size) > 8192 or image.width != image.height:
            raise ValueError("请输入边长不超过 8192 的正方形高度图")
        if image.mode in ("I", "I;16"):
            grey = image.convert("F").point(lambda x: x / 257 + 0.5).convert("L")
        else:
            grey = image.convert("L")
        return grey.resize((size, size), Image.Resampling.LANCZOS).convert("RGBA")


def paint(session, map_dir, points, radius, value, *, baseline_pngs=None):
    size = resolution(map_dir)
    w, h = map_dir.world_size
    if not (points and 0.1 <= radius <= 256 and type(value) is int and 0 <= value <= 255):
        raise ValueError("笔刷需要有效轨迹、半径 0.1–256 米和灰度 0–255")
    if any(not (0 <= x <= w and 0 <= y <= h) for x, y in points):
        raise ValueError("笔刷轨迹须位于地图范围内")
    coords = [(round(x * (size-1) / w), round(y * (size-1) / h)) for x, y in points]
    r = max(1, round(radius * (size-1) / w))
    mask = Image.new("L", (size, size))
    draw = ImageDraw.Draw(mask)
    if len(coords) > 1:
        draw.line(coords, fill=255, width=2*r+1, joint="curve")
    for x, y in (coords[0], coords[-1]):
        draw.ellipse((x-r, y-r, x+r, y+r), fill=255)
    bounds = mask.getbbox()
    patch = Image.new("RGBA", mask.crop(bounds).size, (value, value, value, 255))
    patch.putalpha(mask.crop(bounds))
    return append_patch(session, map_dir, patch, bounds[:2], size, baseline_pngs)


def append_patch(session, map_dir, patch, xy, size, baseline_pngs=None):
    objects = session.objects
    layer = objects.layer_by_path(("height",))
    if layer and layer.element.getparent() is not objects.document.root:
        raise ValueError("高度图层必须位于顶层")
    matrix = layer.ctm if layer else parse_transform(objects.document.root.get("transform"))
    inverse = " ".join(map(str, matrix.inverse().as_tuple()))
    w, h = map_dir.world_size
    stream = io.BytesIO()
    patch.save(stream, "PNG")
    data = base64.b64encode(stream.getvalue()).decode("ascii")
    oid = _new_id(objects, PREFIX)
    x, y = xy
    xml = (f'<image id="{oid}" {MARK}="{x} {y} {size}" transform="matrix({inverse})" '
           f'x="{2*w*x/size}" y="{2*h*y/size}" width="{2*w*patch.width/size}" '
           f'height="{2*h*patch.height/size}" preserveAspectRatio="none" '
           f'xmlns:xlink="http://www.w3.org/1999/xlink" xlink:href="data:image/png;base64,{data}"/>')
    base = "" if layer else _baseline(map_dir, "height", objects, baseline_pngs)
    command = _CreateShape("height", oid, xml, base, raster=True)
    command.label = "导入高度图" if patch.size == (size, size) else "高度笔刷"
    session.execute(command)
    return oid


def extract_patches(document, layer):
    """依次取出笔刷和其后新画的路径。原矢量源仍走原烘焙，避免重复滤波。"""
    children = list(layer)
    at = next((i for i, child in enumerate(children) if child.get(MARK)), None)
    if at is None:
        return []
    tail = children[at:]
    if any(not (child.get(MARK) or child.get("data-rwrmap-terrain") == "1") for child in tail):
        return []  # 其他编辑器插入复杂元素后仍使用标准 SVG 绘制顺序
    result = []
    for child in tail:
        if child.get(MARK):
            result.append(child)
        else:
            if not result or not isinstance(result[-1], list):
                result.append([])
            result[-1].append(child)
        document.remove_element(child)
    return result


def composite(image, layers, root, layer, rasterizer, size):
    """栅格按目标像素精确放置。相邻新矢量合并为一次透明渲染。"""
    result = image.convert("RGBA")
    for item in layers:
        if isinstance(item, list):
            svg = etree.Element(root.tag, attrib=root.attrib, nsmap=root.nsmap)
            group = etree.SubElement(svg, layer.tag)
            if layer.get("transform"):
                group.set("transform", layer.get("transform"))
            for child in item:
                group.append(child)
            rgba = rasterizer.render(etree.tostring(svg), size).convert("RGBA")
            result.alpha_composite(rgba.resize(result.size, Image.Resampling.LANCZOS))
            continue
        x, y, edge = map(int, item.get(MARK).split())
        href = item.get("{http://www.w3.org/1999/xlink}href", "")
        prefix = "data:image/png;base64,"
        if edge != result.width or min(x, y) < 0 or not href.startswith(prefix):
            raise ValueError("高度笔刷尺寸或数据无效，已中止烘焙")
        with Image.open(io.BytesIO(base64.b64decode(href[len(prefix):], validate=True))) as patch:
            if patch.format != "PNG" or x+patch.width > edge or y+patch.height > edge:
                raise ValueError("高度笔刷越界")
            result.alpha_composite(patch.convert("RGBA"), (x, y))
    return result.convert("L")
