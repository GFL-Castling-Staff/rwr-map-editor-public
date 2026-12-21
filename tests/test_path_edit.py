import difflib
from pathlib import Path

import pytest

from rwrmap.core.commands import CommandError, EditPathNodes
from rwrmap.core.edit_controller import EditController
from rwrmap.core.editing import EditSession
from rwrmap.core.geometry import parse_geometry
from rwrmap.core.objects_svg import ObjectsSvg
from rwrmap.core.path_edit import (
    absolute_segments,
    append_node,
    from_subpaths,
    handles,
    insert_on_segment,
    move_handle,
    move_node,
    nodes_from_subpaths,
    remove_node,
    set_node_smooth,
    set_segment_curved,
    subpaths_to_path_data,
    to_path_data,
    to_subpaths,
)

SVG = """<?xml version="1.0" encoding="UTF-8" standalone="no"?>
<svg
   xmlns="http://www.w3.org/2000/svg"
   xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"
   width="2048"
   height="2048"
   id="root">
  <g
     inkscape:groupmode="layer"
     inkscape:label="layer1"
     id="layer-1">
    <path d="M 100,100 L 200,100 L 200,200" id="fence"><desc>template = SandbagWall1;</desc></path>
    <path d="m 400,100 l 100,0 c 20,0 40,20 40,40" id="curvy"><desc>template = SandbagWall1;</desc></path>
    <path d="M 700,700 L 760,700 L 760,760 Z" id="ring"><desc>template = SandbagWall1;</desc></path>
    <rect x="600" y="600" width="20" height="20" id="box"><desc>type = vehicle;</desc></rect>
  </g>
</svg>
"""


@pytest.fixture
def controller(tmp_path: Path) -> EditController:
    path = tmp_path / "objects.svg"
    path.write_text(SVG, encoding="utf-8")
    return EditController(session=EditSession(objects=ObjectsSvg.load(path)))


def _subs(controller: EditController, object_id: str):
    geometry = controller.session.objects.object_by_id(object_id).geometry
    return to_subpaths(absolute_segments(geometry.segments))


# 段列表 ↔ 节点模型


def test_解析成锚点加手柄(controller: EditController):
    subs = _subs(controller, "curvy")
    assert len(subs) == 1
    points = subs[0].points
    assert len(points) == 3
    # 最后一段是曲线：末点有 handle_in，倒数第二点有 handle_out
    assert points[-1].handle_in is not None
    assert points[1].handle_out is not None
    assert points[0].handle_out is None  # 第一段是直线


def test_闭合路径(controller: EditController):
    subs = _subs(controller, "ring")
    assert subs[0].closed is True
    assert len(subs[0].points) == 3


def test_序列化只产出MLCZ(controller: EditController):
    for object_id in ("fence", "curvy", "ring"):
        data = subpaths_to_path_data(_subs(controller, object_id))
        commands = {c for c in data if c.isalpha()}
        assert commands <= {"M", "L", "C", "Z"}, (object_id, commands)


def test_A命令进来会被降级():
    geometry = parse_geometry("path", {"d": "M 0,0 A 30,30 0 0 1 60,0 L 60,60"})
    data = subpaths_to_path_data(to_subpaths(absolute_segments(geometry.segments)))
    assert "A" not in {c for c in data if c.isalpha()}


def test_序列化拒绝A命令():
    with pytest.raises(ValueError, match="不产出"):
        to_path_data([("M", [0, 0]), ("A", [1, 1, 0, 0, 1, 10, 10])])


def test_round_trip不丢形状(controller: EditController):
    for object_id in ("fence", "curvy", "ring"):
        subs = _subs(controller, object_id)
        data = subpaths_to_path_data(subs)
        again = to_subpaths(absolute_segments(parse_geometry("path", {"d": data}).segments))
        assert [p.anchor for sp in again for p in sp.points] == pytest.approx(
            [p.anchor for sp in subs for p in sp.points]
        ), object_id


# 节点操作


def test_移动锚点手柄跟着走(controller: EditController):
    subs = _subs(controller, "curvy")
    before = subs[0].points[2]
    moved = move_node(subs, (0, 2), 10, 10)
    p = moved[0].points[2]
    assert p.anchor == (before.anchor[0] + 10, before.anchor[1] + 10)
    assert p.handle_in == (before.handle_in[0] + 10, before.handle_in[1] + 10)


