"""3D 视图的结构性测试。"""

import os
import struct
from pathlib import Path

import pytest
from PIL import Image

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402
from PySide6.QtTest import QSignalSpy  # noqa: E402

from rwrmap.core.map_dir import MapDirectory  # noqa: E402
from rwrmap.core.render_model import build_scene, template_index  # noqa: E402
from rwrmap.core.scene3d import FLAT_CATEGORIES, BoxInstance, build_scene3d  # noqa: E402
from rwrmap.core.terrain_mesh import build_terrain_mesh, make_height_sampler  # noqa: E402
from rwrmap.ui.view3d import (  # noqa: E402
    CAMERA_PRESETS,
    CUBE_UNIT,
    QML_FILE,
    BoxInstancing,
    Scene3DBridge,
    Scene3DWidget,
    TerrainGeometry,
    TerrainTexture,
    force_d3d11,
    pack_instances,
)

from tests.test_scene3d import MAP_CONFIG, SVG, TERRAIN_CFG  # noqa: E402


@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def map_dir(tmp_path: Path) -> MapDirectory:
    d = tmp_path / "pkg" / "maps" / "m"
    d.mkdir(parents=True)
    (d / "objects.svg").write_text(SVG, encoding="utf-8")
    (d / "terrain.cfg").write_text(TERRAIN_CFG, encoding="utf-8")
    (d / "map_config.xml").write_text(MAP_CONFIG, encoding="utf-8")
    Image.linear_gradient("L").resize((257, 257)).save(d / "terrain5_heightmap.png")
    return MapDirectory.load(d)


@pytest.fixture
def bridge(qapp, map_dir: MapDirectory) -> Scene3DBridge:
    objects = map_dir.load_objects()
    scene = build_scene(objects, world_size=map_dir.world_size)
    scene3d = build_scene3d(
        scene,
        descs={o.id: o.desc.to_dict() for o in objects.objects if o.id},
        templates=template_index(objects),
        sample_height=make_height_sampler(map_dir),
    )
    return Scene3DBridge(
        scene3d,
        build_terrain_mesh(map_dir, spacing_m=32.0),
        Image.new("RGB", (64, 64), (100, 100, 100)),
    )


# 实例缓冲


def test_实例条目是80字节():
    boxes = [BoxInstance("building", (1, 2, 3), (10, 4, 20))]
    data = pack_instances(boxes)
    assert len(data) == 80  # row0/row1/row2/color/customData 各 4 个 float


def test_平移在矩阵第四列():
    box = BoxInstance("building", (11, 22, 33), (100, 100, 100))
    values = struct.unpack("<20f", pack_instances([box]))
    assert values[3] == pytest.approx(11)   # row0 的第 4 项
    assert values[7] == pytest.approx(22)
    assert values[11] == pytest.approx(33)


def test_缩放按cube单位归一():
    """内置 #Cube 边长 100，所以 20m 宽要缩到 0.2。"""
    box = BoxInstance("building", (0, 0, 0), (20, 8, 40))
    values = struct.unpack("<20f", pack_instances([box]))
    assert values[0] == pytest.approx(20 / CUBE_UNIT)
    assert values[5] == pytest.approx(8 / CUBE_UNIT)
    assert values[10] == pytest.approx(40 / CUBE_UNIT)


def test_偏航写进旋转分量():
    import math

    box = BoxInstance("wall", (0, 0, 0), (100, 100, 100), yaw=90.0)
    values = struct.unpack("<20f", pack_instances([box]))
    assert values[0] == pytest.approx(math.cos(math.radians(90)), abs=1e-6)
    assert values[2] == pytest.approx(math.sin(math.radians(90)), abs=1e-6)


def test_颜色取自样式表():
    from rwrmap.core.render_model import STYLES

    box = BoxInstance("vehicle", (0, 0, 0), (1, 1, 1))
    values = struct.unpack("<20f", pack_instances([box]))
    red, green, blue, _ = STYLES["vehicle"].fill
    assert values[12:15] == pytest.approx((red / 255, green / 255, blue / 255))


