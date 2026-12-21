"""地形渲染与预览出图（无头，纯 Pillow）。"""

import shutil
from pathlib import Path

import pytest
from PIL import Image

from rwrmap.core.map_dir import MapDirectory
from rwrmap.core.preview_render import render_preview, save_comparison
from rwrmap.core.terrain_render import (
    contour_mask,
    height_at,
    hillshade,
    render_terrain,
)

FIXTURES = Path(__file__).parent / "fixtures"

TERRAIN_CFG = "PageSize=257\nPageWorldX=1024\nPageWorldZ=1024\nMaxHeight=50\n"
MAP_CONFIG = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    '<map_config><include_layer name="layer1.default" /></map_config>\n'
)

SVG = """<?xml version="1.0" encoding="UTF-8" standalone="no"?>
<svg xmlns="http://www.w3.org/2000/svg"
     xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"
     width="2048" height="2048" id="svg2">
  <g inkscape:groupmode="layer" inkscape:label="layer1" id="g1">
    <rect id="bld" x="200" y="200" width="60" height="40"><desc
       id="d1">height = 4; material = BuildingDefault;</desc></rect>
    <path id="w1" d="M 400,400 L 600,400 L 600,600"><desc
       id="d2">template = SandbagWall1;</desc></path>
    <rect id="p1" x="800" y="800" width="8" height="8"><title>rock</title></rect>
  </g>
  <g inkscape:groupmode="layer" inkscape:label="layer1.default" id="g2">
    <rect id="spawn_v" x="1000" y="1000" width="7" height="7"><desc
       id="d3">type = vehicle; tag = tank;</desc></rect>
  </g>
  <g inkscape:groupmode="layer" inkscape:label="layer1.tdm1" id="g3">
    <rect id="spawn_t" x="1200" y="1200" width="7" height="7"><desc
       id="d4">type = vehicle; tag = jeep;</desc></rect>
  </g>
</svg>
"""


def _gradient(size: int) -> Image.Image:
    """南低北高的斜坡，用来检验明暗与等高线。"""
    return Image.linear_gradient("L").resize((size, size), Image.BILINEAR)


@pytest.fixture
def map_dir(tmp_path: Path) -> MapDirectory:
    pkg = tmp_path / "pkg"
    d = pkg / "maps" / "demo"
    d.mkdir(parents=True)
    (d / "objects.svg").write_text(SVG, encoding="utf-8")
    (d / "terrain.cfg").write_text(TERRAIN_CFG, encoding="utf-8")
    (d / "map_config.xml").write_text(MAP_CONFIG, encoding="utf-8")
    _gradient(257).save(d / "terrain5_heightmap.png")
    # 材质贴图：地图目录里的 dirt，包 textures/ 里的 grass
    Image.new("RGB", (16, 16), (120, 100, 80)).save(d / "dirt.png")
    (pkg / "textures").mkdir()
    Image.new("RGBA", (16, 16), (60, 160, 60, 255)).save(pkg / "textures" / "grass.png")
    # grass 的 splat 遮罩：左半边全覆盖
    mask = Image.new("L", (256, 256), 0)
    mask.paste(255, (0, 0, 128, 256))
    mask.save(d / "terrain5_alpha_grass.png")
    Image.new("RGBA", (64, 64), (0, 0, 0, 0)).save(d / "map.png")
    return MapDirectory.load(d)


# 地形


def test_底色与splat叠加(map_dir: MapDirectory):
    render = render_terrain(map_dir, size=256, shading=False)
    assert render.image.size == (256, 256)
    assert render.material_colors["dirt"] == (120, 100, 80)
    assert render.material_colors["grass"] == (60, 160, 60)
    assert render.missing_textures == []
    # 左半边是草、右半边是土
    assert render.image.getpixel((30, 128)) == (60, 160, 60)
    assert render.image.getpixel((200, 128)) == (120, 100, 80)


def test_材质贴图找不到时用兜底色(map_dir: MapDirectory):
    (map_dir.package_dir / "textures" / "grass.png").unlink()
    render = render_terrain(map_dir, size=64, shading=False)
    assert render.missing_textures == ["grass"]


def test_平地的明暗是中性灰():
    flat = Image.new("L", (64, 64), 100)
    shade = hillshade(flat, size=64)
    assert shade.getpixel((32, 32)) == 128


def test_斜坡的明暗偏离中性():
    shade = hillshade(_gradient(64), size=64)
    assert shade.getpixel((32, 32)) != 128


def test_叠了明暗之后图像会变(map_dir: MapDirectory):
    plain = render_terrain(map_dir, size=128, shading=False).image
    shaded = render_terrain(map_dir, size=128, shading=True)
    assert shaded.has_shading
    assert shaded.image.tobytes() != plain.tobytes()


def test_等高线():

    mask = contour_mask(_gradient(128), max_height=50.0, interval_m=5.0, size=128)
    assert mask.mode == "L"
    assert set(mask.tobytes()) <= {0, 255}
    assert 255 in mask.tobytes()


def test_渲染等高线开关(map_dir: MapDirectory):
    assert render_terrain(map_dir, size=128, contours=True).has_contours
    assert not render_terrain(map_dir, size=128, contours=False).has_contours


def test_采样高度(map_dir: MapDirectory):
    """南北向渐变：北边低、南边高（MaxHeight=50）。"""
    north = height_at(map_dir, 512, 5)
    south = height_at(map_dir, 512, 1019)
    assert north is not None and south is not None
    assert south > north
    assert 0 <= north <= 50 and 0 <= south <= 50


def test_没有高度图也能出图(map_dir: MapDirectory):
    (map_dir.path / "terrain5_heightmap.png").unlink()
    render = render_terrain(MapDirectory.load(map_dir.path), size=64)
    assert render.image.size == (64, 64)
    assert not render.has_shading


# 预览


def test_预览画出物件(map_dir: MapDirectory):
    plain = render_terrain(map_dir, size=256, shading=False)
    render = render_preview(map_dir, size=256, terrain=plain, shading=False)
    assert render.drawn > 0
    assert render.image.tobytes() != plain.image.tobytes()


def test_默认只画一个模式(map_dir: MapDirectory):
    render = render_preview(map_dir, size=128)
    assert render.mode == "default"
    ids = {s.object_id for s in render.scene.filtered(mode=render.mode)}
    assert "spawn_v" in ids and "spawn_t" not in ids


def test_可以要求画全部模式(map_dir: MapDirectory):
    render = render_preview(map_dir, size=128, all_modes=True)
    assert render.mode is None
    assert render.drawn == len(render.scene.shapes)


def test_按类别过滤(map_dir: MapDirectory):
    render = render_preview(map_dir, size=128, categories=["wall"])
    assert render.drawn == 1


def test_并排对比图(map_dir: MapDirectory, tmp_path: Path):
    out = save_comparison(map_dir, tmp_path / "cmp.png", size=128)
    with Image.open(out) as image:
        assert image.size == (128 * 2 + 10, 128)


def test_场景与地形可复用(map_dir: MapDirectory):
    """UI 切模式时不该重算地形。"""
    terrain = render_terrain(map_dir, size=128)
    first = render_preview(map_dir, size=128, terrain=terrain)
    second = render_preview(map_dir, size=128, terrain=terrain, scene=first.scene)
    assert second.scene is first.scene
    assert second.terrain is terrain
