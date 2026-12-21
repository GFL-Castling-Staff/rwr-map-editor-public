"""预览窗口的无头冒烟测试（QT_QPA_PLATFORM=offscreen）。"""

import os
from pathlib import Path

import pytest
from PIL import Image

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from rwrmap.core.map_dir import MapDirectory  # noqa: E402
from rwrmap.core.render_model import build_scene  # noqa: E402
from rwrmap.ui.preview_window import PreviewWindow, pil_to_pixmap  # noqa: E402
from rwrmap.ui.scene import SCENE_SCALE, PreviewScene  # noqa: E402
from rwrmap.ui.view3d import DRAG_BAND, DRAG_CAMERA, DRAG_OBJECT  # noqa: E402

from tests.test_preview_render import MAP_CONFIG, SVG, TERRAIN_CFG  # noqa: E402


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture
def map_dir(tmp_path: Path) -> MapDirectory:
    pkg = tmp_path / "pkg"
    d = pkg / "maps" / "demo"
    d.mkdir(parents=True)
    (d / "objects.svg").write_text(SVG, encoding="utf-8")
    (d / "terrain.cfg").write_text(TERRAIN_CFG, encoding="utf-8")
    (d / "map_config.xml").write_text(MAP_CONFIG, encoding="utf-8")
    Image.linear_gradient("L").resize((257, 257)).save(d / "terrain5_heightmap.png")
    Image.new("RGB", (16, 16), (120, 100, 80)).save(d / "dirt.png")
    return MapDirectory.load(d)


def test_pil转pixmap(qapp):
    pixmap = pil_to_pixmap(Image.new("RGB", (8, 4), (10, 20, 30)))
    assert pixmap.size().toTuple() == (8, 4)


def test_场景按类别合并图元(qapp, map_dir: MapDirectory):
    """16688 个物件不能变成 16688 个 QGraphicsItem，否则拖不动。"""
    model = build_scene(map_dir.load_objects(), world_size=map_dir.world_size)
    scene = PreviewScene(model)
    scene.rebuild(mode=None)
    # 图元数量 = 类别数（无地形底图时）
    assert len(scene.items()) == len(scene.layers)
    assert len(scene.layers) < len(model.shapes)
    assert sum(layer.count for layer in scene.layers.values()) == len(model.shapes)


def test_场景范围是世界尺寸(qapp, map_dir: MapDirectory):
    model = build_scene(map_dir.load_objects(), world_size=map_dir.world_size)
    scene = PreviewScene(model)
    rect = scene.sceneRect()
    assert rect.width() == pytest.approx(1024 * SCENE_SCALE)


def test_地形底图作为独立图元(qapp, map_dir: MapDirectory):
    model = build_scene(map_dir.load_objects(), world_size=map_dir.world_size)
    scene = PreviewScene(model, pil_to_pixmap(Image.new("RGB", (256, 256))))
    assert scene.terrain_item is not None
    assert scene.terrain_item.zValue() < 0
    scene.set_terrain_visible(False)
    assert not scene.terrain_item.isVisible()


def test_类别开关(qapp, map_dir: MapDirectory):
    model = build_scene(map_dir.load_objects(), world_size=map_dir.world_size)
    scene = PreviewScene(model)
    scene.rebuild(mode=None)
    assert scene.layers["wall"].item.isVisible()
    scene.set_category_visible("wall", False)
    assert not scene.layers["wall"].item.isVisible()
    scene.set_category_visible("不存在的类别", False)  # 不该抛异常


def test_窗口构建并能切模式(qapp, map_dir: MapDirectory):
    window = PreviewWindow(map_dir, size=128)
    assert window.scene.mode == "default"
    assert "vehicle" in window.scene.layers
    before = window.scene.layers["vehicle"].count

    window._on_mode_changed("tdm1")
    assert window.scene.mode == "tdm1"
    assert window.scene.layers["vehicle"].count == before  # 各 1 辆

    ids_default = {s.object_id for s in window.model.filtered(mode="default")}
    ids_tdm1 = {s.object_id for s in window.model.filtered(mode="tdm1")}
    assert "spawn_v" in ids_default and "spawn_v" not in ids_tdm1
    assert "spawn_t" in ids_tdm1


