import difflib
from pathlib import Path

import pytest

from rwrmap.core.edit_controller import EditController
from rwrmap.core.editing import EditSession
from rwrmap.core.objects_svg import ObjectsSvg
from rwrmap.core.placement import collect_palette, placement_xml, unique_id


SVG = """<?xml version="1.0" encoding="UTF-8" standalone="no"?>
<svg xmlns="http://www.w3.org/2000/svg"
     xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"
     width="2048" height="2048" id="svg2">
  <g inkscape:groupmode="layer" inkscape:label="objects" id="g_obj" transform="translate(0,1024)">
    <rect x="100" y="-100" width="8" height="8" id="anchor"><desc>type = vehicle; key = jeep.vehicle;</desc></rect>
  </g>
  <g inkscape:groupmode="layer" inkscape:label="materials" id="g_mat">
    <rect x="2600" y="100" width="4" height="8" id="s_truck"><desc>type = vehicle; key = cargo_truck.vehicle;</desc></rect>
    <rect x="2600" y="200" width="6" height="6" id="s_bush" inkscape:label="#mesh"><desc>template = bush0;</desc></rect>
    <rect x="2600" y="300" width="6" height="6" id="s_dup"><desc>type = vehicle; key = cargo_truck.vehicle;</desc></rect>
  </g>
</svg>
"""


@pytest.fixture
def controller(tmp_path: Path) -> EditController:
    p = tmp_path / "objects.svg"
    p.write_text(SVG, encoding="utf-8")
    return EditController(session=EditSession(objects=ObjectsSvg.load(p)))


def test_收集样品去重且分类(controller: EditController):
    pal = collect_palette(controller.session.objects)
    kinds = {(i.kind, i.name) for i in pal}
    assert ("vehicle", "cargo_truck") in kinds
    assert ("vehicle", "jeep") in kinds
    assert ("mesh", "bush0") in kinds
    # s_truck 与 s_dup 同款载具 → 去重，只留一个 cargo_truck
    assert sum(1 for i in pal if i.name == "cargo_truck") == 1


def test_placement_xml_载具最小壳():
    from rwrmap.core.placement import PaletteItem

    item = PaletteItem("cargo_truck", "vehicle", "s_truck", (4.0, 8.0),
                       "type = vehicle; key = cargo_truck.vehicle;")
    xml = placement_xml(item, "spawn_new1", 10.0, 20.0)
    assert xml == (
        '<rect x="10" y="20" width="4" height="8" id="spawn_new1">'
        "<desc>type = vehicle; key = cargo_truck.vehicle;</desc></rect>"
    )


def test_placement_xml_mesh带label():
    from rwrmap.core.placement import PaletteItem

    item = PaletteItem("bush0", "mesh", "s_bush", (6.0, 6.0), "template = bush0;")
    xml = placement_xml(item, "mesh_new1", 0, 0)
    assert 'inkscape:label="#mesh"' in xml
    assert "template = bush0;" in xml


def test_放置落点等于目标世界坐标(controller: EditController):

    pal = collect_palette(controller.session.objects)
    truck = next(i for i in pal if i.name == "cargo_truck")
    new_id = controller.place_object(truck, 300.0, 400.0, after_object_id="anchor")
    obj = controller.session.objects.object_by_id(new_id)
    assert obj.world_center == pytest.approx((300.0, 400.0), abs=0.01)
    assert obj.is_vehicle


def test_放置是最小diff且可撤销(controller: EditController):
    objects = controller.session.objects
    before = objects.document.to_bytes().decode()
    pal = collect_palette(objects)
    truck = next(i for i in pal if i.name == "cargo_truck")
    controller.place_object(truck, 300.0, 400.0, after_object_id="anchor")
    after = objects.document.to_bytes().decode()
    diff = list(difflib.unified_diff(before.splitlines(), after.splitlines(), n=0))
    removed = [d for d in diff if d.startswith("-") and not d.startswith("---")]
    added = [d for d in diff if d.startswith("+") and not d.startswith("+++")]
    assert removed == [] and len(added) == 1  # 纯插入一行
    controller.session.undo()
    assert controller.session.objects.document.to_bytes().decode() == before