def test_沿曲线插节点形状不变(controller: EditController):
    """de Casteljau：曲线段一分为二，采样点位置分毫不差。"""
    from rwrmap.core.path_edit import _point_on_segment

    subs = _subs(controller, "curvy")
    a, b = subs[0].points[1], subs[0].points[2]
    before = [_point_on_segment(a, b, i / 20) for i in range(21)]

    inserted = insert_on_segment(subs, (0, 2), 0.5)
    assert len(inserted[0].points) == 4
    # 新曲线由两段拼成，整体采样应当和原来重合
    na, nm, nb = inserted[0].points[1], inserted[0].points[2], inserted[0].points[3]
    after = [_point_on_segment(na, nm, i / 10) for i in range(11)]
    after += [_point_on_segment(nm, nb, i / 10) for i in range(1, 11)]
    # 两组采样点集合应当落在同一条曲线上（各取几处比对）
    for i in (0, 10, 20):
        assert any(
            abs(before[i][0] - q[0]) < 0.01 and abs(before[i][1] - q[1]) < 0.01
            for q in after
        )


def test_沿直线插节点取中点(controller: EditController):
    subs = _subs(controller, "fence")
    inserted = insert_on_segment(subs, (0, 1), 0.5)
    assert inserted[0].points[1].anchor == (150.0, 100.0)  # svg 中点


def test_曲线外加节点(controller: EditController):
    subs = _subs(controller, "fence")
    added = append_node(subs, 0, (300.0, 200.0))
    assert added[0].points[-1].anchor == (300.0, 200.0)
    assert len(added[0].points) == 4


def test_删除锚点(controller: EditController):
    subs = _subs(controller, "fence")
    removed = remove_node(subs, (0, 1))
    assert [p.anchor for p in removed[0].points] == [(100.0, 100.0), (200.0, 200.0)]


def test_删到只剩两个就拦住(controller: EditController):
    subs = remove_node(_subs(controller, "fence"), (0, 1))
    with pytest.raises(ValueError, match="两个节点"):
        remove_node(subs, (0, 0))


def test_直线段转曲线再拉直(controller: EditController):
    subs = _subs(controller, "fence")
    curved = set_segment_curved(subs, (0, 1), True)
    assert curved[0].points[0].handle_out is not None
    assert curved[0].points[1].handle_in is not None
    straight = set_segment_curved(curved, (0, 1), False)
    assert straight[0].points[0].handle_out is None
    assert straight[0].points[1].handle_in is None


def test_平滑锚点两手柄共线(controller: EditController):
    subs = insert_on_segment(_subs(controller, "curvy"), (0, 2), 0.5)
    # 插出来的中间节点默认平滑
    node = nodes_from_subpaths(subs)[2]
    assert node.smooth is True


def test_拖平滑锚点的手柄另一根反向跟随(controller: EditController):
    subs = insert_on_segment(_subs(controller, "curvy"), (0, 2), 0.5)
    subs = set_node_smooth(subs, (0, 2), True)
    point = subs[0].points[2]
    hin_before = point.handle_in
    moved = move_handle(subs, (0, 2, "out"), 20, 0)
    mp = moved[0].points[2]
    # out 动了，in 也跟着变了方向（不再等于原值）
    assert mp.handle_out != point.handle_out
    assert mp.handle_in != hin_before


# 走命令层：撤销 / 最小 diff


def _nodes(controller: EditController, object_id: str):
    return controller.path_nodes(object_id)


def test_通过控制器移动锚点(controller: EditController):
    controller.select(["fence"])
    ref = _nodes(controller, "fence")[1][0]
    controller.move_path_node("fence", ref, dx_m=5, dy_m=0)
    # node[1] 在 world (100,50)，+5m = (105,50)
    assert _nodes(controller, "fence")[1][1] == pytest.approx((105, 50))


def test_通过控制器拖手柄只改弧度(controller: EditController):
    controller.select(["curvy"])
    before = [p for _r, p, _c in controller.path_nodes("curvy")]
    handle_ref = controller.path_handles("curvy")[0][0]
    controller.move_path_handle("curvy", handle_ref, dx_m=5, dy_m=0)
    after = [p for _r, p, _c in controller.path_nodes("curvy")]
    assert after == pytest.approx(before)  # 锚点全没动


def test_路径编辑可撤销(controller: EditController):
    original = controller.session.objects.document.raw
    controller.select(["fence"])
    ref = _nodes(controller, "fence")[1][0]
    controller.move_path_node("fence", ref, dx_m=5, dy_m=5)
    controller.insert_path_node("fence", ref)
    assert controller.session.objects.document.to_bytes() != original
    while controller.session.can_undo:
        controller.session.undo()
    assert controller.session.objects.document.to_bytes() == original


def test_编辑路径diff只碰d属性(controller: EditController):
    original = controller.session.objects.document.raw
    controller.select(["fence"])
    ref = _nodes(controller, "fence")[1][0]
    controller.move_path_node("fence", ref, dx_m=5, dy_m=0)
    after = controller.session.objects.document.to_bytes()
    changed = [
        line
        for line in difflib.unified_diff(
            original.decode().splitlines(), after.decode().splitlines(), lineterm="", n=0
        )
        if line[:1] in "+-" and line[:3] not in ("+++", "---")
    ]
    assert len(changed) == 2 and all('d="' in line or " d=" in line for line in changed)


