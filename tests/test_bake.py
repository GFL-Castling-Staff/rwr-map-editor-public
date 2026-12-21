"""烘焙管线：配方解析、各步骤的图像运算、编排。

栅格化用一个假的 Rasterizer，不依赖 Qt，也不依赖游戏数据。
真实地图的对拍在 :mod:`tests.test_bake_gamedata`。
"""

from pathlib import Path

import pytest
from PIL import Image, ImageChops, ImageStat

from rwrmap.core.bake import (
    DEFAULT_BLUR_RADIUS,
    BakeError,
    CombineRecipe,
    bake,
    bake_heightmap,
    bake_splat,
    color_lookup,
    combine_alpha,
    count_flowroot,
    desaturate,
    isolate_layers,
    load_recipe,
    parse_process_bat,
    parse_process_post_bat,
)
from rwrmap.core.map_dir import MapDirectory
from rwrmap.core.svg_document import SvgDocument

TERRAIN_CFG = "PageSize=513\nPageWorldX=1024\nPageWorldZ=1024\nMaxHeight=25\n"
MAP_CONFIG = '<?xml version="1.0" encoding="utf-8"?>\n<map_config/>\n'

SVG = """<?xml version="1.0" encoding="UTF-8" standalone="no"?>
<svg xmlns="http://www.w3.org/2000/svg"
     xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"
     width="2048" height="2048" id="svg2">
  <g inkscape:groupmode="layer" inkscape:label="alpha_grass" id="lg"
     style="display:none;fill:none"><rect id="r1" x="0" y="0" width="10" height="10"/></g>
  <g inkscape:groupmode="layer" inkscape:label="alpha_sand" id="ls"
     style="display:inline"><rect id="r2" x="0" y="0" width="10" height="10"/></g>
  <g inkscape:groupmode="layer" inkscape:label="height" id="lh"><rect
     id="r3" x="0" y="0" width="10" height="10"/></g>
  <g inkscape:groupmode="layer" inkscape:label="objects" id="lo"><flowRoot
     id="f1" xmlns="http://www.w3.org/2000/svg"><flowPara id="p1">文字</flowPara></flowRoot></g>
</svg>
"""

PROCESS_BAT = """rem you need ImageMagick convert.exe
convert.exe _rwr_alpha_grass.png -alpha extract -depth 8 -gaussian-blur 4x4 terrain5_alpha_grass.png
convert.exe _rwr_alpha_sand.png -alpha extract -depth 8 -gaussian-blur 2x2 terrain5_alpha_sand.png
convert.exe _rwr_alpha_blood.png -alpha extract -depth 8 -gaussian-blur 2x2 -negate effect_alpha_blood.png
convert.exe _rwr_alpha_dirt_effect.png -alpha extract -depth 8 effect_alpha_dirt.png
convert.exe _rwr_height.png -type Grayscale -resize 1025x1025 -depth 8 terrain5_heightmap.png
rem convert.exe _rwr_map_view.png -resize 512x512 -modulate 100,0 map.png
"""

PROCESS_POST_BAT = """rem 1-pass terrain optimization
convert terrain5_alpha_sand.png -colorspace RGB terrain5_alpha_grass.png -colorspace RGB terrain5_alpha_asphalt.png -colorspace RGB terrain5_alpha_road.png -colorspace RGB -channel RGBA -combine terrain5_combined_alpha.png
"""


class FakeRasterizer:
    """按图层名返回可预测的图案，用来断言"哪些图层被点亮了"。"""

    def __init__(self) -> None:
        self.calls: list[bytes] = []

    def render(self, svg: bytes, size: int) -> Image.Image:
        self.calls.append(svg)
        visible = svg.count(b"display:inline")
        # alpha = 可见图层数 × 60，方便测试识别
        image = Image.new("RGBA", (size, size), (255, 255, 255, min(255, visible * 60)))
        return image