def test_新id不与现有冲突(controller: EditController):
    objects = controller.session.objects
    assert unique_id(objects, "vehicle") == "spawn_new1"
    pal = collect_palette(objects)
    truck = next(i for i in pal if i.name == "cargo_truck")
    controller.place_object(truck, 300.0, 400.0, after_object_id="anchor")
    assert unique_id(objects, "vehicle") == "spawn_new2"


# 带烘焙专用层(alpha_grass)的图：放置参照绝不能选到它
SVG_LAYERS = """<?xml version="1.0" encoding="UTF-8" standalone="no"?>
<svg xmlns="http://www.w3.org/2000/svg"
     xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"
     width="2048" height="2048" id="svg2">
  <g inkscape:groupmode="layer" inkscape:label="objects" id="g_obj">
    <rect x="100" y="100" width="8" height="8" id="ingame_veh"><desc>type = vehicle; tag = jeep;</desc></rect>
  </g>
  <g inkscape:groupmode="layer" inkscape:label="alpha_grass" id="g_alpha">
    <rect x="200" y="200" width="8" height="8" id="bake_veh"><desc>type = vehicle; tag = tank;</desc></rect>
  </g>
  <g inkscape:groupmode="layer" inkscape:label="materials" id="g_mat">
    <rect x="2600" y="100" width="4" height="8" id="s_truck"><desc>type = vehicle; key = cargo_truck.vehicle;</desc></rect>
  </g>
</svg>
"""


@pytest.fixture
def layered(tmp_path: Path) -> EditController:
    p = tmp_path / "objects.svg"
    p.write_text(SVG_LAYERS, encoding="utf-8")
    return EditController(session=EditSession(objects=ObjectsSvg.load(p)))


def test_place_at自动挑游戏层参照(layered: EditController):
    """参照必须是画布内的游戏物件层——不是 materials、不是 alpha_* 烘焙层。"""
    truck = next(i for i in layered.palette() if i.name == "cargo_truck")
    new_id = layered.place_at(truck, 50.0, 50.0)
    placed = layered.session.objects.object_by_id(new_id)
    assert placed.layer.path[-1] == "objects"     # 落进游戏层
    assert placed.world_center == pytest.approx((50.0, 50.0), abs=0.01)


def test_place_at绕开烘焙层(layered: EditController):
    ref = layered._placement_reference("vehicle", None)
    assert ref == "ingame_veh"   # 不是 bake_veh（alpha_grass）、不是 s_truck（materials）


def test_连续放多个不崩(layered: EditController):
    """批量放置：参照永远是原有元素，绕开 InsertObject 的限制。"""
    truck = next(i for i in layered.palette() if i.name == "cargo_truck")
    a = layered.place_at(truck, 50.0, 50.0)
    b = layered.place_at(truck, 60.0, 60.0)
    c = layered.place_at(truck, 70.0, 70.0)
    assert len({a, b, c}) == 3
    objs = layered.session.objects
    assert all(objs.object_by_id(i) is not None for i in (a, b, c))


def test_放置后可旋转(controller: EditController):
    truck = next(i for i in collect_palette(controller.session.objects)
                 if i.name == "cargo_truck")
    nid = controller.place_object(truck, 300, 400, after_object_id="anchor")
    controller.select([nid])
    controller.set_heading(90.0)   # 曾经这里抛 KeyError
    obj = controller.session.objects.object_by_id(nid)
    assert obj.heading == pytest.approx(90.0, abs=0.5)
    assert obj.element.get("transform")


def test_放置后可移动且落点正确(controller: EditController):
    truck = next(i for i in collect_palette(controller.session.objects)
                 if i.name == "cargo_truck")
    nid = controller.place_object(truck, 300, 400, after_object_id="anchor")
    controller.select([nid])
    controller.move_selection(10, 5)
    obj = controller.session.objects.object_by_id(nid)
    assert obj.world_center == pytest.approx((310.0, 405.0), abs=0.02)


def test_放置后编辑仍是最小diff且可整体撤销(controller: EditController):
    objects = controller.session.objects
    before = objects.document.to_bytes().decode()
    truck = next(i for i in collect_palette(objects) if i.name == "cargo_truck")
    nid = controller.place_object(truck, 300, 400, after_object_id="anchor")
    controller.select([nid])
    controller.set_heading(45.0)
    controller.move_selection(3, 3)
    after = objects.document.to_bytes().decode()
    diff = list(difflib.unified_diff(before.splitlines(), after.splitlines(), n=0))
    removed = [d for d in diff if d.startswith("-") and not d.startswith("---")]
    assert removed == []  # 纯插入，没改动任何原有字节
    while controller.session.can_undo:
        controller.session.undo()
    assert objects.document.to_bytes().decode() == before  # byte 级还原