def test_高亮实例用高亮色其余本色(qapp):
    from rwrmap.ui.view3d import HIGHLIGHT_FILL

    boxes = [BoxInstance("vehicle", (0, 0, 0), (1, 1, 1)),
             BoxInstance("vehicle", (5, 0, 0), (1, 1, 1))]
    data = pack_instances(boxes, highlight_indices={1})
    v0 = struct.unpack_from("<20f", data, 0)
    v1 = struct.unpack_from("<20f", data, 80)
    hr, hg, hb, ha = (c / 255 for c in HIGHLIGHT_FILL)
    assert v1[12:16] == pytest.approx((hr, hg, hb, ha))    # 第 2 个高亮
    assert v0[12:16] != pytest.approx((hr, hg, hb, ha))    # 第 1 个本色


def test_桥选中集点亮对应物件的实例(bridge: Scene3DBridge):
    # 从场景里挑一个有 object_id 的类别与物件
    cat = next(c for c, inst in bridge._instancings.items() if inst._by_object)
    inst = bridge._instancings[cat]
    obj_id = next(iter(inst._by_object))
    expect = set(inst.indices_of(obj_id))

    bridge.set_selection([obj_id])
    assert bridge.selection == frozenset([obj_id])
    assert set(inst._highlight) == expect
    # 取消选中 → 高亮清空
    bridge.set_selection([])
    assert set(inst._highlight) == set()


def test_高亮与重灌发出真实实例表变更信号(qapp):
    """CPU 缓冲改变还须通知 Qt；仅检查打包字节抓不到漏标脏。"""
    from rwrmap.ui.view3d import HIGHLIGHT_FILL

    box = BoxInstance("vehicle", (1, 2, 3), (1, 1, 1))
    instancing = BoxInstancing([box])
    spy = QSignalSpy(instancing.instanceTableChanged)
    assert spy.isValid()

    instancing.set_highlight({0})
    assert spy.count() > 0
    buffer, count = instancing.getInstanceBuffer()
    assert count == 1
    assert struct.unpack("<20f", bytes(buffer))[12:16] == pytest.approx(
        tuple(channel / 255 for channel in HIGHLIGHT_FILL)
    )

    before = spy.count()
    instancing.set_boxes([box, BoxInstance("vehicle", (4, 5, 6), (1, 1, 1))])
    assert spy.count() > before
    buffer, count = instancing.getInstanceBuffer()
    assert count == 2 and len(buffer) == 160
    values = struct.unpack_from("<20f", bytes(buffer), 80)
    assert (values[3], values[7], values[11]) == pytest.approx((4, 5, 6))


def test_拖拽偏移与取消发出真实实例表变更信号(qapp):
    """拖拽预览及取消都必须刷新 Qt 实例表，且不能改原始盒子。"""
    box = BoxInstance("vehicle", (1, 2, 3), (1, 1, 1))
    instancing = BoxInstancing([box])
    original = bytes(instancing.getInstanceBuffer()[0])
    spy = QSignalSpy(instancing.instanceTableChanged)
    assert spy.isValid()

    instancing.offset_instances({0}, 10, 20, 30)
    assert spy.count() > 0
    values = struct.unpack("<20f", bytes(instancing.getInstanceBuffer()[0]))
    assert (values[3], values[7], values[11]) == pytest.approx((11, 22, 33))
    assert instancing.boxes[0].center == (1, 2, 3)

    before = spy.count()
    instancing.offset_instances(set(), 0, 0, 0)
    assert spy.count() > before
    assert bytes(instancing.getInstanceBuffer()[0]) == original


def test_重建类别后保留选中高亮(bridge: Scene3DBridge):
    cat = next(c for c, inst in bridge._instancings.items() if inst._by_object)
    inst = bridge._instancings[cat]
    obj_id = next(iter(inst._by_object))
    bridge.set_selection([obj_id])
    # 用原盒子重灌该类别，选中应自动重新点亮
    bridge.rebuild_category(cat, list(inst._boxes))
    assert set(inst._highlight) == set(inst.indices_of(obj_id))