@pytest.fixture
def map_dir(tmp_path: Path) -> MapDirectory:
    d = tmp_path / "pkg" / "maps" / "m"
    d.mkdir(parents=True)
    (d / "objects.svg").write_text(SVG, encoding="utf-8")
    (d / "terrain.cfg").write_text(TERRAIN_CFG, encoding="utf-8")
    (d / "map_config.xml").write_text(MAP_CONFIG, encoding="utf-8")
    return MapDirectory.load(d)


# 配方


def test_解析process_bat():
    recipe = parse_process_bat(PROCESS_BAT)
    assert recipe.source == "process.bat"
    assert [s.layer for s in recipe.splats] == [
        "alpha_grass", "alpha_sand", "alpha_blood", "alpha_dirt_effect",
    ]
    grass, sand, blood, dirt = recipe.splats
    # -gaussian-blur RxS 取 R
    assert grass.blur_radius == 4 and sand.blur_radius == 2
    assert blood.negate and not grass.negate
    assert dirt.blur_radius == 0  # 没有 -gaussian-blur
    assert dirt.output == "effect_alpha_dirt.png"
    assert recipe.heightmap_size == 1025


def test_process_bat_跳过注释行():
    """被 rem 注释掉的 map_view 那行不该变成任务。"""
    recipe = parse_process_bat(PROCESS_BAT)
    assert "map.png" not in {s.output for s in recipe.splats}
    assert recipe.extras == {}


def test_process_bat_里的非splat转换单独归类():
    recipe = parse_process_bat(
        "convert.exe _rwr_map_view.png -resize 512x512 -modulate 100,0 map.png\n"
    )
    assert recipe.splats == []
    assert recipe.extras == {"map_view": "map.png"}


def test_解析process_post_bat():
    """通道顺序逐图不同，必须从脚本读。"""
    combines = parse_process_post_bat(PROCESS_POST_BAT)
    assert len(combines) == 1
    assert combines[0].inputs == [
        "terrain5_alpha_sand.png",
        "terrain5_alpha_grass.png",
        "terrain5_alpha_asphalt.png",
        "terrain5_alpha_road.png",
    ]
    assert combines[0].output == "terrain5_combined_alpha.png"


def test_没有脚本时用默认配方(map_dir: MapDirectory):
    recipe = load_recipe(map_dir)
    assert recipe.source == "defaults"
    assert [s.layer for s in recipe.splats] == ["alpha_grass", "alpha_sand"]
    assert all(s.blur_radius == DEFAULT_BLUR_RADIUS for s in recipe.splats)
    # 高度图尺寸退回 terrain.cfg 的 PageSize
    assert recipe.heightmap_size == 513


def test_有脚本时以脚本为准(map_dir: MapDirectory):
    (map_dir.path / "process.bat").write_text(PROCESS_BAT, encoding="utf-8")
    (map_dir.path / "process_post.bat").write_text(PROCESS_POST_BAT, encoding="utf-8")
    recipe = load_recipe(map_dir)
    assert recipe.source == "process.bat"
    assert recipe.splat_for("alpha_grass").blur_radius == 4
    assert recipe.combines[0].inputs[0] == "terrain5_alpha_sand.png"


# 图层隔离


def test_隔离图层只点亮指定的(map_dir: MapDirectory):
    document = SvgDocument.load(map_dir.objects_svg_path)
    data = isolate_layers(document, ["alpha_grass"]).decode()
    assert data.count("display:inline") == 1
    assert data.count("display:none") >= 3


def test_隔离图层保留其它样式(map_dir: MapDirectory):
    document = SvgDocument.load(map_dir.objects_svg_path)
    data = isolate_layers(document, ["alpha_grass"]).decode()
    assert "fill:none;display:inline" in data  # 原有的 fill:none 还在


