import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")

from PySide6.QtCore import QPointF, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from rwrmap.core.edit_controller import EditController, SnapSettings  # noqa: E402
from rwrmap.core.editing import EditSession  # noqa: E402
from rwrmap.core.map_dir import MapDirectory  # noqa: E402
from rwrmap.core.objects_svg import ObjectsSvg  # noqa: E402
from rwrmap.ui.edit_tool import (  # noqa: E402
    EditTool,
    SelectionOverlay,
    scene_to_world,
    world_to_scene,
)
from rwrmap.ui.preview_window import PreviewWindow  # noqa: E402
from rwrmap.ui.scene import SCENE_SCALE  # noqa: E402
from tests.test_edit_controller import SVG  # noqa: E402


@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def tool(qapp, tmp_path: Path) -> EditTool:
    path = tmp_path / "objects.svg"
    path.write_text(SVG, encoding="utf-8")
    session = EditSession(objects=ObjectsSvg.load(path))
    controller = EditController(
        session=session, snap=SnapSettings(grid_enabled=False, angle_enabled=False)
    )
    return EditTool(controller, SelectionOverlay(controller))


def _center(tool: EditTool, object_id: str):
    return tool.controller.session.objects.object_by_id(object_id).world_center


def test_世界与场景坐标互转():
    assert world_to_scene(10, 20) == QPointF(10 * SCENE_SCALE, 20 * SCENE_SCALE)
    assert scene_to_world(QPointF(10 * SCENE_SCALE, 20 * SCENE_SCALE)) == (10, 20)


def test_点选(tool: EditTool):
    tool.press((105, 105))
    tool.release((105, 105))
    assert tool.controller.selection == {"a"}
    assert tool.mode == "idle"


def test_按住shift加选(tool: EditTool):
    tool.press((105, 105))
    tool.release((105, 105))
    tool.press((205, 105), additive=True)
    tool.release((205, 105), additive=True)
    assert tool.controller.selection == {"a", "b"}


def test_拖拽物件(tool: EditTool):
    tool.press((105, 105))
    assert tool.mode == "drag"
    tool.move((125, 105))
    assert tool.controller.drag_offset == (20, 0)
    tool.release((125, 105))
    assert _center(tool, "a") == pytest.approx((125, 105))


def test_空白处按下是框选(tool: EditTool):
    tool.press((160, 160))
    assert tool.mode == "band"
    tool.move((90, 90))
    tool.release((90, 90))
    assert tool.controller.selection == {"a"}


def test_框选小于阈值算点击(tool: EditTool):
    """点空白时手抖一两像素不该变成"框选了个空框"。"""
    tool.controller.select(["a"])
    tool.press((160, 160))
    tool.move((160.5, 160))
    tool.release((160.5, 160))
    assert tool.controller.selection == frozenset()


def test_Esc取消拖拽(tool: EditTool):
    before = tool.controller.session.objects.document.to_bytes()
    tool.press((105, 105))
    tool.move((300, 300))
    tool.cancel()
    assert tool.mode == "idle"
    assert tool.controller.session.objects.document.to_bytes() == before
    assert tool.controller.selection == {"a"}  # 选择集保留


def test_方向键微调步长跟着网格(tool: EditTool):
    tool.controller.select(["a"])
    tool.controller.snap = SnapSettings(grid_enabled=True, grid_m=5.0)
    tool.nudge(1, 0)
    assert _center(tool, "a")[0] == pytest.approx(110)

    tool.controller.snap = SnapSettings(grid_enabled=False)
    tool.nudge_m = 0.5
    tool.nudge(0, 1)
    assert _center(tool, "a")[1] == pytest.approx(105.5)


def test_选中层压在最上面(tool: EditTool):
    from rwrmap.ui.edit_tool import OVERLAY_Z

    assert tool.overlay.zValue() == OVERLAY_Z


def test_编辑逻辑不许写进视图():

    source = Path("src/rwrmap/ui/edit_tool.py").read_text(encoding="utf-8")
    for forbidden in ("_point_in_polygon", "snap_position", "def hit_test"):
        assert forbidden not in source, f"{forbidden} 属于 core，不该出现在适配层"
    assert "EditController" in source


# 与窗口的集成