def test_窗口标题与状态栏(qapp, map_dir: MapDirectory):
    window = PreviewWindow(map_dir, size=128)
    assert "demo" in window.windowTitle()
    assert "模式" in window.statusBar().currentMessage()


def test_视图可缩放(qapp, map_dir: MapDirectory):
    window = PreviewWindow(map_dir, size=128)
    before = window.view.transform().m11()
    window.view.scale(2.0, 2.0)
    assert window.view.transform().m11() == pytest.approx(before * 2)


# 性能相关的结构性回归（不测时间，测"保证快"的那些性质）


def _layer_item(map_dir: MapDirectory, category: str):
    model = build_scene(map_dir.load_objects(), world_size=map_dir.world_size)
    scene = PreviewScene(model)
    scene.rebuild(mode=None)
    return scene, scene.layers[category].item


def test_图元按网格分块(qapp, tmp_path: Path):
    """图元必须落进空间索引，否则 paint 无法按 exposedRect 裁剪。"""
    from rwrmap.ui.scene import GRID_CELL_M, ShapeLayerItem

    map_dir = _spread_map(tmp_path)
    _, item = _layer_item(map_dir, "prop")
    assert isinstance(item, ShapeLayerItem)
    # 物件散布在相距远超一个格子的位置上，就该落进不同格子
    assert len(item._points) >= 2, "图元全挤在一个格子里，空间索引没生效"
    assert GRID_CELL_M > 0


def test_按exposedRect裁剪(qapp, tmp_path: Path):
    """只暴露一小块时，参与绘制的格子必须远少于全部。"""
    from PySide6.QtCore import QRectF

    map_dir = _spread_map(tmp_path)
    _, item = _layer_item(map_dir, "prop")
    all_cells = list(item._cells_in(item.boundingRect()))
    corner = QRectF(0, 0, 32, 32)  # 场景左上角一小块
    few = list(item._cells_in(corner))
    assert 0 < len(few) < len(all_cells)


def test_点状图元用drawPoints不进路径(qapp, tmp_path: Path):
    """道具用 QPolygonF + drawPoints，不能再往 QPainterPath 里塞椭圆。"""
    map_dir = _spread_map(tmp_path)
    _, item = _layer_item(map_dir, "prop")
    assert item._points and not item._paths
    assert item._pen_fill.capStyle() == Qt.RoundCap


def test_线状图元才用路径(qapp, map_dir: MapDirectory):
    # 墙是折线 → 进 _lines（只描边）；不进 _paths（多边形填充）、不进 _points
    _, item = _layer_item(map_dir, "wall")
    assert item._lines and not item._paths and not item._points


def test_地形底图不能开设备坐标缓存(qapp, map_dir: MapDirectory):
    """回归守卫：开了 DeviceCoordinateCache 后，放大 20 倍单帧从 9ms 涨到 314ms。"""
    from PySide6.QtWidgets import QGraphicsItem

    window = PreviewWindow(map_dir, size=128)
    assert window.scene.terrain_item is not None
    assert window.scene.terrain_item.cacheMode() == QGraphicsItem.NoCache


def test_交互期间关抗锯齿(qapp, map_dir: MapDirectory):

    from PySide6.QtGui import QPainter

    window = PreviewWindow(map_dir, size=128)
    assert window.view.renderHints() & QPainter.Antialiasing
    window.view.begin_interaction()
    assert not (window.view.renderHints() & QPainter.Antialiasing)
    window.view.end_interaction()  # 定时器到点后恢复


