from pathlib import Path

import pytest

from rwrmap.core.commands import MacroCommand
from rwrmap.core.edit_controller import (
    EditController,
    SnapSettings,
    effective_heading,
    object_corners,
)
from rwrmap.core.editing import EditSession
from rwrmap.core.objects_svg import ObjectsSvg

# 三个 20×20px（10×10m）的矩形，世界中心分别在 (105,105) / (205,105) / (105,205)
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
    <rect x="200" y="200" width="20" height="20" id="a"
       transform="matrix(1,0,0,1,0,0)"><desc>type = vehicle;
tag = truck;</desc></rect>
    <rect x="400" y="200" width="20" height="20" id="b"><desc>template = bush0;</desc></rect>
    <rect x="200" y="400" width="20" height="20" id="c"><desc>type = crate;</desc></rect>
    <path d="M 0,0 L 100,0" id="wall"><desc>wall = fence;</desc></path>
  </g>
</svg>
"""


@pytest.fixture
def controller(tmp_path: Path) -> EditController:
    path = tmp_path / "objects.svg"
    path.write_text(SVG, encoding="utf-8")
    session = EditSession(objects=ObjectsSvg.load(path))
    return EditController(session=session, snap=SnapSettings(grid_enabled=False,
                                                             angle_enabled=False))


def _center(controller: EditController, object_id: str) -> tuple[float, float]:
    return controller.session.objects.object_by_id(object_id).world_center


# 命中测试与选择


def test_点选命中物件(controller: EditController):
    assert controller.hit_test(105, 105) == "a"
    assert controller.hit_test(205, 105) == "b"
    assert controller.hit_test(160, 160) is None  # 空白处


def test_墙可以整体拖(controller: EditController):

    assert controller.hit_test(25, 0, tolerance_m=1) == "wall"
    controller.select(["wall"])
    controller.begin_drag(25, 0)
    controller.update_drag(30, 0)  # 世界 +5m = +10px
    controller.commit_drag()
    assert controller.session.objects.object_by_id("wall").element.get("d") == (
        "M 10,0 L 110,0"
    )


def test_框选相交与完全包含(controller: EditController):
    assert set(controller.objects_in_rect(90, 90, 220, 120)) == {"a", "b"}
    # a 完全在框内，b 只是相交
    assert set(controller.objects_in_rect(90, 90, 202, 120, contained=True)) == {"a"}


def test_选择模式(controller: EditController):
    controller.select(["a"])
    assert controller.selection == {"a"}
    controller.select(["b"], mode="add")
    assert controller.selection == {"a", "b"}
    controller.select(["a"], mode="toggle")
    assert controller.selection == {"b"}
    controller.select(["c"])
    assert controller.selection == {"c"}


def test_点空白清空选择(controller: EditController):
    controller.select(["a"])
    controller.select_at(160, 160)
    assert controller.selection == frozenset()
    controller.select(["a"])
    controller.select_at(160, 160, mode="add")  # add 模式点空白不清空
    assert controller.selection == {"a"}


def test_旋转过的矩形按多边形判命中(controller: EditController):
    """按包围盒判会点到角外的空白，转 45° 的矩形尤其明显。"""
    controller.select(["a"])
    controller.set_heading(45)
    corner = object_corners(controller.session.objects.object_by_id("a"))
    x0 = min(p[0] for p in corner)
    y0 = min(p[1] for p in corner)
    assert controller.hit_test(x0 + 0.3, y0 + 0.3) is None  # 包围盒左上角是空的
    assert controller.hit_test(*_center(controller, "a")) == "a"


# 拖拽


def test_拖拽期间不改文档(controller: EditController):
    """一次拖拽 = 一步撤销；23MB 的图上也不该每帧重算字节。"""
    before = controller.session.objects.document.to_bytes()
    controller.select(["a"])
    controller.begin_drag(105, 105)
    controller.update_drag(125, 115)
    assert controller.drag_offset == (20, 10)
    assert controller.session.objects.document.to_bytes() == before
    assert not controller.session.can_undo

    controller.commit_drag()
    assert controller.session.objects.document.to_bytes() != before
    assert controller.session.can_undo


def test_拖拽落点正确(controller: EditController):
    controller.select(["a"])
    controller.begin_drag(105, 105)
    controller.update_drag(135, 95)
    controller.commit_drag()
    assert _center(controller, "a") == pytest.approx((135, 95))


def test_取消拖拽什么都不留(controller: EditController):
    before = controller.session.objects.document.to_bytes()
    controller.select(["a"])
    controller.begin_drag(105, 105)
    controller.update_drag(200, 200)
    controller.cancel_drag()
    assert not controller.dragging
    assert controller.session.objects.document.to_bytes() == before


def test_多选拖拽只产生一步撤销(controller: EditController):
    controller.select(["a", "b"])
    controller.begin_drag(105, 105)
    controller.update_drag(115, 105)
    controller.commit_drag()

    assert _center(controller, "a") == pytest.approx((115, 105))
    assert _center(controller, "b") == pytest.approx((215, 105))
    assert controller.session.undo_label == "移动物件"

    controller.session.undo()
    assert _center(controller, "a") == pytest.approx((105, 105))
    assert _center(controller, "b") == pytest.approx((205, 105))
    assert not controller.session.can_undo  # 一步就全回去了


def test_没选中不能拖(controller: EditController):
    with pytest.raises(ValueError):
        controller.begin_drag(0, 0)


def test_方向键微调(controller: EditController):
    controller.select(["a"])
    controller.nudge(0, -1)
    assert _center(controller, "a") == pytest.approx((105, 104))


# 吸附


def test_网格吸附作用在落点而不是位移(controller: EditController):
    """吸位移量的话，物件永远对不齐网格——它只会保持原来的零头。"""
    controller.snap = SnapSettings(grid_enabled=True, grid_m=10.0)
    controller.select(["a"])  # 中心在 (105, 105)，本身就不在 10m 网格上
    controller.begin_drag(105, 105)
    controller.update_drag(128, 105)
    controller.commit_drag()
    assert _center(controller, "a") == pytest.approx((130, 110))


def test_吸附可关(controller: EditController):
    controller.snap = SnapSettings(grid_enabled=False)
    controller.select(["a"])
    controller.begin_drag(105, 105)
    controller.update_drag(128.3, 105)
    controller.commit_drag()
    assert _center(controller, "a")[0] == pytest.approx(128.3)


def test_角度吸附(controller: EditController):
    controller.snap = SnapSettings(angle_enabled=True, angle_deg=15.0)
    controller.select(["a"])
    controller.set_heading(47)
    assert effective_heading(controller.session.objects.object_by_id("a")) == (
        pytest.approx(45)
    )


# 旋转


def test_设置朝向按16号约定(controller: EditController):

    controller.select(["a"])
    controller.set_heading(90)
    assert effective_heading(controller.session.objects.object_by_id("a")) == (
        pytest.approx(90)
    )


def test_旋转不改变中心(controller: EditController):

    controller.select(["a"])
    before = _center(controller, "a")
    controller.set_heading(37)
    assert _center(controller, "a") == pytest.approx(before)


def test_编辑器绝不产生带缩放的矩阵(controller: EditController):
    """根治 Inkscape F1 天坑：带缩放的载具矩阵会让物件在游戏里错位。"""
    controller.select(["a"])
    for angle in (0, 17, 90, 180, 271, 359):
        controller.set_heading(angle)
        matrix = controller.session.objects.object_by_id("a").local_transform
        assert not matrix.has_scaling(0.001), angle


def test_拖拽旋转(controller: EditController):

    controller.snap = SnapSettings(angle_enabled=False)
    controller.select(["a"])
    cx, cy = _center(controller, "a")
    controller.begin_rotate(cx, cy + 10)  # 光标在正南 = 0°
    heading = controller.commit_rotate(cx - 10, cy)  # 拖到正西 = 顺时针 90°
    assert heading == pytest.approx(90)
    assert effective_heading(controller.session.objects.object_by_id("a")) == (
        pytest.approx(90)
    )


def test_朝向向量按16号约定():
    from rwrmap.core.edit_controller import heading_vector

    assert heading_vector(0) == pytest.approx((0, 1))      # 南
    assert heading_vector(90) == pytest.approx((-1, 0))    # 西
    assert heading_vector(180) == pytest.approx((0, -1))   # 北
    assert heading_vector(270) == pytest.approx((1, 0))    # 东


def test_旋转预览不改文档(controller: EditController):
    controller.snap = SnapSettings(angle_enabled=False)
    controller.select(["a"])
    before = controller.session.objects.document.to_bytes()
    cx, cy = _center(controller, "a")
    controller.begin_rotate(cx, cy + 10)
    assert controller.update_rotate(cx - 10, cy) == pytest.approx(90)
    assert controller.session.objects.document.to_bytes() == before
    controller.cancel_rotate()
    assert controller.session.objects.document.to_bytes() == before


def test_噪声级旋转不算朝向(controller: EditController):

    obj = controller.session.objects.object_by_id("a")
    controller.session.objects.document.set_attr(
        obj.element, "transform", "matrix(0.99999413,-0.00342572,0.00342572,0.99999413,0,0)"
    )
    obj.refresh()
    assert abs(obj.heading) < 1.0
    assert effective_heading(obj) is None


# 与变更通知的联动


def test_删除物件后自动移出选择(controller: EditController):
    from rwrmap.core.commands import RemoveObject

    controller.select(["a", "b"])
    controller.session.execute(RemoveObject("a"))
    assert controller.selection == {"b"}


def test_宏命令是结构性的当且仅当含增删():
    from rwrmap.core.commands import MoveObject, RemoveObject

    assert not MacroCommand([MoveObject("a", 1, 1)]).structural
    assert MacroCommand([MoveObject("a", 1, 1), RemoveObject("b")]).structural


def test_顺序表要缓存(controller: EditController):

    controller.hit_test(105, 105)
    first = controller._order
    controller.hit_test(205, 105)
    assert controller._order is first
    controller.select(["a"])
    controller.nudge(1, 0)
    assert controller._order is None  # 几何变了要作废


def test_点中大矩形里的小物件选小的(controller: EditController):
    """基地矩形动辄上万平米，盖住一片小物件。点谁都返回基地是不能接受的。"""
    session = controller.session
    big = (
        '<rect x="150" y="150" width="200" height="200" id="big_base">'
        "<desc>name = 大基地;</desc></rect>"
    )
    from rwrmap.core.commands import InsertObject

    session.execute(InsertObject("c", big, "big_base"))
    controller.invalidate_index()
    # a 在 (105,105)，完全落在 big_base（世界 75..175）内
    assert controller.hit_test(105, 105) == "a"
    # 空白处才轮到基地
    assert controller.hit_test(160, 160) == "big_base"


def test_容差内的小物件赢过光标下的大矩形(controller: EditController):
    """满图缩放下载具只有几像素宽；差 3cm 就选中背后的基地是不可用的。"""
    from rwrmap.core.commands import InsertObject

    controller.session.execute(
        InsertObject(
            "c",
            '<rect x="150" y="150" width="200" height="200" id="big_base">'
            "<desc>name = 大基地;</desc></rect>",
            "big_base",
        )
    )
    controller.invalidate_index()
    outside = (99.5, 105)  # a 的左边界是 100，差 0.5m
    assert controller.hit_test(*outside) == "big_base"  # 没容差时点中的是基地
    assert controller.hit_test(*outside, tolerance_m=2.0) == "a"


def test_容差不会跨太远(controller: EditController):
    assert controller.hit_test(150, 105, tolerance_m=2.0) is None