@pytest.fixture
def window(qapp, tmp_path: Path) -> PreviewWindow:
    from tests.test_preview_render import MAP_CONFIG, TERRAIN_CFG
    from PIL import Image

    d = tmp_path / "pkg" / "maps" / "demo"
    d.mkdir(parents=True)
    (d / "objects.svg").write_text(SVG, encoding="utf-8")
    (d / "terrain.cfg").write_text(TERRAIN_CFG, encoding="utf-8")
    (d / "map_config.xml").write_text(MAP_CONFIG, encoding="utf-8")
    Image.linear_gradient("L").resize((257, 257)).save(d / "terrain5_heightmap.png")
    return PreviewWindow(MapDirectory.load(d), size=128)


def test_窗口带上了编辑会话与控制器(window: PreviewWindow):
    assert window.session is not None and window.controller is not None
    assert window.overlay in window.scene.items()


def test_编辑模式切换拖动方式(window: PreviewWindow):
    """编辑模式下左键要用来选中，画布平移让给中键。"""
    from PySide6.QtWidgets import QGraphicsView

    assert window.view.dragMode() == QGraphicsView.ScrollHandDrag
    window.edit_check.setChecked(True)
    assert window.view.dragMode() == QGraphicsView.NoDrag
    window.edit_check.setChecked(False)
    assert window.view.dragMode() == QGraphicsView.ScrollHandDrag


def test_关掉编辑模式会清空选择(window: PreviewWindow):
    window.edit_check.setChecked(True)
    window.controller.select(["a"])
    window.edit_check.setChecked(False)
    assert window.controller.selection == frozenset()


def test_吸附开关接到控制器(window: PreviewWindow):
    assert window.controller.snap.grid_enabled
    window.snap_check.setChecked(False)
    assert not window.controller.snap.grid_enabled
    window.angle_snap_check.setChecked(False)
    assert not window.controller.snap.angle_enabled


def test_视图能收到键盘(window: PreviewWindow):
    assert window.view.focusPolicy() == Qt.StrongFocus


# 回归守卫：只有画面上真在显示的东西才能被选中


def test_只有当前模式显示的物件能被选中(window: PreviewWindow):

    assert window.controller.selectable_ids is not None
    shown = {
        shape.object_id
        for shape in window.model.filtered(mode=window.scene.mode)
        if shape.object_id
    }
    assert window.controller.selectable_ids <= shown


def test_关掉图层后不能再选中它(window: PreviewWindow):
    category = next(
        name for name, layer in window.scene.layers.items() if layer.count
    )
    ids_before = set(window.controller.selectable_ids)
    window._set_category_visible(category, False)
    assert window.controller.selectable_ids < ids_before


def test_切模式后覆盖层还在场景里(window: PreviewWindow):
    """rebuild 会清掉场景图元，覆盖层得放回去，否则选中框再也不显示。"""
    window._on_mode_changed(window.scene.mode)
    assert window.overlay.scene() is window.scene


def test_限定可选范围会剔除已选中的物件(qapp, tmp_path: Path):
    from rwrmap.core.objects_svg import ObjectsSvg
    from tests.test_edit_controller import SVG as CTRL_SVG

    path = tmp_path / "objects.svg"
    path.write_text(CTRL_SVG, encoding="utf-8")
    controller = EditController(session=EditSession(objects=ObjectsSvg.load(path)))
    controller.select(["a", "b"])
    controller.set_selectable(["a"])
    assert controller.selection == {"a"}
    assert controller.hit_test(205, 105) is None  # b 不在可选范围里


def test_保存快捷键写盘并留备份(window: PreviewWindow, tmp_path: Path):
    """没有保存入口的话，游戏内闭环验证根本跑不起来。"""
    path = window.map_dir.objects_svg_path
    original = path.read_bytes()

    window.controller.select(["a"])
    window.controller.nudge(5, 0)
    window._save()
    assert path.read_bytes() != original
    assert path.with_suffix(".svg.bak").read_bytes() == original


def test_没有改动时不写盘(window: PreviewWindow):
    path = window.map_dir.objects_svg_path
    before = path.read_bytes()
    window._save()
    assert path.read_bytes() == before
    assert "没有改动" in window.statusBar().currentMessage()