def test_实例化回调返回元组(qapp):
    """PySide6 6.11 的约定：不传参、返回 (缓冲区, 实例数)。

    写成单参或只返回 QByteArray 都只在**真实图形后端**下才报错，
    offscreen 测不出来——所以这条测试专门盯住它。
    """
    boxes = [BoxInstance("prop", (0, 0, 0), (1, 1, 1))] * 3
    instancing = BoxInstancing(boxes)
    result = instancing.getInstanceBuffer()
    assert isinstance(result, tuple) and len(result) == 2
    buffer, count = result
    assert count == 3
    assert len(buffer) == 3 * 80


# 地形资源


def test_地形几何的步长与包围盒(qapp, map_dir: MapDirectory):
    mesh = build_terrain_mesh(map_dir, spacing_m=64.0)
    geometry = TerrainGeometry(mesh)
    assert geometry.stride() == 32
    assert geometry.attributeCount() == 4  # position/normal/uv/index
    assert geometry.boundsMax().x() == pytest.approx(1024)


def test_地形贴图(qapp):
    texture = TerrainTexture(Image.new("RGBA", (8, 4), (1, 2, 3, 255)))
    assert texture.size().toTuple() == (8, 4)
    assert len(texture.textureData()) == 8 * 4 * 4


# 桥与窗口


def test_桥暴露给QML的属性(bridge: Scene3DBridge):
    assert bridge.worldSize == pytest.approx(1024)
    assert bridge.terrainGeometry is not None
    assert bridge.terrainTexture is not None
    assert bridge.orthographic is True
    categories = bridge.categories
    assert categories and all({"name", "color", "count", "visible"} <= set(c) for c in categories)


def test_贴地类别走半透明(bridge: Scene3DBridge):
    """基地 87m 见方，不透明的话会把地形整个盖掉。"""
    by_name = {c["name"]: c for c in bridge.categories}
    if "base" in by_name:
        assert by_name["base"]["blended"] is True
        assert by_name["base"]["opacity"] < 1.0
    solids = [c for c in bridge.categories if not c["blended"]]
    assert solids and all(c["opacity"] == 1.0 for c in solids)
    assert "base" in FLAT_CATEGORIES


def test_按类别取实例化对象(bridge: Scene3DBridge):
    name = bridge.categories[0]["name"]
    assert bridge.instancingFor(name) is not None
    assert bridge.instancingFor("不存在的类别") is None


def test_实例数与盒子数一致(bridge: Scene3DBridge):
    counts = bridge.instance_counts()
    assert sum(counts.values()) > 0
    for category, item in bridge._instancings.items():
        assert counts[category] == item.count


def test_可见性开关(bridge: Scene3DBridge):
    name = bridge.categories[0]["name"]
    bridge.set_category_visible(name, False)
    assert {c["name"]: c["visible"] for c in bridge.categories}[name] is False
    bridge.set_terrain_visible(False)
    assert bridge.terrainVisible is False


def test_正交透视切换(bridge: Scene3DBridge):
    bridge.set_orthographic(False)
    assert bridge.orthographic is False
    bridge.set_orthographic(True)
    assert bridge.orthographic is True


def test_相机预设齐全():
    keys = [p.key for p in CAMERA_PRESETS]
    assert keys == ["top", "game", "free"]
    top = CAMERA_PRESETS[0]
    assert top.orthographic and top.pitch == -90  # 顶视正交，与 2D 对齐
    assert not CAMERA_PRESETS[1].orthographic


def test_qml文件存在且能加载(qapp, bridge: Scene3DBridge):
    assert QML_FILE.is_file()
    widget = Scene3DWidget(bridge)
    assert widget.errors() == []
    assert widget.rootObject() is not None


def test_预设可套用不报错(qapp, bridge: Scene3DBridge):
    widget = Scene3DWidget(bridge)
    for preset in CAMERA_PRESETS:
        widget.apply_preset(preset)
    assert widget.errors() == []


def test_强制d3d11(monkeypatch):
    monkeypatch.delenv("QSG_RHI_BACKEND", raising=False)
    force_d3d11()
    assert os.environ["QSG_RHI_BACKEND"] == "d3d11"