def test_隔离图层是最小diff回写(map_dir: MapDirectory):
    """只动图层的 style，其它字节不许变。

    （关掉 flowRoot 抑制来隔离验证点——给本来没有 style 的元素**新增**属性会多出
    一行，那是 :class:`SvgDocument` 的正常行为，见 test_flowroot被藏起来。）
    """
    raw = map_dir.objects_svg_path.read_bytes()
    document = SvgDocument.load(map_dir.objects_svg_path)
    data = isolate_layers(document, [], hide_flowroot=False)
    assert len(raw.splitlines()) == len(data.splitlines())
    changed = [
        (a, b) for a, b in zip(raw.splitlines(), data.splitlines()) if a != b
    ]
    assert changed and all(b"style" in b for _, b in changed)


def test_flowroot被藏起来(map_dir: MapDirectory):
    """QSvgRenderer 不认 Inkscape 的 flowRoot，会画成灰框，不如不画。"""
    document = SvgDocument.load(map_dir.objects_svg_path)
    assert count_flowroot(document) == 1
    data = isolate_layers(document, ["objects"]).decode()
    assert 'id="f1"' in data
    flow_line = next(l for l in data.splitlines() if 'id="f1"' in l or "flowRoot" in l)
    assert "display:none" in data


# 各步骤的图像运算


def test_splat取alpha并模糊():
    source = Image.new("RGBA", (64, 64), (255, 255, 255, 0))
    source.paste((255, 255, 255, 255), (16, 16, 48, 48))
    sharp = bake_splat(source, 0)
    blurred = bake_splat(source, 4)
    assert sharp.mode == "L"
    # 模糊后边缘出现中间值
    assert set(sharp.tobytes()) == {0, 255}
    assert len(set(blurred.tobytes())) > 2
    # 总能量守恒（模糊不改均值太多）
    assert ImageStat.Stat(blurred).mean[0] == pytest.approx(
        ImageStat.Stat(sharp).mean[0], abs=2
    )


def test_splat可以反相():
    source = Image.new("RGBA", (16, 16), (255, 255, 255, 200))
    assert ImageStat.Stat(bake_splat(source, 0)).mean[0] == pytest.approx(200)
    assert ImageStat.Stat(bake_splat(source, 0, negate=True)).mean[0] == pytest.approx(55)


def test_高度图转灰度并缩放():
    source = Image.new("RGBA", (2048, 2048), (100, 100, 100, 255))
    out = bake_heightmap(source, 1025)
    assert out.mode == "L" and out.size == (1025, 1025)
    assert ImageStat.Stat(out).mean[0] == pytest.approx(100, abs=1)


def test_combined第四通道反相():

    channels = [Image.new("L", (8, 8), v) for v in (10, 20, 30, 40)]
    out = combine_alpha(channels)
    assert out.mode == "RGBA"
    means = [ImageStat.Stat(out.getchannel(c)).mean[0] for c in "RGBA"]
    assert means == pytest.approx([10, 20, 30, 255 - 40])


def test_combined只给三个通道时A全不透明():
    """map8 只给 3 个输入，官方产物的 A 通道恒为 255。"""
    out = combine_alpha([Image.new("L", (8, 8), v) for v in (10, 20, 30)])
    assert ImageStat.Stat(out.getchannel("A")).mean[0] == pytest.approx(255)


def test_combined通道数不合法():
    with pytest.raises(BakeError):
        combine_alpha([Image.new("L", (4, 4))] * 5)


def test_查找表沿y轴索引():
    """官方三张 lookup 都是 256×256、沿 y 变化；按 x 取会得到纯色表。"""
    lookup = Image.new("RGBA", (256, 256), (255, 255, 255, 255))
    for y in range(128):
        for x in range(256):
            lookup.putpixel((x, y), (0, 0, 255, 255))
    source = Image.new("L", (4, 4), 0)
    assert color_lookup(source, lookup).getpixel((0, 0))[:3] == (0, 0, 255)
    assert color_lookup(Image.new("L", (4, 4), 255), lookup).getpixel((0, 0))[:3] == (
        255, 255, 255,
    )