def _spread_map(tmp_path: Path) -> MapDirectory:
    """造一张物件散布在四角的图，用来检验空间索引。"""
    d = tmp_path / "spread" / "maps" / "m"
    d.mkdir(parents=True)
    rects = "".join(
        f'<rect id="p{i}" x="{x}" y="{y}" width="8" height="8">'
        f'<title>rock</title></rect>'
        for i, (x, y) in enumerate([(50, 50), (1900, 50), (50, 1900), (1900, 1900)])
    )
    (d / "objects.svg").write_text(
        '<?xml version="1.0" encoding="UTF-8" standalone="no"?>\n'
        '<svg xmlns="http://www.w3.org/2000/svg"'
        ' xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"'
        ' width="2048" height="2048" id="s">'
        '<g inkscape:groupmode="layer" inkscape:label="layer1" id="g1">'
        f"{rects}</g></svg>\n",
        encoding="utf-8",
    )
    (d / "terrain.cfg").write_text(TERRAIN_CFG, encoding="utf-8")
    (d / "map_config.xml").write_text(MAP_CONFIG, encoding="utf-8")
    return MapDirectory.load(d)


def test_3D视图在窗口构造时就建好(qapp, map_dir: MapDirectory):
    """QQuickWidget 要原生窗口，事后加进 widget 树会触发顶层窗口重建——"""
    window = PreviewWindow(map_dir, size=128)
    assert window._view3d is not None
    assert window.stack.indexOf(window._view3d) >= 0
    assert window.stack.count() == 2


def test_图层开关同时作用于2D与3D(qapp, map_dir: MapDirectory):

    window = PreviewWindow(map_dir, size=128)
    category = next(iter(window.scene.layers))
    window._set_category_visible(category, False)

    assert not window.scene.layers[category].item.isVisible()
    in3d = {c["name"]: c for c in window._view3d.bridge.categories}
    if category in in3d:
        assert in3d[category]["visible"] is False


def test_地形开关同时作用于2D与3D(qapp, map_dir: MapDirectory):
    window = PreviewWindow(map_dir, size=128)
    window._set_terrain_visible(False)
    assert not window.scene.terrain_item.isVisible()
    assert window._view3d.bridge.terrainVisible is False


def test_校验结果被缓存(qapp, map_dir: MapDirectory):

    window = PreviewWindow(map_dir, size=128)
    first = window._report_counts()
    assert window._report_counts() is first


def test_隐形墙在2D也有单独图层(qapp, map_dir: MapDirectory):
    """判定挪到 render_model.categorize 之后，2D/3D 共用同一套类别。"""
    from rwrmap.core.render_model import STYLES, build_scene, template_index

    objects = map_dir.load_objects()
    templates = template_index(objects)
    scene = build_scene(objects, world_size=map_dir.world_size)
    # fixture 的 SVG 里没有隐形墙，这里只断言类别与样式存在且可区分
    assert "wall_invisible" in STYLES
    assert STYLES["wall_invisible"].fill[3] < 255
    assert scene is not None and templates is not None


def test_墙线在2D里够粗够深():

    from rwrmap.core.render_model import STYLES

    wall = STYLES["wall"]
    assert wall.width >= 2.5
    # 深色才压得住土黄/草绿的底
    assert sum(wall.outline[:3]) / 3 < 80


def test_有填充色的折线不被填充(qapp):
    """powerline 导线（POLYLINE）带 fill 色，也绝不能进 _paths 被填成大黑块。"""
    from PySide6.QtCore import QRectF
    from rwrmap.core.render_model import POINT, POLYLINE, STYLES, Shape
    from rwrmap.ui.scene import ShapeLayerItem

    shapes = [
        Shape(category="powerline", kind=POLYLINE,
              points=((0, 0), (200, 0), (200, 200)), object_id="pl"),
        Shape(category="powerline", kind=POINT, points=((0, 0),), object_id="pl"),
    ]
    item = ShapeLayerItem(shapes, STYLES["powerline"], QRectF(0, 0, 4096, 4096))
    assert item._lines and not item._paths   # 导线只描边
    assert item._points                       # 电线杆照常画点


def test_物件库拖放放置(qapp, map_dir: MapDirectory):
    """从物件库放一项：落在目标世界坐标、自动选中、场景收录新 shape。"""
    window = PreviewWindow(map_dir, size=128)
    window._set_edit_mode(True)
    pal = window.palette_panel
    assert pal.list.count() > 0
    # 取第一个载具样品
    idx = next(i for i, it in enumerate(pal._items) if it.kind == "vehicle")
    item = pal.item_at(idx)
    window.view._place_from_palette(item, 300.0, 400.0)
    sel = list(window.controller.selection)
    assert len(sel) == 1
    placed = window.session.objects.object_by_id(sel[0])
    assert placed.world_center == pytest.approx((300.0, 400.0), abs=0.02)
    assert any(s.object_id == sel[0] for s in window.model.shapes)