def test_放置后可改desc文本(controller: EditController):
    from rwrmap.core.commands import SetDescEntry

    truck = next(i for i in collect_palette(controller.session.objects)
                 if i.name == "cargo_truck")
    nid = controller.place_object(truck, 300, 400, after_object_id="anchor")
    controller.session.execute(SetDescEntry(nid, "key", "tank.vehicle"))
    obj = controller.session.objects.object_by_id(nid)
    assert obj.desc.get("key") == "tank.vehicle"


def test_key载具标记为模式相关(controller: EditController):

    from rwrmap.core.placement import PaletteItem

    key_v = PaletteItem("aa", "vehicle", "s", (4, 4), "type = vehicle;\nkey = aa.vehicle;")
    tag_v = PaletteItem("jeep", "vehicle", "s", (4, 4), "type = vehicle; tag = jeep;")
    mesh = PaletteItem("bush0", "mesh", "s", (4, 4), "template = bush0;")
    assert key_v.mode_dependent is True
    assert tag_v.mode_dependent is False
    assert mesh.mode_dependent is False


def test_物件库含内建梯子项(controller: EditController):
    from rwrmap.core.placement import GOLDEN_LADDER_SIZE

    lad = [i for i in collect_palette(controller.session.objects) if i.kind == "ladder"]
    assert len(lad) == 1                       # 常驻一个内建项，不逐个收样品
    assert lad[0].size == GOLDEN_LADDER_SIZE    # 金标 6×2.25


def test_放置梯子金标加双标记():
    from rwrmap.core.placement import GOLDEN_LADDER_SIZE, PaletteItem, placement_xml

    item = PaletteItem("梯子 ladder", "ladder", "", GOLDEN_LADDER_SIZE, None)
    xml = placement_xml(item, "ladder_new1", 10, 20)
    assert 'inkscape:label="#ladder"' in xml       # 引擎判据
    assert "<title>ladder</title>" in xml           # 双保险
    assert 'width="6"' in xml and 'height="2.25"' in xml
    assert "<desc>" not in xml                       # 梯子无 desc/模板


def test_放置的梯子归ladder类且可旋转(controller: EditController):
    from rwrmap.core.render_model import categorize, template_index

    lad = next(i for i in collect_palette(controller.session.objects) if i.kind == "ladder")
    # 造图里没有现成梯子当参照，放到 anchor 所在层
    nid = controller.place_object(lad, 300, 400, after_object_id="anchor")
    obj = controller.session.objects.object_by_id(nid)
    assert obj.label == "#ladder" and obj.title == "ladder"
    assert categorize(obj, template_index(controller.session.objects)) == "ladder"
    controller.select([nid])
    controller.set_heading(45.0)   # 只旋转（合成元素也能改）
    assert controller.session.objects.object_by_id(nid).element.get("transform")


def test_梯子吸附预测(tmp_path):

    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg"'
        ' xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"'
        ' width="2048" height="2048" id="s">'
        '<g inkscape:groupmode="layer" inkscape:label="objects" id="o">'
        '<rect x="200" y="200" width="20" height="20" id="bld">'
        "<desc>height=4; material=BuildingDefault;</desc></rect>"
        "</g></svg>"
    )
    p = tmp_path / "objects.svg"
    p.write_text(svg, encoding="utf-8")
    c = EditController(session=EditSession(objects=ObjectsSvg.load(p)))
    # 建筑世界 bbox x100..110 y100..110（svg×0.5）
    near = c.ladder_snap_preview(105, 112)
    assert near is not None and near[2] is True and near[1] < 3
    far = c.ladder_snap_preview(105, 200)
    assert far is not None and far[2] is False   # 够不着 → 红警示

    empty = tmp_path / "empty.svg"
    empty.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg"'
        ' xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"'
        ' width="2048" height="2048" id="s">'
        '<g inkscape:groupmode="layer" inkscape:label="o" id="o"></g></svg>',
        encoding="utf-8",
    )
    c2 = EditController(session=EditSession(objects=ObjectsSvg.load(empty)))
    assert c2.ladder_snap_preview(5, 5) is None