def test_交给QML的对象必须是Cpp所有权(qapp, bridge: Scene3DBridge):
    """默认的 JavaScriptOwnership 会让这些对象被 GC 回收。

    症状：转一会镜头，全图物件消失、原点冒出一个巨型红方块——因为 C++ 侧还在
    回调已被回收的实例化对象。
    """
    from PySide6.QtQml import QQmlEngine

    cpp = QQmlEngine.ObjectOwnership.CppOwnership
    targets = [bridge.terrainGeometry, bridge.terrainTexture, *bridge._instancings.values()]
    assert targets
    for obj in targets:
        assert QQmlEngine.objectOwnership(obj) == cpp


def test_强制GC后实例缓冲仍完好(qapp, bridge: Scene3DBridge):
    import gc

    for _ in range(20):
        gc.collect()
    for instancing in bridge._instancings.values():
        buffer, count = instancing.getInstanceBuffer()
        assert count > 0
        assert len(buffer) == count * 80


def test_类别表被缓存(qapp, bridge: Scene3DBridge):
    """QML 每帧都可能读它，每次重建列表是白烧 CPU。"""
    assert bridge.categories is bridge.categories
    name = bridge.categories[0]["name"]
    bridge.set_category_visible(name, False)
    # 改了可见性要失效重建
    assert bridge.categories[0]["visible"] is False


def test_正交倍率有下限保护(qapp, bridge: Scene3DBridge):
    """构建瞬间 view.width 是 0，直接相除会得到 0，
    Qt 会每帧刷 "magnification must be greater than zero"，正交视图直接废掉。"""
    qml = QML_FILE.read_text(encoding="utf-8")
    assert "Math.max" in qml
    assert "horizontalMagnification" in qml
    # 倍率表达式必须带保护
    for line in qml.splitlines():
        if "Magnification:" in line:
            assert "Math.max" in line


def test_自己实现相机控制而不是用OrbitCameraController():
    """OrbitCameraController 的滚轮是推拉相机，对正交相机毫无作用——
    表现为"正交下滚轮没反应"。"""
    qml = QML_FILE.read_text(encoding="utf-8")
    # 注意只看实际用法，别被注释里提到的名字误伤
    assert "import QtQuick3D.Helpers" not in qml
    assert "OrbitCameraController {" not in qml
    assert "onWheel" in qml
    # 正交走 viewSpan，透视走 orbitDistance
    assert "viewSpan" in qml and "orbitDistance" in qml


def test_游戏视角锁俯仰():

    presets = {p.key: p for p in CAMERA_PRESETS}
    assert presets["game"].lock_pitch is True
    assert presets["top"].lock_pitch is True    # 顶视也不该被拖歪
    assert presets["free"].lock_pitch is False  # 自由视角才放开
    qml = QML_FILE.read_text(encoding="utf-8")
    assert "pitchLocked" in qml


def test_帧计数用FrameAnimation():
    """原来连 window.afterRendering，但 Component.onCompleted 时 view.window"""
    qml = QML_FILE.read_text(encoding="utf-8")
    assert "FrameAnimation {" in qml
    # 只看实际用法，注释里提到的名字不算（这个坑第二次踩了）
    code = [l for l in qml.splitlines() if not l.strip().startswith("//")]
    assert not any("afterRendering.connect" in line for line in code)


def test_实例序号能问出物件id(qapp):
    """3D 拾取拿到的是实例序号，得能问出是哪个物件。"""
    from rwrmap.core.scene3d import BoxInstance
    from rwrmap.ui.view3d import BoxInstancing

    boxes = [
        BoxInstance("wall", (0, 0, 0), (1, 1, 1), object_id="wall_a"),
        BoxInstance("wall", (2, 0, 0), (1, 1, 1), object_id="wall_a"),
        BoxInstance("wall", (4, 0, 0), (1, 1, 1), object_id="wall_b"),
    ]
    instancing = BoxInstancing(boxes)
    assert instancing.object_id_at(0) == "wall_a"
    assert instancing.object_id_at(2) == "wall_b"
    assert instancing.object_id_at(99) is None