def test_撤销重做快捷键(window: PreviewWindow):
    window.controller.select(["a"])
    before = window.session.objects.object_by_id("a").world_center
    window.controller.nudge(3, 0)
    window._history(undo=True)
    assert window.session.objects.object_by_id("a").world_center == pytest.approx(before)
    window._history(undo=False)
    assert window.session.objects.object_by_id("a").world_center[0] == pytest.approx(
        before[0] + 3
    )


def test_视图里同名事件处理器只能有一个():

    source = Path("src/rwrmap/ui/preview_window.py").read_text(encoding="utf-8")
    for name in ("mousePressEvent", "mouseReleaseEvent", "mouseMoveEvent",
                 "keyPressEvent"):
        assert source.count(f"    def {name}(") == 1, f"{name} 定义了不止一次"


def test_拾取容差跟着缩放走(window: PreviewWindow):
    """放大以后容差应当变小，否则放大了反而更难精确点选。"""
    window.edit_check.setChecked(True)
    window.view.resetTransform()
    window.view._sync_pick_tolerance()
    coarse = window.view._tool.tolerance_m
    window.view.scale(4, 4)
    window.view._sync_pick_tolerance()
    assert window.view._tool.tolerance_m == pytest.approx(coarse / 4)


def test_真实鼠标事件能选中并拖动(window: PreviewWindow):
    """走**解析后的**事件处理器，而不是直接调 EditTool。

    这条是补盲区：之前只验了 `controller.hit_test` 能返回正确物件，没验事件有没有
    走到那儿——而 `mousePressEvent` 被同名方法覆盖了，核心层怎么测都是好的，
    真机上却点什么都没反应，白让用户试了一轮。
    """
    from PySide6.QtCore import QEvent, QPointF
    from PySide6.QtGui import QMouseEvent

    from rwrmap.ui.edit_tool import world_to_scene

    window.resize(800, 600)
    window.edit_check.setChecked(True)
    target = window.session.objects.object_by_id("a")
    window.view.centerOn(world_to_scene(*target.world_center))

    def at(world):
        return QPointF(window.view.mapFromScene(world_to_scene(*world)))

    def send(kind, pos):
        window.view.__class__.__dict__[kind](
            window.view,
            QMouseEvent(
                {"mousePressEvent": QEvent.MouseButtonPress,
                 "mouseMoveEvent": QEvent.MouseMove,
                 "mouseReleaseEvent": QEvent.MouseButtonRelease}[kind],
                pos, pos, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier,
            ),
        )

    start = target.world_center
    send("mousePressEvent", at(start))
    assert window.controller.selection == {"a"}, "按下应当选中物件"
    assert window.view._tool.mode == "drag"

    send("mouseMoveEvent", at((start[0] + 20, start[1])))
    send("mouseReleaseEvent", at((start[0] + 20, start[1])))
    assert window.view._tool.mode == "idle"
    moved = window.session.objects.object_by_id("a").world_center
    assert moved[0] > start[0] + 15, f"应当向东移动约 20m，实际 {moved}"


def _drawn_points(window: PreviewWindow, category: str):
    """取该类别图元里所有点的场景坐标（点状物件走 drawPoints 的那批）。"""
    item = window.scene.layers[category].item
    return [(p.x(), p.y()) for cell in item._points.values() for p in cell]


def test_移动物件后图元跟着动(window: PreviewWindow):

    from rwrmap.ui.edit_tool import world_to_scene

    before = set(_drawn_points(window, "vehicle"))
    target = window.session.objects.object_by_id("a")
    old_point = world_to_scene(*target.world_center)
    assert (old_point.x(), old_point.y()) in before

    window.controller.select(["a"])
    window.controller.nudge(30, 0)

    after = set(_drawn_points(window, "vehicle"))
    assert (old_point.x(), old_point.y()) not in after, "旧位置的图元没被清掉"
    new_point = world_to_scene(*window.session.objects.object_by_id("a").world_center)
    assert (new_point.x(), new_point.y()) in after


def test_撤销后图元也跟着回去(window: PreviewWindow):
    from rwrmap.ui.edit_tool import world_to_scene

    before = set(_drawn_points(window, "vehicle"))
    window.controller.select(["a"])
    window.controller.nudge(30, 0)
    window._history(undo=True)
    assert set(_drawn_points(window, "vehicle")) == before