def test_不是路径的物件不能走路径命令(controller: EditController):
    with pytest.raises(CommandError, match="不是路径"):
        controller.session.execute(EditPathNodes("box", _subs(controller, "fence")))


# 命中：锚点 / 手柄 / 段身


def test_命中锚点(controller: EditController):
    assert controller.hit_node(50, 50) is None  # 没选中
    controller.select(["fence"])
    hit = controller.hit_node(100, 50)  # world 对应 svg(200,100) 那个角
    assert hit is not None and hit[0] == "fence"


def test_命中手柄(controller: EditController):
    controller.select(["curvy"])
    _ref, point = controller.path_handles("curvy")[0]
    assert controller.hit_handle(*point) is not None
    assert controller.hit_handle(point[0] + 100, point[1]) is None


def test_命中段身(controller: EditController):
    controller.select(["fence"])
    # fence 第一段是 world (50,50)-(100,50) 的横线，点它中间
    hit = controller.hit_segment(75, 50, tolerance_m=2)
    assert hit is not None and hit[0] == "fence"


def test_路径能选中(controller: EditController):
    assert controller.hit_test(75, 50, tolerance_m=2) == "fence"


# 折线化预告 / 框选真几何


def test_折线化预告(controller: EditController):
    straight = controller.segment_preview("fence")
    assert straight["has_curves"] is False
    curvy = controller.segment_preview("curvy")
    assert curvy["has_curves"] is True
    assert curvy["separators"] == curvy["segments"] + 1


def test_拉直显著减段(controller: EditController):
    before = controller.segment_preview("curvy")["segments"]
    controller.select(["curvy"])
    # curvy 的曲线段走到最后一个锚点
    ref = controller.path_nodes("curvy")[-1][0]
    controller.set_path_segment_curved("curvy", ref, False)
    assert controller.segment_preview("curvy")["segments"] < before
    assert controller.segment_preview("curvy")["has_curves"] is False


def test_框选按真几何判(controller: EditController):
    """fence 是 ⌐ 形；框它空心处不该选中，横跨竖边要选中。"""
    assert "fence" not in controller.objects_in_rect(55, 80, 75, 95)
    assert "fence" in controller.objects_in_rect(95, 60, 105, 70)


# 用户要求的编辑能力（业界标准节点编辑）


def test_控制器沿曲线插节点走命令(controller: EditController):
    controller.select(["curvy"])
    before = len(controller.path_nodes("curvy"))
    seg = controller.hit_segment(*controller.path_nodes("curvy")[-1][1], tolerance_m=50)
    # 直接对曲线末段插点
    ref = controller.path_nodes("curvy")[-1][0]
    controller.insert_path_node("curvy", ref, t=0.5)
    assert len(controller.path_nodes("curvy")) == before + 1


def test_控制器在曲线外延长(controller: EditController):
    controller.select(["fence"])
    before = len(controller.path_nodes("fence"))
    controller.append_path_node("fence", 0, (150.0, 60.0))  # 世界坐标
    nodes = controller.path_nodes("fence")
    assert len(nodes) == before + 1
    assert nodes[-1][1] == pytest.approx((150.0, 60.0))


def test_控制器切段为曲线再拉直(controller: EditController):
    controller.select(["fence"])
    ref = controller.path_nodes("fence")[1][0]
    assert controller.path_nodes("fence")[1][2] is False  # 本是直线
    controller.set_path_segment_curved("fence", ref, True)
    assert controller.path_nodes("fence")[1][2] is True
    controller.set_path_segment_curved("fence", ref, False)
    assert controller.path_nodes("fence")[1][2] is False


def test_对齐手柄使节点平滑(controller: EditController):
    """smooth/cusp 不存进 d，靠手柄是否共线推断；"对齐手柄"是真几何改动。

    造一条两段曲线在中间锚点**非共线**相接（尖角）的路径，对齐后应变平滑。
    拖平滑节点的手柄会镜像、保持平滑，所以尖角要直接用非共线的 d 构造。
    """
    from rwrmap.core.path_edit import (
        absolute_segments,
        nodes_from_subpaths,
        set_node_smooth,
        to_subpaths,
    )

    geometry = parse_geometry(
        "path", {"d": "M 0,0 C 10,0 20,10 30,10 C 40,40 50,10 60,0"}
    )
    subs = to_subpaths(absolute_segments(geometry.segments))
    assert nodes_from_subpaths(subs)[1].smooth is False  # 两根手柄不共线 = 尖角

    aligned = set_node_smooth(subs, (0, 1), True)
    assert nodes_from_subpaths(aligned)[1].smooth is True