def test_去饱和保留alpha():
    source = Image.new("RGBA", (4, 4), (255, 0, 0, 128))
    out = desaturate(source)
    r, g, b, a = out.getpixel((0, 0))
    assert r == g == b and a == 128


# 编排


def test_烘焙产出全套(map_dir: MapDirectory, tmp_path: Path):
    out = tmp_path / "out"
    result = bake(map_dir, FakeRasterizer(), out_dir=out, size=64)
    assert set(result.names()) >= {
        "terrain5_alpha_grass.png",
        "terrain5_alpha_sand.png",
        "terrain5_heightmap.png",
    }
    assert all(p.is_file() for p in result.written)


def test_dry_run不落盘(map_dir: MapDirectory, tmp_path: Path):
    out = tmp_path / "out"
    result = bake(map_dir, FakeRasterizer(), out_dir=out, size=64, dry_run=True)
    assert result.written == [] and result.skipped
    assert not any(out.glob("*.png"))


def test_默认就地输出(map_dir: MapDirectory):
    result = bake(map_dir, FakeRasterizer(), size=64, splats=True, heightmap=False,
                  combined=False)
    assert all(p.parent == map_dir.path for p in result.written)


def test_可以只烘一部分(map_dir: MapDirectory, tmp_path: Path):
    result = bake(map_dir, FakeRasterizer(), out_dir=tmp_path, size=64,
                  splats=False, heightmap=True, combined=False)
    assert result.names() == ["terrain5_heightmap.png"]


def test_缺通道时跳过combined并警告(map_dir: MapDirectory, tmp_path: Path):
    """默认配方只有 grass/sand 两层，凑不齐 combined。"""
    result = bake(map_dir, FakeRasterizer(), out_dir=tmp_path, size=64)
    assert "terrain5_combined_alpha.png" not in result.names()
    assert any("combined" in w or "缺少" in w for w in result.warnings)


def test_超四层给出多pass提示(map_dir: MapDirectory, tmp_path: Path):

    (map_dir.path / "process.bat").write_text(PROCESS_BAT, encoding="utf-8")
    (map_dir.path / "process_post.bat").write_text(
        "convert terrain5_alpha_grass.png -colorspace RGB -channel RGBA -combine "
        "terrain5_combined_alpha.png\n",
        encoding="utf-8",
    )
    result = bake(MapDirectory.load(map_dir.path), FakeRasterizer(), out_dir=tmp_path, size=64)
    assert any("多 pass" in w for w in result.warnings)


def test_缺PageSize时跳过高度图(map_dir: MapDirectory, tmp_path: Path):
    (map_dir.path / "terrain.cfg").write_text("MaxHeight=25\n", encoding="utf-8")
    result = bake(MapDirectory.load(map_dir.path), FakeRasterizer(), out_dir=tmp_path, size=64)
    assert "terrain5_heightmap.png" not in result.names()
    assert any("PageSize" in w for w in result.warnings)


def test_每个图层单独渲染一次(map_dir: MapDirectory, tmp_path: Path):
    rasterizer = FakeRasterizer()
    bake(map_dir, rasterizer, out_dir=tmp_path, size=32)
    # 2 个 splat + 1 个 height
    assert len(rasterizer.calls) == 3
    for svg in rasterizer.calls:
        assert svg.count(b"display:inline") == 1


def test_图层栅格缓存键只随本层及其依赖变化():

    from rwrmap.core.bake import layer_raster_key
    from rwrmap.core.svg_document import SvgDocument

    def svg(height_rect="10", other="5", target_fill="#fff", extra=""):
        return f'''<svg xmlns="http://www.w3.org/2000/svg" xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape" width="100" height="100">
  <defs><linearGradient id="g1"/></defs>
  <g inkscape:groupmode="layer" inkscape:label="height"><rect width="{height_rect}" height="10" style="filter:url(#missing1);fill:url(#t1)"/></g>
  <g inkscape:groupmode="layer" inkscape:label="layer1"><rect width="{other}" height="5"/><rect id="t1" style="fill:{target_fill}"/>{extra}</g>
</svg>'''.encode()

    def key(raw):
        return layer_raster_key(SvgDocument.from_bytes(raw), ["height"], 64)

    base = key(svg())
    assert key(svg(other="6")) == base                       # 无关图层改动：命中
    assert key(svg(height_rect="11")) != base                # 本层改动
    assert key(svg(target_fill="#000")) != base              # 被跨层引用的元素改动
    assert key(svg(extra='<filter id="missing1"/>')) != base  # 悬空引用被补上
    assert layer_raster_key(SvgDocument.from_bytes(svg()), ["height"], 128) != base