def test_物件库搜索过滤(qapp, map_dir: MapDirectory):
    window = PreviewWindow(map_dir, size=128)
    pal = window.palette_panel
    total = pal.list.count()
    pal.search.setText("___不存在的名字___")
    assert pal.list.count() == 0
    pal.search.setText("")
    assert pal.list.count() == total


def test_地形层面板_列出与改动信号(qapp, tmp_path: Path):
    """地形层面板：列出层、改贴图转给控制器、发 changed 信号。"""
    from types import SimpleNamespace

    from rwrmap.core.edit_controller import EditController
    from rwrmap.core.editing import EditSession
    from rwrmap.core.objects_svg import ObjectsSvg
    from rwrmap.ui.terrain_panel import TerrainPanel
    from tests.test_terrain_edit import SVG as TERRAIN_SVG

    p = tmp_path / "objects.svg"
    p.write_text(TERRAIN_SVG, encoding="utf-8")
    controller = EditController(session=EditSession(objects=ObjectsSvg.load(p)))
    fake_map = SimpleNamespace(splat_alphas={"grass": None, "sand": None})
    panel = TerrainPanel(controller, fake_map)

    assert panel.table.rowCount() == 2
    fired = []
    panel.changed.connect(lambda: fired.append(1))
    panel.table.cellWidget(1, 1).setCurrentText("wheat.png")
    assert controller.terrain_layers()[1].texture == "wheat.png"
    assert fired  # 改动发了信号（窗口据此重渲染地表）

    # 加层 / 删层
    panel._add()
    assert panel.table.rowCount() == 3
    panel.table.selectRow(2)
    panel._remove()
    assert panel.table.rowCount() == 2


def test_隐形阻挡体用斜纹填充(qapp):

    from PySide6.QtCore import Qt, QRectF
    from rwrmap.core.render_model import POLYGON, STYLES, Shape
    from rwrmap.ui.scene import ShapeLayerItem

    bar = [Shape(category="invisible_barrier", kind=POLYGON,
                 points=((0, 0), (10, 0), (10, 10), (0, 10)), object_id="b")]
    item = ShapeLayerItem(bar, STYLES["invisible_barrier"], QRectF(0, 0, 4096, 4096))
    assert item._brush.style() == Qt.FDiagPattern
    base = [Shape(category="base", kind=POLYGON,
                  points=((0, 0), (10, 0), (10, 10), (0, 10)), object_id="x")]
    solid = ShapeLayerItem(base, STYLES["base"], QRectF(0, 0, 4096, 4096))
    assert solid._brush.style() == Qt.SolidPattern


#
# 判据统一用 Qt 自己的投影：把目标盒子的中心投到屏幕，点那个像素，必须选中它。

# 视角就会选错（yaw 符号反了），这里的透视用例正好是它的守卫。


def _show3d(window, size=(800, 600)):
    """把窗口显示出来并切到 3D 页。

    **只 resize/show 那个 QQuickWidget 是不够的**：它在 QStackedWidget 里，
    没走过窗口布局的话 QML 根 Item 的几何一直是 0×0，View3D.width 为 0，
    投影就全塌成 (0, 0)——拾取测试会莫名其妙地全部"点不中"。
    """
    window.resize(*size)
    window.show()
    window._on_view_changed(1)
    QApplication.processEvents()
    view = window._view3d
    root = view.rootObject()
    if root is None:
        pytest.skip(f"QML 未能加载：{[e.toString() for e in view.errors()]}")
    if view.width() <= 0 or view.height() <= 0:
        pytest.skip("3D 视图没有实际尺寸（窗口系统未给出几何）")
    return root


def _box_of(window, object_id: str):
    for box in window._view3d.bridge.visible_boxes():
        if box.object_id == object_id:
            return box
    pytest.skip(f"3D 场景里没有 {object_id} 的盒子")