def test_只重建受影响的类别(window: PreviewWindow):

    prop_item = window.scene.layers["prop"].item
    window.controller.select(["a"])
    window.controller.nudge(5, 0)
    assert window.scene.layers["prop"].item is prop_item  # 没动的类别图元不该被换掉
    assert window.overlay.scene() is window.scene


def test_删除物件后图元消失(window: PreviewWindow):
    from rwrmap.core.commands import RemoveObject

    assert "vehicle" in window.scene.layers
    window.session.execute(RemoveObject("a"))
    # a 是这张图里唯一的载具，整个类别图层都该消失（侧栏也跟着少一项）
    assert "vehicle" not in window.scene.layers


def test_编辑后切到3D会重建(window: PreviewWindow):
    """3D 按类别实例化建成，延迟到真的要看时才重建。"""
    window.controller.select(["a"])
    window.controller.nudge(5, 0)
    assert window._view3d_stale
    old = window._view3d
    window.view_box.setCurrentIndex(1)
    assert not window._view3d_stale
    assert window._view3d is not old


def test_选中就刷新属性不必先移动(window: PreviewWindow):

    assert window.property_panel.object_id is None
    window.controller.select(["a"])
    assert window.property_panel.object_id == "a"
    window.controller.clear_selection()
    assert window.property_panel.object_id is None


def test_中键平移视图(window: PreviewWindow):
    """QGraphicsView 的 ScrollHandDrag 只认左键，编辑模式下中键得自己实现。"""
    from PySide6.QtCore import QEvent, QPointF
    from PySide6.QtGui import QMouseEvent

    window.resize(600, 400)
    window.edit_check.setChecked(True)
    view = window.view
    view.scale(8, 8)  # 先放大，否则整张图都在视口里、根本没有可滚动的余量
    before = view.horizontalScrollBar().value()

    def send(kind, pos, button):
        view.__class__.__dict__[kind](
            view,
            QMouseEvent(
                {"mousePressEvent": QEvent.MouseButtonPress,
                 "mouseMoveEvent": QEvent.MouseMove,
                 "mouseReleaseEvent": QEvent.MouseButtonRelease}[kind],
                pos, pos, button, button, Qt.NoModifier,
            ),
        )

    send("mousePressEvent", QPointF(300, 200), Qt.MiddleButton)
    assert view._pan_from is not None
    send("mouseMoveEvent", QPointF(260, 200), Qt.MiddleButton)
    send("mouseReleaseEvent", QPointF(260, 200), Qt.MiddleButton)
    assert view._pan_from is None
    assert view.horizontalScrollBar().value() != before


def test_旋转手柄在物件外侧且跟着朝向走(window: PreviewWindow):
    import math

    window.controller.select(["a"])
    obj = window.session.objects.object_by_id("a")
    handle = window.controller.rotate_handle()
    cx, cy = obj.world_center
    # 朝向 0 = 南（+y），手柄应当在正南方
    assert handle[0] == pytest.approx(cx, abs=0.01)
    assert handle[1] > cy

    window.controller.set_heading(90)
    handle = window.controller.rotate_handle()
    assert handle[0] < cx
    assert handle[1] == pytest.approx(cy, abs=0.01)
    assert math.hypot(handle[0] - cx, handle[1] - cy) > 4.0


def test_拖手柄旋转(window: PreviewWindow):
    from rwrmap.core.edit_controller import effective_heading

    window.controller.snap.angle_enabled = False
    window.controller.select(["a"])
    tool = window.view._tool
    obj = window.session.objects.object_by_id("a")
    cx, cy = obj.world_center

    tool.press(window.controller.rotate_handle())
    assert tool.mode == "rotate"
    tool.move((cx - 30, cy))
    tool.release((cx - 30, cy))
    assert tool.mode == "idle"
    assert effective_heading(window.session.objects.object_by_id("a")) == (
        pytest.approx(90, abs=0.5)
    )


