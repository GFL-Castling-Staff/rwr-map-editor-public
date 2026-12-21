"""objects.svg 语义层：图层树、物件、世界坐标、基准统计。"""

from pathlib import Path

import pytest

from rwrmap.core.objects_svg import ObjectsSvg

FIXTURE = Path(__file__).parent / "fixtures" / "mini_objects.svg"


@pytest.fixture
def mini() -> ObjectsSvg:
    return ObjectsSvg.load(FIXTURE)


# 图层树


def test_图层树层级(mini: ObjectsSvg):
    assert [layer.label for layer in mini.root_layers] == ["layer1"]
    layer1 = mini.root_layers[0]
    assert [c.label for c in layer1.children] == ["objects"]
    assert layer1.children[0].path == ("layer1", "objects")


def test_图层名不写死白名单(mini: ObjectsSvg):
    """任意 label 都应被当作数据收下。"""
    assert mini.layer_by_path(("layer1", "objects")) is not None
    assert mini.layer_by_path(("layer1", "不存在")) is None


def test_图层的复合变换(mini: ObjectsSvg):
    objects = mini.layer_by_path(("layer1", "objects"))
    assert objects.ctm.apply(0, 0) == pytest.approx((0, 1024))


# 物件


def test_物件识别与title_desc(mini: ObjectsSvg):
    ids = [o.id for o in mini.objects]
    assert ids == ["spawn_tank", "wall_curve", "wall_arc"]
    tank = mini.object_by_id("spawn_tank")
    assert tank.title == "tank"
    assert tank.desc["type"] == "vehicle"
    assert tank.desc["tag"] == "tank"
    assert tank.layer.path == ("layer1", "objects")


def test_载具与模板分类(mini: ObjectsSvg):
    assert [o.id for o in mini.vehicles] == ["spawn_tank"]
    assert [o.id for o in mini.instances] == ["wall_curve", "wall_arc"]
    assert mini.object_by_id("wall_curve").template == "HangarWall"


def test_世界坐标换算走坐标公式(mini: ObjectsSvg):
    """rect(1024,-1064) × matrix(0,1,-1,0,0,0) × 图层 translate(0,1024)。"""
    tank = mini.object_by_id("spawn_tank")
    assert tank.svg_corner == pytest.approx((1064, 2048))
    assert tank.svg_anchor == pytest.approx((1060.5, 2051.5))
    assert tank.world_anchor == pytest.approx((530.25, 1025.75))
    assert tank.heading == pytest.approx(90.0)


def test_存储点与落点都可取(mini: ObjectsSvg):
    tank = mini.object_by_id("spawn_tank")
    # 存储点 = 文件里 x/y 那个左上角，回写坐标时用它
    assert tank.world_corner == pytest.approx((532.0, 1024.0))
    # 落点 = 中心，渲染与校验用它
    assert tank.svg_anchor == tank.svg_center
    assert tank.world_anchor == tank.world_center


def test_非矩形形状落点等于存储点(mini: ObjectsSvg):
    wall = mini.object_by_id("wall_curve")
    assert wall.svg_anchor == pytest.approx(wall.svg_corner)


def test_路径曲线段可识别并告警(mini: ObjectsSvg):

    wall = mini.object_by_id("wall_curve")
    assert wall.geometry.kind == "path"
    assert wall.geometry.has_curves
    assert [seg.command for seg in wall.geometry.segments] == ["M", "C", "L"]
    assert "path_has_curves" in [w.code for w in mini.warnings]


def test_圆弧A命令单独告警(mini: ObjectsSvg):

    arc = mini.object_by_id("wall_arc")
    assert [seg.command for seg in arc.geometry.segments] == ["M", "A"]
    arc_warnings = [w for w in mini.warnings if w.code == "path_has_arc_command"]
    assert [w.element_id for w in arc_warnings] == ["wall_arc"]
    # A 同时也是曲线，两条告警都应给出
    assert "wall_arc" in [
        w.element_id for w in mini.warnings if w.code == "path_has_curves"
    ]
    # 不含 A 的贝塞尔墙不应触发这条
    assert "wall_curve" not in [w.element_id for w in arc_warnings]


def test_物件所属图层反查(mini: ObjectsSvg):
    objects = mini.layer_by_path(("layer1", "objects"))
    assert {o.id for o in objects.objects} == {"spawn_tank", "wall_curve", "wall_arc"}


def test_保留底层文档可回写(mini: ObjectsSvg, tmp_path: Path):
    assert mini.document.to_bytes() == FIXTURE.read_bytes()
    tank = mini.object_by_id("spawn_tank")
    mini.set_object_svg_corner(tank, 1030, -1060)
    out = mini.document.to_bytes()
    assert b'x="1030"' in out and b'y="-1060"' in out


def test_纯label梯子不被丢_噪声label仍丢(tmp_path):

    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg"'
        ' xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"'
        ' width="2048" height="2048" id="s">'
        '<g inkscape:groupmode="layer" inkscape:label="other" id="o">'
        '<rect inkscape:label="#ladder" x="10" y="10" width="6" height="2.25" id="lad_bare"/>'
        '<rect inkscape:label="#rect10748" x="20" y="20" width="8" height="8" id="noise"/>'
        '<rect x="30" y="30" width="8" height="8" id="plain"/>'
        "</g></svg>"
    )
    p = tmp_path / "objects.svg"
    p.write_text(svg, encoding="utf-8")
    o = ObjectsSvg.load(p)
    ids = [ob.id for ob in o.objects]
    assert "lad_bare" in ids          # 纯 #ladder 标记收下
    assert "noise" not in ids         # Inkscape 噪声 label 仍丢
    assert "plain" not in ids         # 无 desc/title/marker 的裸矩形仍丢
    assert o.document.to_bytes() == p.read_bytes()  # round-trip 不受影响
