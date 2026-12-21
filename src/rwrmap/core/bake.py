"""烘焙管线：从 objects.svg 生成引擎要读的那套 PNG。"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Protocol

from lxml import etree
from PIL import Image, ImageChops, ImageFilter, ImageOps

from rwrmap.core.map_dir import MapDirectory
from rwrmap.core.svg_document import SvgDocument

INKSCAPE_NS = "http://www.inkscape.org/namespaces/inkscape"
LABEL_ATTR = f"{{{INKSCAPE_NS}}}label"
GROUPMODE_ATTR = f"{{{INKSCAPE_NS}}}groupmode"

#: 栅格化导出的中间图边长（= SVG 页面尺寸）
DEFAULT_EXPORT_SIZE = 2048

#: 没有 process.bat 时的默认模糊半径。官方各图 2~6 不等，2 是最常见的取值。
DEFAULT_BLUR_RADIUS = 2.0


#: （8 张图是 sand+grass+asphalt+road，4 张是 grass+sand+asphalt+road，
#: 还有 rocky_mountain 打头、grass+wheat+burned_ground+road 的），
#: 所以优先读本图的 process_post.bat。
DEFAULT_COMBINED_CHANNELS = ("grass", "sand", "asphalt", "road")


class Rasterizer(Protocol):
    """把 SVG 字节渲染成 RGBA 图像。实现见 :mod:`rwrmap.ui.rasterize`。"""

    def render(self, svg: bytes, size: int) -> Image.Image:  # pragma: no cover
        ...


class BakeError(RuntimeError):
    """烘焙过程中的致命错误。"""


# 配方：优先读本图的 process.bat


@dataclass
class SplatRecipe:
    """一个 splat 图层的烘焙参数。"""

    layer: str
    output: str
    #: 模糊半径。对应 ImageMagick ``-gaussian-blur RxS`` 里的 **R**，

    blur_radius: float = DEFAULT_BLUR_RADIUS
    #: 是否 ``-negate``（map11 的 alpha_blood 就要反相）
    negate: bool = False


@dataclass
class CombineRecipe:
    """把若干灰度图打包进 RGBA 通道的一步（对应 ``-channel RGBA -combine``）。"""

    inputs: list[str]
    output: str


@dataclass
class BakeRecipe:
    """一张地图的烘焙配方。"""

    splats: list[SplatRecipe] = field(default_factory=list)
    combines: list[CombineRecipe] = field(default_factory=list)
    heightmap_size: int | None = None
    heightmap_output: str = "terrain5_heightmap.png"
    #: process.bat 里那些不是 splat 的转换（如 map_view → map.png）
    extras: dict[str, str] = field(default_factory=dict)
    #: 来源：``process.bat`` 或 ``defaults``
    source: str = "defaults"

    def splat_for(self, layer: str) -> SplatRecipe | None:
        for recipe in self.splats:
            if recipe.layer == layer:
                return recipe
        return None


_CONVERT_RE = re.compile(
    r"_rwr_(?P<layer>\w+)\.png(?P<opts>.*?)\s+(?:PNG\d+:)?(?P<out>\S+\.png)\s*$", re.IGNORECASE
)
_BLUR_RE = re.compile(r"-gaussian-blur\s+([\d.]+)x[\d.]+")
_RESIZE_RE = re.compile(r"-resize\s+(\d+)x(\d+)")
_COMBINE_IN_RE = re.compile(r"(\S+\.png)\s+-colorspace", re.IGNORECASE)
_COMBINE_OUT_RE = re.compile(r"(?:PNG\d+:)?(\S+\.png)\s*$", re.IGNORECASE)


def parse_process_post_bat(text: str) -> list[CombineRecipe]:
    """从 ``process_post.bat`` 读出打包顺序。**逐图不同，不能写死。**"""
    recipes: list[CombineRecipe] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.lower().startswith("rem") or "-combine" not in stripped:
            continue
        inputs = _COMBINE_IN_RE.findall(stripped)
        output = _COMBINE_OUT_RE.search(stripped)
        if inputs and output:
            recipes.append(CombineRecipe(inputs=inputs, output=output.group(1)))
    return recipes


def parse_process_bat(text: str) -> BakeRecipe:
    """从 ``process.bat`` 里读出每个图层的输出名与模糊参数。

    官方脚本就是每张图的配方，逐图不同——写死会烘出与原图不一致的 splat。
    """
    recipe = BakeRecipe(source="process.bat")
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.lower().startswith("rem"):
            continue
        match = _CONVERT_RE.search(stripped)
        if not match:
            continue
        layer, opts, output = match.group("layer"), match.group("opts"), match.group("out")

        if layer == "height":
            size = _RESIZE_RE.search(opts)
            if size:
                recipe.heightmap_size = int(size.group(1))
            recipe.heightmap_output = output
            continue

        if not layer.startswith("alpha_"):
            # map_view 之类不是 splat，交给 process_map_view 那条线
            recipe.extras[layer] = output
            continue

        blur = _BLUR_RE.search(opts)
        recipe.splats.append(
            SplatRecipe(
                layer=layer,
                output=output,
                blur_radius=float(blur.group(1)) if blur else 0.0,
                negate="-negate" in opts,
            )
        )
    return recipe


def _png_path(directory: Path, name: str) -> Path:
    """配方只接受本目录 PNG 文件名。跨平台拒绝路径、设备名和链接。"""
    from pathlib import PureWindowsPath

    win = PureWindowsPath(name)
    if (not name or name in (".", "..") or win.name != name or win.drive
            or win.is_reserved() or any(c in name for c in '/\\\\:*?"<>|')
            or any(ord(c) < 32 for c in name) or win.suffix.lower() != ".png"):
        raise BakeError(f"无效的烘焙文件名 {name!r}，仅允许同目录 PNG 文件")
    path = directory / name
    if (path.is_symlink() or path.is_junction()
            or path.resolve().parent != directory.resolve()
            or (path.exists() and (not path.is_file() or path.stat().st_nlink > 1))):
        raise BakeError(f"烘焙文件必须是本目录普通文件：{name!r}")
    return path


def _check_recipe_paths(recipe, source, target, map_view):
    names = [r.output for r in recipe.splats] + [recipe.heightmap_output]
    for combo in recipe.combines:
        for channel in combo.inputs:
            _png_path(source, channel)
        names.append(combo.output)
    if map_view:
        names.append("map.png")
    for name in names:
        _png_path(target, name)


def load_recipe(map_dir: MapDirectory, *, svg_bytes: bytes | None = None) -> BakeRecipe:
    """取本图的烘焙配方；没有 process.bat 就按 SVG 图层与 terrain.cfg 推默认值。"""
    script = map_dir.path / "process.bat"
    recipe: BakeRecipe | None = None
    if script.is_file():
        parsed = parse_process_bat(script.read_text(encoding="utf-8", errors="replace"))
        if parsed.splats or parsed.heightmap_size:
            if parsed.heightmap_size is None:
                parsed.heightmap_size = map_dir.terrain.page_size
            recipe = parsed

    if recipe is None:
        recipe = BakeRecipe(source="defaults")
        recipe.heightmap_size = map_dir.terrain.page_size
        for label in sorted(alpha_layer_labels(map_dir, svg_bytes=svg_bytes)):
            material = label[len("alpha_") :]
            if material == "dirt_effect":
                recipe.splats.append(SplatRecipe(label, "effect_alpha_dirt.png", 0.0))
            else:
                recipe.splats.append(
                    SplatRecipe(label, f"terrain5_alpha_{material}.png", DEFAULT_BLUR_RADIUS)
                )

    post = map_dir.path / "process_post.bat"
    if post.is_file():
        recipe.combines = parse_process_post_bat(
            post.read_text(encoding="utf-8", errors="replace")
        )
    if not recipe.combines:
        from rwrmap.core.objects_svg import ObjectsSvg
        from rwrmap.core.terrain_materials import terrain_layers
        objects = (ObjectsSvg.from_bytes(svg_bytes) if svg_bytes is not None else map_dir.load_objects())
        declared = [entry.alpha for entry in terrain_layers(objects) if entry.alpha]
        outputs = {s.output for s in recipe.splats}
        # 缺失矢量源的通道仍要参与打包，否则局部修改会留下陈旧 combined。
        outputs.update(f"terrain5_alpha_{m}.png" for m in map_dir.splat_alphas)
        inputs = [
            f"terrain5_alpha_{m}.png"
            for m in DEFAULT_COMBINED_CHANNELS
            if f"terrain5_alpha_{m}.png" in outputs
        ]
        if declared:
            inputs = declared[:4]
        if inputs:
            recipe.combines = [CombineRecipe(inputs, "terrain5_combined_alpha.png")]
    return recipe


def alpha_layer_labels(map_dir: MapDirectory, *, svg_bytes: bytes | None = None) -> list[str]:
    """objects.svg 里所有 ``alpha_*`` 图层的名字。"""
    document = (SvgDocument.from_bytes(svg_bytes) if svg_bytes is not None
                else SvgDocument.load(map_dir.objects_svg_path))
    return [
        label
        for element in document.elements()
        if element.get(GROUPMODE_ATTR) == "layer"
        and (label := element.get(LABEL_ATTR))
        and label.startswith("alpha_")
    ]


# 按图层栅格化


SVG_NS = "http://www.w3.org/2000/svg"
FLOWROOT_TAG = f"{{{SVG_NS}}}flowRoot"


def count_flowroot(document: SvgDocument) -> int:

    return sum(1 for e in document.elements() if e.tag == FLOWROOT_TAG)


#: 烘焙管线自己会读的图层前缀/名字。**这是"哪些图层不是游戏物件"的唯一事实来源**：
#: 下面 export_layers 的每一处调用都取自这里，预览也用它来判定。
#:

#: （map_view_* 共 6700+ 物件、alpha_* 合计 3400+），也就是引擎根本不加载它们——
#: 它们是拿来栅格化成 splat / 高度图 / map.png 的。把它们当游戏物件画出来，

BAKE_ONLY_PREFIXES = ("map_view", "alpha_")
BAKE_ONLY_NAMES = frozenset({"height", "dirt", "grid"})


def is_bake_only_layer(label: str) -> bool:
    """这个根图层是不是只给烘焙用的。"""
    base = label.split(".")[0]
    return base in BAKE_ONLY_NAMES or base.startswith(BAKE_ONLY_PREFIXES)


def isolate_layers(
    document: SvgDocument, visible: Iterable[str], *, hide_flowroot: bool = True
) -> bytes:
    """只让指定的顶层图层可见，返回改好的 SVG 字节。"""
    wanted = set(visible)
    for element in document.elements():
        if hide_flowroot and element.tag == FLOWROOT_TAG:
            document.set_attr(element, "style", "display:none")
            continue
        if element.get(GROUPMODE_ATTR) != "layer":
            continue
        label = element.get(LABEL_ATTR)
        style = element.get("style") or ""
        kept = ";".join(
            part
            for part in style.split(";")
            if part.strip() and not part.strip().startswith(("display:", "opacity:"))
        )
        wanted_style = "display:inline;opacity:1" if label in wanted else "display:none"
        document.set_attr(element, "style", f"{kept};{wanted_style}" if kept else wanted_style)
    return document.to_bytes()


def export_layers(
    map_dir: MapDirectory,
    labels: Iterable[str],
    rasterizer: Rasterizer,
    *,
    size: int = DEFAULT_EXPORT_SIZE,
    svg_bytes: bytes | None = None,
    document: SvgDocument | None = None,
    cache: dict | None = None,
) -> Image.Image:
    """把指定图层单独渲染成一张 RGBA 图（相当于官方的 ``_rwr_<label>.png``）。"""
    if document is not None:
        if cache is None:
            return rasterizer.render(isolated_svg(document, labels), size)
        # 每组图层只留最近一份：同层一改旧键就不会再命中，内存按图层数封顶

        slot = tuple(labels)
        key = layer_raster_key(document, slot, size)
        entry = cache.get(slot)
        if entry is not None and entry[0] == key:
            return entry[1].copy()
        image = rasterizer.render(isolated_svg(document, slot), size)
        cache[slot] = (key, image.copy())
        return image
    document = (SvgDocument.from_bytes(svg_bytes) if svg_bytes is not None
                else SvgDocument.load(map_dir.objects_svg_path))
    return rasterizer.render(isolate_layers(document, labels), size)


_REF_RE = re.compile(rb'url\(\s*(?:[\'"]|&quot;)?#([^)\s\'"&]+)|href="#([^"]+)"')
_ID_RE = re.compile(rb'\sid="([^"]+)"')


def layer_raster_key(document: SvgDocument, labels: Iterable[str], size: int) -> bytes | None:
    """图层栅格缓存键：根元素属性 + 非图层的根子元素（defs 等）+ 目标图层子树 + 尺寸。

    隔离渲染时其余图层都是 display:none，不影响像素；但目标图层可能通过
    ``url(#…)`` / ``href="#…"`` 引用别的图层里的元素（滤镜、渐变、use），
    这些被引用元素的字节也并入键，否则别层一改就会给出陈旧预览。
    """
    wanted = set(labels)
    root = document.root
    parts = [str(size).encode(), repr(sorted(root.attrib.items())).encode()]
    layer_bytes, other_bytes = [], []
    for child in root:
        if not isinstance(child.tag, str):
            continue
        is_layer = child.get(GROUPMODE_ATTR) == "layer"
        if is_layer and child.get(LABEL_ATTR) not in wanted:
            continue
        data = etree.tostring(child)
        (layer_bytes if is_layer else other_bytes).append(data)
    known = set()
    for data in layer_bytes + other_bytes:
        known.update(_ID_RE.findall(data))
    # 引用到本层与 defs 之外的 id：把定义元素（在别的图层里）的字节并入键；
    # 文档里根本没有定义的悬空引用记成 missing 标记——以后谁补上这个 id，键就会变。
    # 被引用元素自己还可能引用别处（克隆的克隆、跨层渐变链）：按引用闭包追到底，带环保护。
    pending = sorted({(a or b) for data in layer_bytes for a, b in _REF_RE.findall(data)} - known)
    visited = set(known)
    while pending:
        ref = pending.pop(0)
        if ref in visited:
            continue
        visited.add(ref)
        target = document.find_by_id(ref.decode("utf-8", "replace"))
        data = etree.tostring(target, with_tail=False) if target is not None else b"missing"
        parts.append(b"\x00REF\x00" + ref + b"\x00" + data)
        if target is not None:
            pending.extend(sorted({(a or b) for a, b in _REF_RE.findall(data)} - visited))
    parts += other_bytes + [b"\x00LAYER\x00" + d for d in layer_bytes]
    return hashlib.sha1(b"\x00".join(parts)).digest()


def isolated_svg(document: SvgDocument, labels: Iterable[str]) -> bytes:
    """在已解析的文档上做 :func:`isolate_layers`，取字节后回滚到原状态。

    与"重新解析再隔离"逐字节相同：两者都从同一份改动集出发、登记同样的区间替换。
    """
    touched = [el for el in document.elements()
               if el.tag == FLOWROOT_TAG or el.get(GROUPMODE_ATTR) == "layer"]
    checkpoint = document.checkpoint(touched)
    try:
        return isolate_layers(document, labels)
    finally:
        document.restore(checkpoint)


def export_layers_matching(
    map_dir: MapDirectory,
    predicate,
    rasterizer: Rasterizer,
    *,
    size: int = DEFAULT_EXPORT_SIZE,
) -> Image.Image:
    """按谓词挑图层再渲染（map_view 那几步要"所有 layer* 图层"）。"""
    document = SvgDocument.load(map_dir.objects_svg_path)
    labels = [
        label
        for element in document.elements()
        if element.get(GROUPMODE_ATTR) == "layer"
        and (label := element.get(LABEL_ATTR))
        and predicate(label)
    ]
    return rasterizer.render(isolate_layers(document, labels), size)


# process：splat 与高度图


def bake_splat(
    source: Image.Image, blur_radius: float, *, negate: bool = False
) -> Image.Image:
    """``-alpha extract -depth 8 -gaussian-blur RxS`` 的等价实现。"""
    alpha = source.convert("RGBA").getchannel("A")
    if blur_radius > 0:
        alpha = alpha.filter(ImageFilter.BoxBlur(blur_radius))
    if negate:
        alpha = ImageOps.invert(alpha)
    return alpha


def bake_heightmap(source: Image.Image, size: int) -> Image.Image:
    """``-type Grayscale -resize NxN -depth 8``。"""
    grey = source.convert("RGB").convert("L")
    if grey.size != (size, size):
        grey = grey.resize((size, size), Image.LANCZOS)
    return grey


def combine_alpha(channels: list[Image.Image]) -> Image.Image:
    """把 3~4 张灰度图打包成 RGBA。"""
    if not 3 <= len(channels) <= 4:
        raise BakeError(f"combined_alpha 需要 3~4 个通道，给了 {len(channels)} 个")
    size = channels[0].size
    normalized = [
        (c if c.size == size else c.resize(size, Image.LANCZOS)).convert("L")
        for c in channels
    ]
    if len(normalized) == 4:
        normalized[3] = ImageOps.invert(normalized[3])
    else:
        normalized.append(Image.new("L", size, 255))
    return Image.merge("RGBA", normalized)


# process_map_view：那张标签地图


def color_lookup(source: Image.Image, lookup: Image.Image) -> Image.Image:
    """ImageMagick 的 ``-clut``：把灰度值当索引去查一张颜色表。

    官方那三张查找表都是 256×256、**沿 y 轴变化**（water 表 y=0 是海蓝、y>0 是白，
    正好对应"海拔 0 即水面"）。按 x 取会得到一张纯色表，海面就画不出来了。
    """
    rgba = lookup.convert("RGBA")
    if rgba.height > 1:
        column = rgba.resize((1, 256), Image.LANCZOS)
        pixels = [column.getpixel((0, i)) for i in range(256)]
    else:
        row = rgba.resize((256, 1), Image.LANCZOS)
        pixels = [row.getpixel((i, 0)) for i in range(256)]
    grey = source.convert("L")
    bands = [
        grey.point([pixels[i][channel] for i in range(256)]) for channel in range(4)
    ]
    return Image.merge("RGBA", bands)


def desaturate(image: Image.Image) -> Image.Image:
    """``-modulate 100,0``：饱和度归零但保留 alpha。"""
    rgba = image.convert("RGBA")
    grey = rgba.convert("L").convert("RGB")
    grey.putalpha(rgba.getchannel("A"))
    return grey


def _over(background: Image.Image, foreground: Image.Image) -> Image.Image:
    return Image.alpha_composite(background.convert("RGBA"), foreground.convert("RGBA"))


def _multiply(a: Image.Image, b: Image.Image) -> Image.Image:
    return ImageChops.multiply(a.convert("RGBA"), b.convert("RGBA"))


# 编排


@dataclass
class BakeResult:
    """一次烘焙的产物与过程记录。"""

    written: list[Path] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    recipe_source: str = "defaults"
    #: 中间产物，便于测试与排错（不落盘）
    intermediates: dict[str, Image.Image] = field(default_factory=dict)

    def names(self) -> list[str]:
        return [p.name for p in self.written]


def bake(
    map_dir: MapDirectory,
    rasterizer: Rasterizer,
    *,
    out_dir: str | os.PathLike[str] | None = None,
    size: int = DEFAULT_EXPORT_SIZE,
    splats: bool = True,
    heightmap: bool = True,
    combined: bool = True,
    map_view: bool = False,
    dry_run: bool = False,
    keep_intermediates: bool = False,
    svg_bytes: bytes | None = None,
    fallback_images: dict[str, Image.Image] | None = None,
    raster_cache: dict | None = None,
) -> BakeResult:
    """一键烘焙。``map_view`` 默认关闭——它只是标签地图，且步骤最多、最慢。"""
    target = Path(out_dir) if out_dir is not None else map_dir.path
    recipe = load_recipe(map_dir, svg_bytes=svg_bytes)
    _check_recipe_paths(recipe, map_dir.path, target, map_view)
    if not dry_run:
        target.mkdir(parents=True, exist_ok=True)
    result = BakeResult(recipe_source=recipe.source)
    source_doc = (SvgDocument.from_bytes(svg_bytes) if svg_bytes is not None
                  else SvgDocument.load(map_dir.objects_svg_path))
    source_labels = {el.get(LABEL_ATTR) for el in source_doc.root
                     if el.get(GROUPMODE_ATTR) == "layer"}
    # 编辑器补建源层时，底图已是烘焙产物，不能再次模糊或往返缩放。
    # 原 PNG 内嵌于 SVG；只处理其上方的新矢量，再在输出尺寸合成。
    import base64
    import io
    baselines = {}
    for layer in source_doc.root:
        for child in list(layer):
            if child.get("data-rwrmap-baseline") != "1":
                continue
            href = child.get("{http://www.w3.org/1999/xlink}href", "")
            if not href.startswith("data:image/png;base64,"):
                raise BakeError("地形底图不是内嵌 PNG，无法安全烘焙")
            with Image.open(io.BytesIO(base64.b64decode(href.split(",", 1)[1]))) as image:
                baselines[layer.get(LABEL_ATTR)] = image.copy()
            source_doc.remove_element(child)
    from rwrmap.core.height_paint import extract_patches, composite
    height_layer = next((el for el in source_doc.root if el.get(LABEL_ATTR) == "height"), None)
    patches = extract_patches(source_doc, height_layer) if height_layer is not None else []
    terrain_svg = source_doc.to_bytes()
    # 各层导出共用一次解析；没有内嵌底图（多数地图）时 source_doc 未改动，直接复用
    terrain_doc = source_doc if not source_doc.is_modified else SvgDocument.from_bytes(terrain_svg)

    def emit(name: str, image: Image.Image) -> None:
        if keep_intermediates:
            result.intermediates[name] = image
        if dry_run:
            result.skipped.append(name)
            return
        from rwrmap.core.recovery import atomic_write
        path = _png_path(target, name)
        stream = io.BytesIO()
        image.save(stream, format="PNG")
        atomic_write(path, stream.getvalue())
        result.written.append(path)

    baked: dict[str, Image.Image] = {}

    produced: dict[str, Image.Image] = {}

    if splats or combined:
        for splat in recipe.splats:
            if splat.layer not in source_labels:
                result.warnings.append(f"缺少 {splat.layer} 矢量源，保留原有 {splat.output}")
                continue
            source = export_layers(map_dir, [splat.layer], rasterizer, size=size,
                                   document=terrain_doc, cache=raster_cache)
            image = bake_splat(source, splat.blur_radius)
            baseline = baselines.get(splat.layer)
            if baseline is not None:
                alpha = baseline.convert("RGBA").getchannel("A")
                if alpha.size != image.size:
                    alpha = alpha.resize(image.size, Image.Resampling.LANCZOS)
                image = ImageChops.screen(alpha, image)
            if splat.negate:
                image = ImageOps.invert(image)
            produced[splat.output] = image
            if splats:
                emit(splat.output, image)

    if heightmap and "height" not in source_labels:
        result.warnings.append("缺少 height 矢量源，保留原高度图")
    elif heightmap:
        target_size = recipe.heightmap_size or map_dir.terrain.page_size
        if not target_size:
            result.warnings.append("terrain.cfg 缺 PageSize，跳过高度图")
        else:
            source = export_layers(map_dir, ["height"], rasterizer, size=size,
                                   document=terrain_doc, cache=raster_cache)
            baseline = baselines.get("height")
            if baseline is None:
                image = bake_heightmap(source, target_size)
            else:
                size_out = (target_size, target_size)
                background = baseline.convert("RGBA").resize(size_out, Image.Resampling.LANCZOS)
                overlay = source.convert("RGBA").resize(size_out, Image.Resampling.LANCZOS)
                image = Image.alpha_composite(background, overlay).convert("L")
            if patches:
                try:
                    image = composite(image, patches, source_doc.root, height_layer, rasterizer, size)
                except (ValueError, OSError, Image.DecompressionBombError) as error:
                    raise BakeError(f"高度图合成失败：{error}") from error
            emit(recipe.heightmap_output, image)

    if combined:
        for combo in recipe.combines:
            channels = []
            missing = []
            for name in combo.inputs:
                image = produced.get(name)
                if image is None:
                    image = (fallback_images or {}).get(name)
                if image is None:
                    path = _png_path(map_dir.path, name)
                    if path.is_file():
                        image = Image.open(path).convert("L")
                    else:
                        missing.append(name)
                        continue
                channels.append(image)
            if missing:
                result.warnings.append(
                    f"{combo.output} 未生成：缺少 {', '.join(missing)}"
                )
                continue
            try:
                emit(combo.output, combine_alpha(channels))
            except BakeError as exc:
                result.warnings.append(f"{combo.output} 未生成：{exc}")

        packed = {
            name
            for combo in recipe.combines
            if combo.output == "terrain5_combined_alpha.png"
            for name in combo.inputs
        }
        extra = sorted(
            s.output
            for s in recipe.splats
            if s.output.startswith("terrain5_alpha_") and s.output not in packed
        )
        if extra:

            # 引擎会回退到多 pass 渲染（性能提示，不是错误）
            result.warnings.append(
                f"本图有 {len(recipe.splats)} 个 splat，combined_alpha 只能装 4 个；"
                f"{', '.join(extra)} 未打包，引擎会回退多 pass 渲染"
            )

    if map_view:
        flow = count_flowroot(SvgDocument.load(map_dir.objects_svg_path))
        if flow:
            result.warnings.append(
                f"objects.svg 里有 {flow} 个 Inkscape flowRoot 文本框，"
                "QSvgRenderer 认不出来，map.png 里这些文字会缺失；"
                "在 Inkscape 里把它们转成普通文本或路径即可"
            )
        try:
            emit("map.png", bake_map_view(map_dir, rasterizer, size=size))
        except BakeError as exc:
            result.warnings.append(f"map.png 未生成：{exc}")

    return result


def bake_map_view(
    map_dir: MapDirectory, rasterizer: Rasterizer, *, size: int = DEFAULT_EXPORT_SIZE
) -> Image.Image:
    """复刻 ``process_map_view.bat``：等高线 + 水面 + 树林 + 路面 + 物件。"""

    def lookup(name: str) -> Image.Image:
        path = _png_path(map_dir.path, name)
        if not path.is_file():
            raise BakeError(f"缺少查找表 {name}")
        return Image.open(path).copy()

    height = export_layers(map_dir, ["height"], rasterizer, size=size)
    big_height = height.convert("RGB").convert("L").resize((size * 2, size * 2), Image.LANCZOS)

    isoline = color_lookup(big_height, lookup("map_view_isoline_lookup.png")).resize(
        (size, size), Image.LANCZOS
    )
    water = color_lookup(big_height, lookup("map_view_water_lookup.png")).resize(
        (size, size), Image.LANCZOS
    )
    composed = _multiply(isoline, water)

    decoration = export_layers(map_dir, ["map_view_decoration"], rasterizer, size=size)
    composed = _over(composed, decoration)

    woods = export_layers_matching(
        map_dir, lambda l: l.startswith("woods_") or l.startswith("layer"), rasterizer, size=size
    )
    grey_woods = woods.convert("RGBA").getchannel("A")
    blurred = grey_woods.filter(ImageFilter.GaussianBlur(20))
    woods_mask = ImageOps.invert(
        color_lookup(blurred, lookup("map_view_woods_lookup.png")).convert("L")
    )
    pattern = lookup("map_view_woods_pattern.png").convert("RGBA").resize((size, size))
    white = lookup("map_view_tile_white.png").convert("RGBA")
    white = _tile(white, size)
    composed_woods = Image.composite(pattern, white, woods_mask)
    composed = _multiply(composed, composed_woods)

    for material in ("asphalt", "road"):
        alpha_layer = f"alpha_{material}"
        tile_name = f"map_view_tile_{material}.png"
        if not (map_dir.path / tile_name).is_file():
            continue
        mask = export_layers(map_dir, [alpha_layer], rasterizer, size=size)
        mask = mask.convert("RGBA").getchannel("A")
        tile = _tile(lookup(tile_name).convert("RGBA"), size)
        composed = Image.composite(tile, composed.convert("RGBA"), mask)

    bases = export_layers(map_dir, ["map_view_bases"], rasterizer, size=size)
    composed = _over(composed, bases)

    objects = export_layers_matching(
        map_dir,
        lambda l: l in ("objects", "walls", "rocks") or l.startswith("layer"),
        rasterizer,
        size=size,
    )
    return _over(composed, desaturate(objects)).convert("RGBA")


def _tile(tile: Image.Image, size: int) -> Image.Image:
    """把小块贴图平铺到目标尺寸。"""
    if tile.size == (size, size):
        return tile
    out = Image.new("RGBA", (size, size))
    for x in range(0, size, tile.width):
        for y in range(0, size, tile.height):
            out.paste(tile, (x, y))
    return out