def _click_on(window, root, object_id: str, modifiers: int = 0):
    """完整走一遍"按下→没移动→松开"，与 QML 的 MouseArea 契约一致。

    **别只调 `_on_3d_pick`**：编辑模式下按下时就会先做一次选择判定，
    只测拾取那一半会漏掉两次判定互相抵消的情况（Shift 加选被异或掉那次就是这么漏的）。
    """
    box = _box_of(window, object_id)
    pixel = root.projectToViewport(*box.center)
    mode = window._begin_3d_drag(pixel.x(), pixel.y(), modifiers)
    window._end_3d_drag(False)  # dragged = false ⇒ 不提交
    # QML：只有框选/相机那两支才在松手时补发拾取（拖物件支按下时已经选过）
    if mode != DRAG_OBJECT:
        window._on_3d_pick(pixel.x(), pixel.y(), modifiers)
    return mode


def test_3D顶视点击选中物件(qapp, map_dir: MapDirectory):
    window = PreviewWindow(map_dir, size=128)
    root = _show3d(window)
    _click_on(window, root, "bld")
    assert window.controller.selection == frozenset({"bld"})


def test_3D转过视角也能选中(qapp, map_dir: MapDirectory):
    """相机一旦偏航，顶视反投影那套就会选到别处——这条是它的回归守卫。"""
    window = PreviewWindow(map_dir, size=128)
    root = _show3d(window)
    root.setProperty("orbitYaw", 40.0)
    QApplication.processEvents()
    _click_on(window, root, "bld")
    assert window.controller.selection == frozenset({"bld"})


def test_3D透视视角也能选中(qapp, map_dir: MapDirectory):
    """游戏视角（透视 + 俯角）下靠的是射线∩盒子，不再是反投影。"""
    window = PreviewWindow(map_dir, size=128)
    root = _show3d(window)
    window._view3d.bridge.set_orthographic(False)
    root.setProperty("orbitPitch", -35.0)
    root.setProperty("orbitYaw", 25.0)
    root.setProperty("orbitDistance", 500.0)
    QApplication.processEvents()
    _click_on(window, root, "bld")
    assert window.controller.selection == frozenset({"bld"})


def test_3D按住shift是加选(qapp, map_dir: MapDirectory):
    """编辑模式下走完整的按下→松开：加选必须真的留在选择集里。"""
    window = PreviewWindow(map_dir, size=128)
    window._set_edit_mode(True)
    root = _show3d(window)
    window.controller.select(["w1"])
    _click_on(window, root, "bld", modifiers=int(Qt.ShiftModifier.value))
    assert window.controller.selection == frozenset({"w1", "bld"})


def test_3D按住shift点已选中的是取消选中(qapp, map_dir: MapDirectory):
    """与 2D 的 EditTool.press 同一支。"""
    window = PreviewWindow(map_dir, size=128)
    window._set_edit_mode(True)
    root = _show3d(window)
    window.controller.select(["w1", "bld"])
    _click_on(window, root, "bld", modifiers=int(Qt.ShiftModifier.value))
    assert window.controller.selection == frozenset({"w1"})


def test_3D不开编辑模式时点击仍然只是选中(qapp, map_dir: MapDirectory):
    """编辑模式关着时按下不抢左键，松手那一下的拾取还得照常选中。"""
    window = PreviewWindow(map_dir, size=128)
    window._set_edit_mode(False)
    root = _show3d(window)
    _click_on(window, root, "bld")
    assert window.controller.selection == frozenset({"bld"})


def test_3D点图外清空选中(qapp, map_dir: MapDirectory):
    """顶视预设留了 8% 边距，左上角那几像素在地图之外——点那儿等于点空白。"""
    window = PreviewWindow(map_dir, size=128)
    _show3d(window)
    window.controller.select(["bld"])
    window._on_3d_pick(1.0, 1.0, 0)
    assert window.controller.selection == frozenset()


def test_3D关掉的类别点不中(qapp, map_dir: MapDirectory):
    """画面上没有的东西不该被点中（2D 侧同样的规矩见 selectable_ids）。"""
    window = PreviewWindow(map_dir, size=128)
    root = _show3d(window)
    box = _box_of(window, "bld")
    pixel = root.projectToViewport(*box.center)
    window._set_category_visible(box.category, False)
    window._on_3d_pick(pixel.x(), pixel.y(), 0)
    assert window.controller.selection == frozenset()