def test_按住ctrl旋转吸15度(window: PreviewWindow):
    import math

    from rwrmap.core.edit_controller import CTRL_ANGLE_STEP_DEG, effective_heading

    window.controller.snap.angle_enabled = False
    window.controller.select(["a"])
    tool = window.view._tool
    cx, cy = window.session.objects.object_by_id("a").world_center

    from rwrmap.core.edit_controller import heading_vector

    tool.press(window.controller.rotate_handle(), snap=True)
    # 往 100° 方向拖，按住 Ctrl 应当落到 105（15 的倍数）
    dx, dy = heading_vector(100)
    tool.move((cx + 30 * dx, cy + 30 * dy), snap=True)
    tool.release((cx + 30 * dx, cy + 30 * dy), snap=True)
    heading = effective_heading(window.session.objects.object_by_id("a"))
    assert heading == pytest.approx(105, abs=0.01)
    remainder = heading % CTRL_ANGLE_STEP_DEG
    assert min(remainder, CTRL_ANGLE_STEP_DEG - remainder) < 0.01


def test_Esc能取消旋转(window: PreviewWindow):
    before = window.session.objects.document.to_bytes()
    window.controller.select(["a"])
    tool = window.view._tool
    tool.press(window.controller.rotate_handle())
    tool.move((999, 999))
    tool.cancel()
    assert tool.mode == "idle"
    assert window.session.objects.document.to_bytes() == before


def test_侧栏放进滚动区且最小尺寸压得住(window: PreviewWindow):

    from PySide6.QtWidgets import QScrollArea

    dock = window.findChildren(type(window.findChild(QScrollArea).parent()))
    assert dock  # 只是确保能找到
    assert window.property_panel.minimumSizeHint().height() < 400
    assert window.minimumSizeHint().height() < 700


def test_旋转时有实时预览(window: PreviewWindow):
    """和拖拽的虚线预览同一套：过程中不改文档，只把转到那个角度的样子画出来。"""
    before = window.session.objects.document.to_bytes()
    window.controller.snap.angle_enabled = False
    window.controller.select(["a"])
    tool = window.view._tool
    cx, cy = window.session.objects.object_by_id("a").world_center

    assert window.controller.preview_heading is None
    tool.press(window.controller.rotate_handle())
    assert window.controller.preview_heading == pytest.approx(0, abs=0.5)

    tool.move((cx - 30, cy))
    assert window.controller.preview_heading == pytest.approx(90, abs=0.5)
    assert window.session.objects.document.to_bytes() == before  # 还没落盘

    tool.release((cx - 30, cy))
    assert window.controller.preview_heading is None
    assert window.session.objects.document.to_bytes() != before


def test_取消旋转会清掉预览(window: PreviewWindow):
    window.controller.select(["a"])
    tool = window.view._tool
    tool.press(window.controller.rotate_handle())
    tool.move((0, 0))
    assert window.controller.preview_heading is not None
    tool.cancel()
    assert window.controller.preview_heading is None


def test_手柄长度不随缩放变(window: PreviewWindow):
    """用户要求：任何缩放下箭头都是固定长度（屏幕像素）。"""
    import math

    from rwrmap.ui.preview_window import HANDLE_REACH_PX
    from rwrmap.ui.scene import SCENE_SCALE

    window.edit_check.setChecked(True)
    window.controller.select(["a"])
    view = window.view

    def screen_length() -> float:
        obj = window.session.objects.object_by_id("a")
        cx, cy = obj.world_center
        hx, hy = window.controller.rotate_handle()
        scale = abs(view.transform().m11())
        return math.hypot(hx - cx, hy - cy) * SCENE_SCALE * scale

    view.resetTransform()
    view._sync_pick_tolerance()
    assert screen_length() == pytest.approx(HANDLE_REACH_PX, rel=0.01)

    view.scale(6, 6)
    view._sync_pick_tolerance()
    assert screen_length() == pytest.approx(HANDLE_REACH_PX, rel=0.01)


def test_无头调用时手柄退回按物件大小(window: PreviewWindow):
    """core 单独用（没有视图告诉它缩放）时也得能算出手柄位置。"""
    import math

    window.controller.handle_reach_m = None
    window.controller.select(["a"])
    obj = window.session.objects.object_by_id("a")
    cx, cy = obj.world_center
    hx, hy = window.controller.rotate_handle()
    assert math.hypot(hx - cx, hy - cy) >= 4.0


# 保存前"绕圈墙"警告（用户需求：线段变红 + 保存前弹窗）