def test_一个物件可能占多个实例(qapp):
    """墙按折线逐段放盒子——选中高亮要把整条墙都点亮。"""
    from rwrmap.core.scene3d import BoxInstance
    from rwrmap.ui.view3d import BoxInstancing

    instancing = BoxInstancing(
        [
            BoxInstance("wall", (0, 0, 0), (1, 1, 1), object_id="wall_a"),
            BoxInstance("wall", (2, 0, 0), (1, 1, 1), object_id="wall_a"),
            BoxInstance("wall", (4, 0, 0), (1, 1, 1), object_id="wall_b"),
        ]
    )
    assert instancing.indices_of("wall_a") == [0, 1]
    assert instancing.indices_of("wall_b") == [2]
    assert instancing.indices_of("不存在") == []


def test_桥能定位与按类别重建(bridge: Scene3DBridge):
    from rwrmap.core.scene3d import BoxInstance

    category = next(iter(bridge.instance_counts()))
    # 桥上的双向查询都要通
    assert isinstance(bridge.instances_of("随便一个不存在的 id"), dict)

    bridge.rebuild_category(
        category, [BoxInstance(category, (0, 0, 0), (1, 1, 1), object_id="only")]
    )
    assert bridge.instance_counts()[category] == 1
    assert bridge.locate(category, 0) == "only"
    assert bridge.instances_of("only") == {category: [0]}


#
# 我们把相机数学重写了两份（camera3d 的顶视反投影、pick3d 的通用射线），
# 而 Qt 自己就有权威实现 View3D.mapFrom3DScene。offscreen 下**不渲染但仍算投影**，

# 两边一致，一转视角就差出一个 2×yaw 的旋转。


def _shown(bridge: Scene3DBridge, size=(800, 600)):
    """建好并显示 3D 视图，返回 (widget, root, 视口尺寸)。"""
    from PySide6.QtWidgets import QApplication

    widget = Scene3DWidget(bridge)
    widget.resize(*size)
    widget.show()
    QApplication.processEvents()
    root = widget.rootObject()
    if root is None:
        pytest.skip(f"QML 未能加载：{[e.toString() for e in widget.errors()]}")
    return widget, root, size


def _place_camera(root, *, pitch, yaw, distance, span, world):
    from PySide6.QtGui import QVector3D
    from PySide6.QtWidgets import QApplication

    root.setProperty("orbitPitch", pitch)
    root.setProperty("orbitYaw", yaw)
    root.setProperty("orbitDistance", distance)
    root.setProperty("viewSpan", span)
    root.setProperty("pivotCenter", QVector3D(world / 2, 0, world / 2))
    QApplication.processEvents()


@pytest.mark.parametrize("yaw", [0.0, 30.0, -45.0])
def test_顶视正交投影与Qt逐点一致(qapp, bridge: Scene3DBridge, yaw):
    from rwrmap.core.camera3d import TopOrthoProjection

    widget, root, (width, height) = _shown(bridge)
    world = float(root.property("worldSize"))
    span = world * 1.08
    bridge.set_orthographic(True)
    _place_camera(root, pitch=-90.0, yaw=yaw, distance=world * 1.5, span=span, world=world)

    projection = TopOrthoProjection(
        viewport=(width, height), span=span, center=(world / 2, world / 2), yaw_deg=yaw
    )
    for world_x, world_y in [(world / 2, world / 2), (world / 2 + 100, world / 2),
                             (world / 2, world / 2 + 100), (200.0, 700.0)]:
        want = root.projectToViewport(world_x, 0.0, world_y)
        assert projection.to_pixel(world_x, world_y) == pytest.approx(
            (want.x(), want.y()), abs=0.01
        )