def test_相机状态取实时值而非预设(qapp, map_dir: MapDirectory):
    """用户缩放/平移过之后，拾取必须按当前相机算。"""
    window = PreviewWindow(map_dir, size=128)
    root = _show3d(window)
    root.setProperty("viewSpan", 300.0)
    root.setProperty("orbitYaw", -12.0)
    QApplication.processEvents()
    rig = window._camera_rig()
    assert rig.span == pytest.approx(300.0)
    assert rig.yaw_deg == pytest.approx(-12.0)
    assert rig.viewport == (window._view3d.width(), window._view3d.height())


def _pixel_of(root, world_x: float, world_y: float, height: float = 0.0):
    """世界点在 3D 视口里的像素（顶视正交下与高度无关）。"""
    point = root.projectToViewport(world_x, height, world_y)
    return point.x(), point.y()


def _center_of(window, object_id: str):
    return window.session.objects.object_by_id(object_id).world_center


def test_3D拖拽移动物件(qapp, map_dir: MapDirectory):
    """拖拽 = 按下 → 移动 → 松手，落点由光标射线打到地面算出来。"""
    window = PreviewWindow(map_dir, size=128)
    window._set_edit_mode(True)
    root = _show3d(window)
    before = _center_of(window, "bld")

    press = _pixel_of(root, *before)
    assert window._begin_3d_drag(*press, 0) == DRAG_OBJECT
    window._update_3d_drag(*_pixel_of(root, before[0] + 20.0, before[1]))
    window._end_3d_drag(True)

    after = _center_of(window, "bld")
    assert after == pytest.approx((before[0] + 20.0, before[1]), abs=0.05)


def test_3D拖拽只产生一步撤销(qapp, map_dir: MapDirectory):
    window = PreviewWindow(map_dir, size=128)
    window._set_edit_mode(True)
    root = _show3d(window)
    before = _center_of(window, "bld")

    window._begin_3d_drag(*_pixel_of(root, *before), 0)
    window._update_3d_drag(*_pixel_of(root, before[0] + 5.0, before[1] + 7.0))
    window._end_3d_drag(True)
    assert _center_of(window, "bld") != pytest.approx(before, abs=0.01)

    window.session.undo()
    assert _center_of(window, "bld") == pytest.approx(before, abs=1e-6)


def test_3D拖拽中不改文档只改预览(qapp, map_dir: MapDirectory):
    """与 2D 一致：过程中只动画面，松手才写文档（否则一次拖拽几十步撤销）。"""
    import struct

    window = PreviewWindow(map_dir, size=128)
    window._set_edit_mode(True)
    root = _show3d(window)
    before = _center_of(window, "bld")
    category = _box_of(window, "bld").category
    instancing = window._view3d.bridge.instancingFor(category)
    index = instancing.indices_of("bld")[0]

    def translation():
        buffer, _ = instancing.getInstanceBuffer()
        entry = bytes(buffer)[index * 80:(index + 1) * 80]
        values = struct.unpack("<20f", entry)
        return values[3], values[7], values[11]

    origin = translation()
    window._begin_3d_drag(*_pixel_of(root, *before), 0)
    window._update_3d_drag(*_pixel_of(root, before[0] + 12.0, before[1]))

    assert _center_of(window, "bld") == pytest.approx(before, abs=1e-6)  # 文档没动
    moved = translation()
    assert moved[0] == pytest.approx(origin[0] + 12.0, abs=0.05)  # 画面动了
    assert moved[2] == pytest.approx(origin[2], abs=0.05)

    window._end_3d_drag(False)  # 取消：预览要退回去
    assert translation() == pytest.approx(origin, abs=1e-6)
    assert _center_of(window, "bld") == pytest.approx(before, abs=1e-6)