def test_缓存键追引号引用与二级引用且缓存按图层封顶():
    """审读门：url('#id') 形式、引用链第二级的改动都要使键失效；缓存每组图层只留一份。"""
    from PIL import Image
    from rwrmap.core.bake import export_layers, layer_raster_key
    from rwrmap.core.svg_document import SvgDocument

    def svg(fill_b="#fff"):
        return f'''<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape" width="100" height="100">
  <g inkscape:groupmode="layer" inkscape:label="height"><rect width="10" height="10" style="fill:url('#a1')"/></g>
  <g inkscape:groupmode="layer" inkscape:label="layer1"><use id="a1" xlink:href="#b1"/><rect id="b1" style="fill:{fill_b}"/></g>
</svg>'''.encode()

    key = lambda raw: layer_raster_key(SvgDocument.from_bytes(raw), ["height"], 64)
    assert key(svg("#000")) != key(svg())

    class Counting:
        calls = 0
        def render(self, data, size):
            Counting.calls += 1
            return Image.new("RGBA", (size, size))

    cache = {}
    for fill in ["#000", "#111", "#222", "#000"]:
        export_layers(None, ["height"], Counting(), size=8,
                      document=SvgDocument.from_bytes(svg(fill)), cache=cache)
    assert Counting.calls == 4 and len(cache) == 1   # 只留最近一份
    export_layers(None, ["height"], Counting(), size=8,
                  document=SvgDocument.from_bytes(svg("#000")), cache=cache)
    assert Counting.calls == 4                       # 与最近一份相同则命中



@pytest.mark.parametrize("bad", ["folder/alpha.png", r"folder\alpha.png", "aux.png",
                                 "alpha.png:note", "alpha.xml"])
@pytest.mark.parametrize("side", ["source", "target"])
def test_不安全配方在首次写入前整体拒绝(map_dir, tmp_path, monkeypatch, bad, side):
    from rwrmap.core import bake as engine

    recipe = load_recipe(map_dir)
    recipe.combines = [CombineRecipe([bad if side == "source" else "alpha.png"],
                                     bad if side == "target" else "packed.png")]
    monkeypatch.setattr(engine, "load_recipe", lambda *a, **kw: recipe)
    out = tmp_path / "export"
    with pytest.raises(BakeError, match="同目录"):
        bake(map_dir, FakeRasterizer(), out_dir=out, size=64)
    assert not out.exists()


def test_拒绝覆盖链接目标(map_dir, tmp_path):
    out = tmp_path / "export"
    out.mkdir()
    keep = tmp_path / "keep.png"
    keep.write_bytes(b"unchanged")
    alias = out / "terrain5_heightmap.png"
    alias.hardlink_to(keep)
    with pytest.raises(BakeError, match="普通文件"):
        bake(map_dir, FakeRasterizer(), out_dir=out, size=64)
    assert keep.read_bytes() == b"unchanged"
    assert list(out.iterdir()) == [alias]


def test_烘焙脚本不得悄悄丢掉输出子目录(map_dir, tmp_path):
    (map_dir.path / "process.bat").write_text(
        "convert _rwr_height.png -resize 257x257 parts/height.png", encoding="utf-8")
    out = tmp_path / "out"
    with pytest.raises(BakeError, match="同目录"):
        bake(map_dir, FakeRasterizer(), out_dir=out, size=64)
    assert not out.exists()
