from pathlib import Path

import pytest

from rwrmap.core.edit_controller import EditController
from rwrmap.core.editing import EditSession
from rwrmap.core.objects_svg import ObjectsSvg

SVG = """<?xml version="1.0" encoding="UTF-8" standalone="no"?>
<svg xmlns="http://www.w3.org/2000/svg"
     xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"
     width="2048" height="2048" id="svg2">
  <g inkscape:groupmode="layer" inkscape:label="materials" id="g_mat">
    <rect inkscape:label="#terrain_layer" x="-2300" y="0" width="77" height="50" id="t0"><desc>index = 0; texture = dirt.png;</desc></rect>
    <rect inkscape:label="#terrain_layer" x="-2300" y="60" width="77" height="50" id="t1"><desc>index = 1; texture = grass.png; alpha = terrain5_alpha_grass.png;</desc></rect>
    <rect inkscape:label="#building" x="-2300" y="120" width="10" height="10" id="b1"><desc>name = house; foo = bar;</desc></rect>
  </g>
</svg>
"""


@pytest.fixture
def controller(tmp_path: Path) -> EditController:
    p = tmp_path / "objects.svg"
    p.write_text(SVG, encoding="utf-8")
    return EditController(session=EditSession(objects=ObjectsSvg.load(p)))


def test_列出地形层带物件id(controller: EditController):
    layers = controller.terrain_layers()
    assert [(L.index, L.texture, L.object_id) for L in layers] == [
        (0, "dirt.png", "t0"),
        (1, "grass.png", "t1"),
    ]
    # 非地形层的 materials 物件（building）不混进来
    assert all(L.object_id in ("t0", "t1") for L in layers)


def test_改texture与alpha(controller: EditController):
    controller.set_terrain_layer("t1", texture="wheat.png", alpha="terrain5_alpha_wheat.png")
    grass = next(L for L in controller.terrain_layers() if L.object_id == "t1")
    assert grass.texture == "wheat.png"
    assert grass.alpha == "terrain5_alpha_wheat.png"


def test_清掉alpha变基底层(controller: EditController):
    controller.set_terrain_layer("t1", alpha="")
    layer = next(L for L in controller.terrain_layers() if L.object_id == "t1")
    assert layer.alpha is None


def test_改index重排(controller: EditController):
    controller.set_terrain_layer("t1", index=5)
    layers = controller.terrain_layers()
    # 仍按 index 升序：t0(0) 在前，t1(5) 到最后
    assert [L.object_id for L in layers] == ["t0", "t1"]
    assert layers[-1].index == 5


def test_新增层(controller: EditController):
    nid = controller.add_terrain_layer(2, "sand.png", "terrain5_alpha_sand.png")
    layers = controller.terrain_layers()
    assert len(layers) == 3
    added = next(L for L in layers if L.object_id == nid)
    assert (added.index, added.texture, added.alpha) == (
        2, "sand.png", "terrain5_alpha_sand.png"
    )


def test_删除层(controller: EditController):
    controller.remove_terrain_layer("t1")
    assert [L.object_id for L in controller.terrain_layers()] == ["t0"]


def test_编辑可整体撤销为原文件(controller: EditController):
    before = controller.session.objects.document.to_bytes().decode()
    controller.set_terrain_layer("t1", texture="wheat.png")
    nid = controller.add_terrain_layer(2, "sand.png")
    controller.remove_terrain_layer(nid)
    while controller.session.can_undo:
        controller.session.undo()
    assert controller.session.objects.document.to_bytes().decode() == before


def test_新增层可再编辑(controller: EditController):

    nid = controller.add_terrain_layer(2, "sand.png")
    controller.set_terrain_layer(nid, texture="road.png", alpha="terrain5_alpha_road.png")
    layer = next(L for L in controller.terrain_layers() if L.object_id == nid)
    assert layer.texture == "road.png"
    assert layer.alpha == "terrain5_alpha_road.png"


def test_materials只读条目排除地形层(controller: EditController):
    """materials 浏览器只列非地形层定义（地形层归可编辑面板）。"""
    entries = controller.materials_entries()
    labels = {e.label for e in entries}
    assert "#terrain_layer" not in labels
    assert "#building" in labels          # 造图里放了个 #building
    b = next(e for e in entries if e.object_id == "b1")
    assert b.name == "house"              # 取 desc 的 name=
    assert "foo = bar" in b.desc_text


SVG_5LAYER = """<?xml version="1.0" encoding="UTF-8" standalone="no"?>
<svg xmlns="http://www.w3.org/2000/svg"
     xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"
     width="2048" height="2048" id="svg2">
  <g inkscape:groupmode="layer" inkscape:label="materials" id="g_mat">
    <rect inkscape:label="#terrain_layer" x="0" y="0" width="9" height="9" id="L0"><desc>index = 0; texture = dirt.png;</desc></rect>
    <rect inkscape:label="#terrain_layer" x="0" y="10" width="9" height="9" id="L1"><desc>index = 1; texture = grass.png; alpha = terrain5_alpha_grass.png;</desc></rect>
    <rect inkscape:label="#terrain_layer" x="0" y="20" width="9" height="9" id="L2"><desc>index = 2; texture = sand.png; alpha = terrain5_alpha_sand.png;</desc></rect>
    <rect inkscape:label="#terrain_layer" x="0" y="30" width="9" height="9" id="L3"><desc>index = 3; texture = asphalt.png; alpha = terrain5_alpha_asphalt.png;</desc></rect>
    <rect inkscape:label="#terrain_layer" x="0" y="40" width="9" height="9" id="L4"><desc>index = 4; texture = road.png; alpha = terrain5_alpha_road.png;</desc></rect>
  </g>
</svg>
"""


def test_改成3层且unused_alpha联动(tmp_path: Path):

    from rwrmap.core.terrain_materials import unused_alpha_files

    p = tmp_path / "objects.svg"
    p.write_text(SVG_5LAYER, encoding="utf-8")
    c = EditController(session=EditSession(objects=ObjectsSvg.load(p)))
    on_disk = {"grass", "sand", "asphalt", "road"}

    assert unused_alpha_files(c.terrain_layers(), on_disk) == []  # 原本全被引用
    # 砍掉 asphalt / road
    for L in list(c.terrain_layers()):
        if L.material in ("asphalt", "road"):
            c.remove_terrain_layer(L.object_id)

    layers = c.terrain_layers()
    assert [L.material for L in layers] == ["dirt", "grass", "sand"]
    assert unused_alpha_files(layers, on_disk) == ["asphalt", "road"]  # 联动
    # 声明保持一致（index 仍是 0/1/2，可被引擎按序叠放）
    assert [L.index for L in layers] == [0, 1, 2]