def test_3D顶视按空白处是框选(qapp, map_dir: MapDirectory):
    """顶视正交是"和 2D 等效"的那一档，空白处拖拽给橡皮筋多选。"""
    window = PreviewWindow(map_dir, size=128)
    window._set_edit_mode(True)
    _show3d(window)
    assert window._begin_3d_drag(1.0, 1.0, 0) == DRAG_BAND


def test_3D转过视角后空白处归相机(qapp, map_dir: MapDirectory):
    """转过角度以后左键必须还给相机——3D 里没它就没法用。"""
    window = PreviewWindow(map_dir, size=128)
    window._set_edit_mode(True)
    root = _show3d(window)
    root.setProperty("orbitPitch", -40.0)
    QApplication.processEvents()
    assert window._begin_3d_drag(1.0, 1.0, 0) == DRAG_CAMERA


def test_3D框选选中矩形内的物件(qapp, map_dir: MapDirectory):
    window = PreviewWindow(map_dir, size=128)
    window._set_edit_mode(True)
    root = _show3d(window)
    target = _center_of(window, "bld")
    start = _pixel_of(root, target[0] - 40.0, target[1] - 40.0)
    end = _pixel_of(root, target[0] + 40.0, target[1] + 40.0)

    assert window._begin_3d_drag(*start, 0) == DRAG_BAND
    window._update_3d_drag(*end)
    window._end_3d_drag(True)
    assert "bld" in window.controller.selection
    assert "spawn_v" not in window.controller.selection  # 框外的不选


def test_3D不开编辑模式不拖物件(qapp, map_dir: MapDirectory):
    window = PreviewWindow(map_dir, size=128)
    window._set_edit_mode(False)
    root = _show3d(window)
    press = _pixel_of(root, *_center_of(window, "bld"))
    assert window._begin_3d_drag(*press, 0) == DRAG_CAMERA


def test_3D删除选中并可撤销(qapp, map_dir: MapDirectory):
    from PySide6.QtCore import Qt

    window = PreviewWindow(map_dir, size=128)
    window._set_edit_mode(True)
    _show3d(window)
    window.controller.select(["bld"])
    assert window._on_3d_key(int(Qt.Key_Delete), 0) is True
    assert window.session.objects.object_by_id("bld") is None
    assert not any(s.object_id == "bld" for s in window.model.shapes)

    window.session.undo()
    assert window.session.objects.object_by_id("bld") is not None


def test_3D方向键按屏幕方向微调(qapp, map_dir: MapDirectory):
    """相机转过 90° 之后，按「右」仍然要往画面右边走，而不是往世界 +x 走。"""
    from PySide6.QtCore import Qt

    window = PreviewWindow(map_dir, size=128)
    window._set_edit_mode(True)
    root = _show3d(window)
    root.setProperty("orbitYaw", 90.0)
    QApplication.processEvents()
    window.controller.select(["bld"])
    before = _center_of(window, "bld")

    assert window._on_3d_key(int(Qt.Key_Right), 0) is True
    after = _center_of(window, "bld")
    step = window.controller.snap.grid_m
    # yaw=90：画面右 = 世界 -y
    assert after == pytest.approx((before[0], before[1] - step), abs=1e-6)


def test_3D默认顶视下上下方向键也管用(qapp, map_dir: MapDirectory):
    """正俯视时视线的水平投影是零——拿它当"屏幕上"方向会让上下键整个失灵。"""
    from PySide6.QtCore import Qt

    window = PreviewWindow(map_dir, size=128)
    window._set_edit_mode(True)
    _show3d(window)
    window.controller.select(["bld"])
    before = _center_of(window, "bld")

    assert window._on_3d_key(int(Qt.Key_Up), 0) is True
    after = _center_of(window, "bld")
    step = window.controller.snap.grid_m
    # 顶视 yaw=0：画面上 = 世界 -y（北）
    assert after == pytest.approx((before[0], before[1] - step), abs=1e-6)


def test_3D旋转键按吸附步长转(qapp, map_dir: MapDirectory):
    from PySide6.QtCore import Qt

    window = PreviewWindow(map_dir, size=128)
    window._set_edit_mode(True)
    _show3d(window)
    window.controller.select(["spawn_v"])
    before = window.session.objects.object_by_id("spawn_v").heading

    assert window._on_3d_key(int(Qt.Key_BracketRight), 0) is True
    after = window.session.objects.object_by_id("spawn_v").heading
    assert (after - before) % 360 == pytest.approx(window.controller.snap.angle_deg, abs=0.01)