def _spike_map(qapp, tmp_path):
    """一张带一条正常墙的图，供制造尖刺。"""
    from PIL import Image

    from tests.test_preview_render import MAP_CONFIG, TERRAIN_CFG

    d = tmp_path / "pkg" / "maps" / "demo"
    d.mkdir(parents=True)
    d.joinpath("objects.svg").write_text(
        '<?xml version="1.0" encoding="UTF-8" standalone="no"?>\n'
        '<svg xmlns="http://www.w3.org/2000/svg"'
        ' xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"'
        ' width="2048" height="2048" id="s">'
        '<g inkscape:groupmode="layer" inkscape:label="layer1" id="g1">'
        '<path d="M 100,100 C 130,100 160,110 190,110" id="wall">'
        "<desc>template = SandbagWall1;</desc></path>"
        "</g></svg>\n",
        encoding="utf-8",
    )
    d.joinpath("terrain.cfg").write_text(TERRAIN_CFG, encoding="utf-8")
    d.joinpath("map_config.xml").write_text(MAP_CONFIG, encoding="utf-8")
    Image.linear_gradient("L").resize((257, 257)).save(d / "terrain5_heightmap.png")
    return MapDirectory.load(d)


def test_红色标出绕圈段(qapp, tmp_path: Path):
    """选中墙、拖手柄拉出尖刺后，控制器能报出绕圈段（视图据此画红）。"""
    window = PreviewWindow(_spike_map(qapp, tmp_path), size=128)
    window.controller.select(["wall"])
    assert window.controller.overshooting_path_segments("wall") == []
    # 把第一根手柄狠狠拖到远处 → 弧长暴涨 → 绕圈
    handle_ref = window.controller.path_handles("wall")[0][0]
    window.controller.move_path_handle("wall", handle_ref, dx_m=0, dy_m=200)
    assert window.controller.overshooting_path_segments("wall")


def test_保存前对本次拖出的尖刺弹警告(qapp, tmp_path: Path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    window = PreviewWindow(_spike_map(qapp, tmp_path), size=128)
    window.controller.select(["wall"])
    handle_ref = window.controller.path_handles("wall")[0][0]
    window.controller.move_path_handle("wall", handle_ref, dx_m=0, dy_m=200)

    calls = []
    monkeypatch.setattr(
        QMessageBox, "warning",
        lambda *a, **k: (calls.append(a[1]), QMessageBox.Cancel)[1],
    )
    assert window._confirm_wall_overshoots() is False  # 用户点了取消
    assert calls and "绕" in calls[0]

    # 用户坚持保存
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.Save)
    assert window._confirm_wall_overshoots() is True


def test_原有的墙不触发警告(qapp, tmp_path: Path):
    """只对本次编辑碰过的墙警告——没动过的墙即便有问题也不弹。"""
    window = PreviewWindow(_spike_map(qapp, tmp_path), size=128)
    # 没有任何编辑，touched 为空
    assert window.session.touched_ids == frozenset()
    assert window._confirm_wall_overshoots() is True  # 无需弹窗


def test_拖动整条墙不再崩(tool: EditTool):
    """回归：拖整条墙曾抛 CommandError 卡死工具，现在应当正常移动。"""
    tool.press((0, 0))  # wall: M 0,0 L 100,0，点在墙身
    assert tool.controller.selection == {"wall"}
    tool.move((10, 0))
    tool.release((10, 0))
    assert tool._mode == "idle"
    assert tool.controller.session.objects.object_by_id("wall").element.get("d") == (
        "M 20,0 L 120,0"
    )


def test_提交抛异常也不卡死工具(tool: EditTool, monkeypatch):
    """release 里命令失败必须复位 _mode，否则之后每次 mouseMove 都刷屏报错。"""
    tool.press((0, 0))
    tool.move((10, 0))

    def boom(*a, **k):
        raise RuntimeError("模拟提交失败")

    monkeypatch.setattr(tool.controller, "commit_drag", boom)
    with pytest.raises(RuntimeError):
        tool.release((10, 0))
    # 关键：状态已复位，后续 move 不会再触发"没有正在进行的拖拽"
    assert tool._mode == "idle"
    tool.move((20, 0))  # 不应抛异常