@pytest.mark.parametrize("orthographic,pitch,yaw", [
    (True, -90.0, 0.0),
    (True, -90.0, 30.0),
    (True, -55.0, -40.0),
    (False, -35.0, 25.0),
    (False, -70.0, 0.0),
])
def test_射线上的点回投到同一个像素(qapp, bridge: Scene3DBridge, orthographic, pitch, yaw):
    """拾取的正确性判据：光标射线上的任意一点，投回屏幕必须还在光标那儿。"""
    from rwrmap.core.pick3d import CameraRig

    widget, root, (width, height) = _shown(bridge)
    world = float(root.property("worldSize"))
    span, distance = world * 1.08, world * (1.5 if orthographic else 1.0)
    bridge.set_orthographic(orthographic)
    _place_camera(root, pitch=pitch, yaw=yaw, distance=distance, span=span, world=world)

    rig = CameraRig(
        viewport=(width, height),
        pivot=(world / 2, 0.0, world / 2),
        pitch_deg=pitch,
        yaw_deg=yaw,
        distance=distance,
        orthographic=orthographic,
        span=span,
        fov_deg=45.0,
    )
    for pixel in [(width / 2, height / 2), (100, 80), (width - 40, height - 80), (400, 60)]:
        ray = rig.ray(*pixel)
        for t in (distance * 0.5, distance * 0.9, distance * 1.3):
            point = ray.at(t)
            back = root.projectToViewport(*point)
            assert (back.x(), back.y()) == pytest.approx(pixel, abs=0.05)

def test_隐形阻挡体在3D里是半透明盒(qapp):

    from rwrmap.core.scene3d import BOX, Scene3D, Solid
    from rwrmap.core.terrain_mesh import TerrainMesh

    solid = Solid(
        category="invisible_barrier",
        kind=BOX,
        footprint=((10.0, 10.0), (20.0, 10.0), (20.0, 20.0), (10.0, 20.0)),
        height=3.0,
        object_id="bar",
    )
    scene = Scene3D(world_size=(1024.0, 1024.0), solids=[solid])
    bridge = Scene3DBridge(scene, TerrainMesh(resolution=2, world_size=(1024.0, 1024.0), max_height=25.0))
    assert bridge.instance_counts().get("invisible_barrier") == 1
    entry = next(c for c in bridge.categories if c["name"] == "invisible_barrier")
    assert entry["blended"] is True and entry["opacity"] < 1.0

@pytest.mark.parametrize("drag_mode,dragged,expected", [
    (1, False, "end"),        # 拖物件、没动：按下时已经选过，别再判一次
    (1, True, "end"),         # 拖物件、动了：提交移动，不改选择集
    (2, False, "endAndPick"), # 框选、没动 = 点了空白处：按点击语义判一次
    (2, True, "end"),         # 框选、动了：松手时按矩形选
])
def test_松手时的分派(qapp, bridge: Scene3DBridge, drag_mode, dragged, expected):

    widget, root, _ = _shown(bridge)
    assert root.releaseAction(drag_mode, dragged) == expected


@pytest.mark.parametrize("category", ["building", "prop", "tree", "crate", "ladder", "other"])
def test_实体类别在3D里不透明(category):
    """2D 样式里的"略透"（建筑 235、道具 200…）搬进 3D 会关掉深度写入：
    远处的楼透过近处的楼画出来，楼顶小体块被楼顶面盖掉一截。"""
    from rwrmap.ui.view3d import fill_3d

    (_, _, _, alpha), blended = fill_3d(category)
    assert blended is False and alpha == 255


@pytest.mark.parametrize("category", ["base", "safezone", "danger", "invisible_barrier"])
def test_看得穿的类别仍半透明(category):
    from rwrmap.ui.view3d import fill_3d

    (_, _, _, alpha), blended = fill_3d(category)
    assert blended is True and alpha < 255


def test_建筑实例色不带透明度():
    from rwrmap.ui.view3d import INSTANCE_ENTRY, pack_instances

    box = BoxInstance(category="building", center=(0, 0, 0), size=(1, 1, 1))
    fields = INSTANCE_ENTRY.unpack(pack_instances([box]))
    assert fields[15] == pytest.approx(1.0)


def test_只有半透明类别开实例深度排序(bridge: Scene3DBridge):
    entries = {c["name"]: c for c in bridge.categories}
    assert any(c["blended"] for c in entries.values())
    assert any(not c["blended"] for c in entries.values())
    for name, entry in entries.items():
        assert bridge.instancingFor(name).depthSortingEnabled() is entry["blended"], name
    if "building" in entries:
        assert entries["building"]["blended"] is False
        assert entries["building"]["opacity"] == 1.0