def test_3D拖放放置到光标下的地面(qapp, map_dir: MapDirectory):
    from PySide6.QtCore import QMimeData

    from rwrmap.ui.palette_panel import PALETTE_MIME

    window = PreviewWindow(map_dir, size=128)
    window._set_edit_mode(True)
    root = _show3d(window)
    index = next(i for i, it in enumerate(window.palette_panel._items) if it.kind == "vehicle")
    mime = QMimeData()
    mime.setData(PALETTE_MIME, str(index).encode())

    target = (300.0, 400.0)
    assert window._on_3d_drop(mime, *_pixel_of(root, *target)) is True
    placed = list(window.controller.selection)
    assert len(placed) == 1
    assert _center_of(window, placed[0]) == pytest.approx(target, abs=0.05)


def test_3D里编辑只重建受影响的类别(qapp, map_dir: MapDirectory):

    window = PreviewWindow(map_dir, size=128)
    window._set_edit_mode(True)
    root = _show3d(window)
    rebuilt: list[str] = []
    original = window._view3d.bridge.rebuild_category

    def spy(category, boxes):
        rebuilt.append(category)
        original(category, boxes)

    window._view3d.bridge.rebuild_category = spy
    window.controller.select(["bld"])
    window.controller.move_selection(3.0, 0.0)

    assert rebuilt == [_box_of(window, "bld").category]
    # 就地重建过了，就不该再标脏（标脏 = 切视图时整份重来）
    assert window._view3d_stale is False
    assert _box_of(window, "bld").center[0] == pytest.approx(_center_of(window, "bld")[0], abs=0.01)

def test_3D里拖完2D视图跟着变(qapp, map_dir: MapDirectory):

    window = PreviewWindow(map_dir, size=128)
    window._set_edit_mode(True)
    root = _show3d(window)
    before = _center_of(window, "bld")
    shape_before = next(s for s in window.model.shapes if s.object_id == "bld").points

    window._begin_3d_drag(*_pixel_of(root, *before), 0)
    window._update_3d_drag(*_pixel_of(root, before[0] + 9.0, before[1]))
    window._end_3d_drag(True)

    shape_after = next(s for s in window.model.shapes if s.object_id == "bld").points
    assert shape_after != shape_before
    assert shape_after[0][0] == pytest.approx(shape_before[0][0] + 9.0, abs=0.05)
    assert shape_after[0][1] == pytest.approx(shape_before[0][1], abs=0.05)


def test_改了desc之后3D用的是新高度(qapp, map_dir: MapDirectory):
    """desc 表是缓存的——缓存不跟着变更走，改完楼高 3D 里还是老样子。"""
    from rwrmap.core.commands import SetDescEntry

    window = PreviewWindow(map_dir, size=128)
    window._set_edit_mode(True)
    _show3d(window)
    before = _box_of(window, "bld").size[1]

    window.session.execute(SetDescEntry("bld", "height", str(before + 6.0)))
    assert _box_of(window, "bld").size[1] == pytest.approx(before + 6.0, abs=0.01)

def test_拖到一半切视图不会卡住(qapp, map_dir: MapDirectory):
    """审读门存疑项：拖拽中途切视图/关编辑模式，控制器不能停在"拖拽中"。"""
    window = PreviewWindow(map_dir, size=128)
    window._set_edit_mode(True)
    root = _show3d(window)
    before = _center_of(window, "bld")
    window._begin_3d_drag(*_pixel_of(root, *before), 0)
    assert window.controller.dragging

    window._on_view_changed(0)  # 切回 2D
    assert not window.controller.dragging
    assert _center_of(window, "bld") == pytest.approx(before, abs=1e-6)  # 没提交

    window._on_view_changed(1)
    window._begin_3d_drag(*_pixel_of(root, *before), 0)
    window._set_edit_mode(False)  # 关掉编辑模式
    assert not window.controller.dragging