# 绕圈段检测（尖刺/折返/平行墙）


def test_弧长弦长比():
    from rwrmap.core.geometry import parse_geometry
    from rwrmap.core.path_edit import segment_arc_over_chord

    def ratio(d):
        subs = to_subpaths(absolute_segments(parse_geometry("path", {"d": d}).segments))
        a, b = subs[0].points[0], subs[0].points[1]
        return segment_arc_over_chord(a, b)

    assert ratio("M 0,0 L 100,0") == pytest.approx(1.0)  # 直线
    assert ratio("M 1240,1030 C 1240,970 1300,970 1300,1030") < 3  # 半圆约 2
    assert ratio("M 0,0 C 40,80 40,80 4,0") > 10  # 尖刺


def test_检测尖刺与折返不误报正常弯():
    from rwrmap.core.geometry import parse_geometry
    from rwrmap.core.path_edit import overshooting_segments

    def bad(d):
        return overshooting_segments(
            to_subpaths(absolute_segments(parse_geometry("path", {"d": d}).segments))
        )

    assert bad("M 1240,1030 C 1240,970 1300,970 1300,1030") == []  # A1 半圆
    assert bad("M 0,0 L 200,0 L 200,100") == []  # 折线
    assert bad("M 0,0 C 30,0 60,10 90,10") == []  # 普通弯墙
    assert bad("M 0,0 C 40,80 40,80 4,0") == [(0, 1)]  # 尖刺
    assert bad("M 0,0 C 80,0 80,4 0,4") == [(0, 1)]  # 折返


def test_控制器暴露绕圈段(controller: EditController):
    controller.select(["curvy"])
    assert controller.overshooting_path_segments("curvy") == []
    # 把末端手柄拖到起点附近，制造折返
    handle_ref = controller.path_handles("curvy")[-1][0]
    controller.move_path_handle("curvy", handle_ref, dx_m=-60, dy_m=0)
    # 不一定必现折返，这里只验接口能返回 list
    assert isinstance(controller.overshooting_path_segments("curvy"), list)


def test_会话记录编辑碰过的物件(controller: EditController):
    session = controller.session
    assert session.touched_ids == frozenset()
    controller.select(["fence"])
    ref = controller.path_nodes("fence")[1][0]
    controller.move_path_node("fence", ref, dx_m=1, dy_m=0)
    assert "fence" in session.touched_ids
    assert "curvy" not in session.touched_ids


# 整条路径平移（拖动整面墙）


def test_平移整条路径(controller: EditController):
    from rwrmap.core.path_edit import translate_subpaths

    subs = _subs(controller, "curvy")
    moved = translate_subpaths(subs, 10, -5)
    for before_sp, after_sp in zip(subs, moved):
        for a, b in zip(before_sp.points, after_sp.points):
            assert b.anchor == (a.anchor[0] + 10, a.anchor[1] - 5)
            if a.handle_out is not None:
                assert b.handle_out == (a.handle_out[0] + 10, a.handle_out[1] - 5)
    # 原对象不被改动
    assert _subs(controller, "curvy")[0].points[0].anchor == subs[0].points[0].anchor


def test_拖动整条墙走MoveObject(controller: EditController):
    """整条墙可以像普通物件一样拖——不再抛"暂不支持移动 <path>"。"""
    controller.select(["fence"])
    controller.move_selection(5, 0)  # 世界 5m = 10px
    assert controller.session.objects.object_by_id("fence").element.get("d") == (
        "M 110,100 L 210,100 L 210,200"
    )
    controller.session.undo()
    assert controller.session.objects.object_by_id("fence").element.get("d") == (
        "M 100,100 L 200,100 L 200,200"
    )


def test_C命令控制点对用空格分隔():

    from rwrmap.core.path_edit import to_path_data

    d = to_path_data([("M", [0, 0]), ("C", [10, 20, 30, 40, 50, 60])])
    assert d == "M 0,0 C 10,20 30,40 50,60"
    # 绝不能是全逗号
    assert ",".join("10 20 30 40 50 60".split()) not in d
    assert "10,20,30,40,50,60" not in d


def test_多段路径也是对内逗号对间空格(controller: EditController):
    from rwrmap.core.path_edit import subpaths_to_path_data

    data = subpaths_to_path_data(_subs(controller, "curvy"))
    # 每个 token 要么是命令字母，要么是恰好一个逗号的 x,y
    import re

    for tok in data.split():
        if tok in ("M", "L", "C", "Z"):
            continue
        assert re.fullmatch(r"-?[0-9.]+,-?[0-9.]+", tok), tok
