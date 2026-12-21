"""3D 场景模型：高度回退链、体块生成、地形网格。"""

import math
import struct
from pathlib import Path

import pytest
from PIL import Image

from rwrmap.core.map_dir import MapDirectory
from rwrmap.core.objects_svg import ObjectsSvg
from rwrmap.core.render_model import build_scene, template_index
from rwrmap.core.scene3d import (
    BOX,
    DEFAULT_HEIGHTS,
    EXTRUSION,
    FLAT_CATEGORIES,
    PLANE,
    build_scene3d,
    height_stats,
    resolve_height,
)
from rwrmap.core.terrain_mesh import build_terrain_mesh, to_scene
from tests.test_render_model import layer, make, path, rect

TERRAIN_CFG = "PageSize=257\nPageWorldX=1024\nPageWorldZ=1024\nMaxHeight=50\n"
MAP_CONFIG = '<?xml version="1.0" encoding="utf-8"?>\n<map_config/>\n'

SVG = """<?xml version="1.0" encoding="UTF-8" standalone="no"?>
<svg xmlns="http://www.w3.org/2000/svg"
     xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"
     width="2048" height="2048" id="svg2">
  <g inkscape:groupmode="layer" inkscape:label="materials" id="lm">
    <rect id="tpl_wall" x="0" y="0" width="4" height="4"><desc
       id="d0">name = SandbagWall1; height = 1.325; side_texture = w.png;</desc></rect>
    <rect id="tpl_bush" x="0" y="0" width="4" height="4"><desc
       id="d1">name = bush0; mesh_name = bush0.mesh; collision_model_size = 1.2 2.4 1.2;</desc></rect>
    <rect id="tpl_tree" x="0" y="0" width="4" height="4"><desc
       id="d2">name = TreeBirch; type = tree; detail_texture = t.png;</desc></rect>
  </g>
  <g inkscape:groupmode="layer" inkscape:label="layer1" id="l1">
    <rect id="bld" x="200" y="200" width="40" height="20"><desc
       id="d3">height = 12; material = BuildingDefault;</desc></rect>
    <path id="wall" d="M 400,400 L 500,400 L 500,500"><desc
       id="d4">template = SandbagWall1;</desc></path>
    <rect id="bush" x="600" y="600" width="8" height="8"><desc
       id="d5">template = bush0;</desc></rect>
    <rect id="tree" x="700" y="700" width="8" height="8"><desc
       id="d6">material = TreeBirch;</desc></rect>
    <rect id="car" x="800" y="800" width="7" height="7"><desc
       id="d7">type = vehicle; tag = tank;</desc></rect>
    <rect id="hq" x="900" y="900" width="200" height="200"><desc
       id="d8">name = 东城;</desc></rect>
  </g>
</svg>
"""


@pytest.fixture
def objects() -> ObjectsSvg:
    return ObjectsSvg.from_bytes(SVG.encode())


@pytest.fixture
def pieces(objects: ObjectsSvg):
    scene = build_scene(objects)
    templates = template_index(objects)
    descs = {o.id: o.desc.to_dict() for o in objects.objects if o.id}
    return scene, descs, templates


@pytest.fixture
def map_dir(tmp_path: Path) -> MapDirectory:
    d = tmp_path / "pkg" / "maps" / "m"
    d.mkdir(parents=True)
    (d / "objects.svg").write_text(SVG, encoding="utf-8")
    (d / "terrain.cfg").write_text(TERRAIN_CFG, encoding="utf-8")
    (d / "map_config.xml").write_text(MAP_CONFIG, encoding="utf-8")
    # 南低北高的斜坡
    Image.linear_gradient("L").resize((257, 257)).save(d / "terrain5_heightmap.png")
    return MapDirectory.load(d)


# 高度回退链


def test_高度优先取desc(pieces):
    scene, descs, templates = pieces
    scene3d = build_scene3d(scene, descs=descs, templates=templates)
    bld = next(s for s in scene3d.solids if s.object_id == "bld")
    assert bld.height == 12.0 and bld.height_source == "desc"


def test_高度退到模板的height(pieces):

    scene, descs, templates = pieces
    scene3d = build_scene3d(scene, descs=descs, templates=templates)
    wall = next(s for s in scene3d.solids if s.object_id == "wall")
    assert wall.height == pytest.approx(1.325) and wall.height_source == "template"


def test_高度退到collision的y分量(pieces):
    """collision_model_size 是 "x y z"，取中间那个才是高。"""
    scene, descs, templates = pieces
    scene3d = build_scene3d(scene, descs=descs, templates=templates)
    bush = next(s for s in scene3d.solids if s.object_id == "bush")
    assert bush.height == pytest.approx(2.4) and bush.height_source == "collision"


def test_高度退到类别默认值(pieces):
    scene, descs, templates = pieces
    scene3d = build_scene3d(scene, descs=descs, templates=templates)
    car = next(s for s in scene3d.solids if s.object_id == "car")
    assert car.height == DEFAULT_HEIGHTS["vehicle"] and car.height_source == "default"


def test_默认高度是数据表可覆盖():

    assert set(DEFAULT_HEIGHTS) >= {"tree", "vehicle", "crate", "prop", "building"}
    from rwrmap.core.render_model import Shape

    shape = Shape(category="tree", kind="point", points=((0, 0),))
    assert resolve_height(shape, {}, {}) == (DEFAULT_HEIGHTS["tree"], "default")


def test_真实模型高度排在碰撞尺寸之后_默认值之前():

    from rwrmap.core.render_model import Shape

    heights = {"bush5.mesh": 2.8, "bush5": 2.8, "car2.mesh": 1.6}.get
    shape = Shape(category="prop", kind="point", points=((0, 0),))
    # 模板有定义：看它的 mesh_name
    templates = {"car2": {"mesh_name": "car2.mesh"}}
    assert resolve_height(shape, {"template": "car2"}, templates, heights) == (1.6, "mesh")

    assert resolve_height(shape, {"template": "bush5"}, {}, heights) == (2.8, "mesh")
    # 碰撞尺寸优先
    templates = {"car2": {"mesh_name": "car2.mesh", "collision_model_size": "2 1.45 4"}}
    assert resolve_height(shape, {"template": "car2"}, templates, heights) == (1.45, "collision")
    # 查不到模型、或没给查找器：仍是默认值
    assert resolve_height(shape, {"template": "nope"}, {}, heights)[1] == "default"
    assert resolve_height(shape, {"template": "bush5"}, {})[1] == "default"


def test_零高度也给最小厚度():
    from rwrmap.core.render_model import Shape

    shape = Shape(category="wall", kind="polyline", points=((0, 0), (1, 1)))
    height, source = resolve_height(shape, {"height": "0"}, {})
    assert height > 0 and source == "desc"


# 体块


def test_墙做成沿折线的挤出体(pieces):
    scene, descs, templates = pieces
    scene3d = build_scene3d(scene, descs=descs, templates=templates)
    wall = next(s for s in scene3d.solids if s.object_id == "wall")
    assert wall.kind == EXTRUSION
    assert len(wall.footprint) == 3  # 折线三个顶点


def test_建筑做成盒体(pieces):
    scene, descs, templates = pieces
    scene3d = build_scene3d(scene, descs=descs, templates=templates)
    bld = next(s for s in scene3d.solids if s.object_id == "bld")
    assert bld.kind == BOX and len(bld.footprint) == 4


def test_点状物件给等比小方块(pieces):
    scene, descs, templates = pieces
    scene3d = build_scene3d(scene, descs=descs, templates=templates)
    car = next(s for s in scene3d.solids if s.object_id == "car")
    assert car.kind == BOX and len(car.footprint) == 4
    width = car.footprint[1][0] - car.footprint[0][0]
    assert width > 0


def test_基地与安全区贴地不给体积(pieces):

    scene, descs, templates = pieces
    scene3d = build_scene3d(scene, descs=descs, templates=templates)
    hq = next(s for s in scene3d.solids if s.object_id == "hq")
    assert hq.kind == PLANE and hq.height == 0.0
    assert "base" in FLAT_CATEGORIES


def test_底面海拔来自地形采样(pieces):
    scene, descs, templates = pieces
    flat = build_scene3d(scene, descs=descs, templates=templates)
    sloped = build_scene3d(
        scene, descs=descs, templates=templates, sample_height=lambda x, y: y / 100
    )
    assert all(s.base_z == 0 for s in flat.solids)
    car = next(s for s in sloped.solids if s.object_id == "car")
    # 采样函数是 y/100，锚点在世界 y≈400 处 ⇒ base_z≈4
    assert car.base_z == pytest.approx(car.footprint[0][1] / 100, abs=0.5)
    assert car.base_z > 0
    assert car.top_z == pytest.approx(car.base_z + car.height)


def test_按模式过滤(objects: ObjectsSvg):
    scene = build_scene(objects)
    assert build_scene3d(scene, mode="不存在的模式").solids
    # 本图没有模式后缀图层，任何模式都应看到全部


def test_统计(pieces):
    scene, descs, templates = pieces
    scene3d = build_scene3d(scene, descs=descs, templates=templates)
    assert scene3d.counts()["building"] == 1
    assert sum(scene3d.counts().values()) == len(scene3d.solids)
    assert set(height_stats(scene3d)) <= {"desc", "template", "collision", "mesh", "default", "flat"}
    assert scene3d.max_top >= 12.0


# 地形网格


def test_坐标转换是Y向上():
    """RWR 的 +y 是南；QtQuick3D 的 Y 是高度轴，所以世界 y 要搬到场景 z。"""
    assert to_scene(10, 20, 3) == (10, 3, 20)


def test_网格按间距采样(map_dir: MapDirectory):
    mesh = build_terrain_mesh(map_dir, spacing_m=4.0)
    assert mesh.resolution == 257  # 1024m / 4m + 1
    assert mesh.vertex_count == 257 * 257
    assert mesh.triangle_count == 256 * 256 * 2
    assert len(mesh.normals) == mesh.vertex_count
    assert len(mesh.uvs) == mesh.vertex_count


def test_网格覆盖整个世界(map_dir: MapDirectory):
    mesh = build_terrain_mesh(map_dir, spacing_m=8.0)
    xs = [p[0] for p in mesh.positions]
    zs = [p[2] for p in mesh.positions]
    assert min(xs) == 0 and max(xs) == pytest.approx(1024)
    assert min(zs) == 0 and max(zs) == pytest.approx(1024)


def test_高度换算走MaxHeight(map_dir: MapDirectory):

    mesh = build_terrain_mesh(map_dir, spacing_m=16.0)
    low, high = mesh.height_range
    assert low == pytest.approx(0, abs=1)
    assert high == pytest.approx(50, abs=1)  # terrain.cfg 的 MaxHeight=50


def test_不同MaxHeight给不同高度(map_dir: MapDirectory):
    (map_dir.path / "terrain.cfg").write_text(
        TERRAIN_CFG.replace("MaxHeight=50", "MaxHeight=100"), encoding="utf-8"
    )
    mesh = build_terrain_mesh(MapDirectory.load(map_dir.path), spacing_m=16.0)
    assert mesh.height_range[1] == pytest.approx(100, abs=2)


def test_法线在平地朝上():
    from rwrmap.core.terrain_mesh import _normal_at

    flat = [10.0] * 9
    assert _normal_at(flat, 3, 1, 1, 4.0, 4.0) == pytest.approx((0.0, 1.0, 0.0))


def test_法线在斜坡上倾斜(map_dir: MapDirectory):
    mesh = build_terrain_mesh(map_dir, spacing_m=8.0)
    # 斜坡上至少有一部分法线明显偏离竖直
    tilted = [n for n in mesh.normals if abs(n[1]) < 0.999]
    assert tilted
    for normal in mesh.normals:
        assert math.isclose(math.sqrt(sum(c * c for c in normal)), 1.0, abs_tol=1e-6)


def test_缓冲区可打包(map_dir: MapDirectory):
    mesh = build_terrain_mesh(map_dir, spacing_m=64.0)
    vertices = mesh.vertex_bytes()
    indices = mesh.index_bytes()
    assert len(vertices) == mesh.vertex_count * 32  # pos3+normal3+uv2 各 4 字节
    assert len(indices) == len(mesh.indices) * 4
    first = struct.unpack_from("<8f", vertices, 0)
    assert first[:3] == pytest.approx(mesh.positions[0])


def test_包围盒(map_dir: MapDirectory):
    mesh = build_terrain_mesh(map_dir, spacing_m=32.0)
    low, high = mesh.bounds()
    assert low[0] == 0 and high[0] == pytest.approx(1024)
    assert high[1] >= low[1]


def test_没有高度图时退化成平板(map_dir: MapDirectory):
    (map_dir.path / "terrain5_heightmap.png").unlink()
    mesh = build_terrain_mesh(MapDirectory.load(map_dir.path))
    assert mesh.vertex_count == 4 and mesh.triangle_count == 2
    assert all(p[1] == 0 for p in mesh.positions)


def test_顶点数有上限(map_dir: MapDirectory):
    mesh = build_terrain_mesh(map_dir, spacing_m=0.01)
    assert mesh.resolution <= 1025


def _box_axis(yaw_deg: float) -> tuple[float, float]:
    """按实例矩阵的约定，把偏航角还原成盒子 +X 轴在场景 xz 平面的方向。

    与 view3d.pack_instances 里的矩阵保持一致：矩阵作用在 (1,0,0) 得到
    ``(cos, 0, -sin)``。
    """
    radians = math.radians(yaw_deg)
    return (math.cos(radians), -math.sin(radians))


def test_偏航角让盒子对准线段方向():

    from rwrmap.core.scene3d import scene_yaw_for_direction

    for dx, dy in ((1, 0), (0, 1), (-1, 0), (0, -1), (1, 1), (-2, 3), (5, -1)):
        yaw = scene_yaw_for_direction(dx, dy)
        axis = _box_axis(yaw)
        length = math.hypot(dx, dy)
        # 世界 y 映射到场景 z
        assert axis[0] == pytest.approx(dx / length, abs=1e-6)
        assert axis[1] == pytest.approx(dy / length, abs=1e-6)


def test_墙盒子的两端落在折线段上(pieces):
    """端到端验证：由 (中心, 尺寸, 偏航) 还原出的盒子两端，
    必须落在原始折线的对应线段上。"""
    from rwrmap.core.scene3d import iter_boxes

    scene, descs, templates = pieces
    scene3d = build_scene3d(scene, descs=descs, templates=templates)
    wall = next(s for s in scene3d.solids if s.object_id == "wall")
    segments = list(zip(wall.footprint, wall.footprint[1:]))
    boxes = [b for b in iter_boxes(scene3d) if b.object_id == "wall"]

    assert len(boxes) >= len(segments)

    ends = []
    for box in boxes:
        axis = _box_axis(box.yaw)
        half = box.size[0] / 2 / 1.05  # iter_boxes 给了 5% 重叠
        cx, _, cz = box.center
        got_a = (cx - axis[0] * half, cz - axis[1] * half)
        got_b = (cx + axis[0] * half, cz + axis[1] * half)
        assert any(_on_segment(got_a, s, e) and _on_segment(got_b, s, e) for s, e in segments)
        ends.append((got_a, got_b))
    assert ends[0][0] == pytest.approx(wall.footprint[0], abs=1e-4)
    assert ends[-1][1] == pytest.approx(wall.footprint[-1], abs=1e-4)
    for (_, b), (a, _) in zip(ends, ends[1:]):
        assert a == pytest.approx(b, abs=1e-4)


def _on_segment(point, start, end, tol=1e-4) -> bool:
    (px, py), (ax, ay), (bx, by) = point, start, end
    cross = (bx - ax) * (py - ay) - (by - ay) * (px - ax)
    length = math.hypot(bx - ax, by - ay)
    if abs(cross) > tol * max(length, 1.0):
        return False
    dot = (px - ax) * (bx - ax) + (py - ay) * (by - ay)
    return -tol <= dot <= length * length + tol


def test_朝向换算符合预期():

    from rwrmap.core.scene3d import scene_yaw_for_heading

    for heading, want in ((0, (0, 1)), (90, (-1, 0)), (180, (0, -1)), (270, (1, 0))):
        axis = _box_axis(scene_yaw_for_heading(heading))
        assert axis[0] == pytest.approx(want[0], abs=1e-6)
        assert axis[1] == pytest.approx(want[1], abs=1e-6)


# 墙的厚度与隐形墙


def test_片状围栏用模板的负depth():
    """FarmFence1 / SecurityFence1 的模板写 depth = -1.0，意思是"没有厚度"——"""
    from rwrmap.core.scene3d import THIN_FENCE_DEPTH_M, iter_boxes

    objects = make(
        layer("materials", rect("t", "name = SecurityFence1; height = 2.5; depth = -1.0;")),
        layer("layer1", path("f", "M 0,0 L 100,0", "template = SecurityFence1;")),
    )
    scene = build_scene(objects)
    scene3d = build_scene3d(scene, descs={"f": {"template": "SecurityFence1"}},
                            templates=template_index(objects))
    assert scene3d.solids[0].depth == -1.0
    box = iter_boxes(scene3d)[0]
    assert box.size[2] == pytest.approx(THIN_FENCE_DEPTH_M)


def test_实体墙用模板的正depth():
    from rwrmap.core.scene3d import iter_boxes

    objects = make(
        layer("materials", rect("t", "name = SandbagWall1; height = 1.325; depth = 0.6;")),
        layer("layer1", path("w", "M 0,0 L 100,0", "template = SandbagWall1;")),
    )
    scene = build_scene(objects)
    scene3d = build_scene3d(scene, descs={"w": {"template": "SandbagWall1"}},
                            templates=template_index(objects))
    assert iter_boxes(scene3d)[0].size[2] == pytest.approx(0.6)


def test_隐形墙单独成类别():

    from rwrmap.core.render_model import STYLES, is_invisible_wall

    objects = make(
        layer("materials",
              rect("t1", "name = HangarWall; height = 7; side_texture = none;"),
              rect("t2", "name = SandbagWall1; height = 1.325; side_texture = wall.png;")),
        layer("layer1",
              path("inv", "M 0,0 L 100,0", "template = HangarWall;"),
              path("vis", "M 0,50 L 100,50", "template = SandbagWall1;")),
    )
    templates = template_index(objects)
    assert is_invisible_wall({"template": "HangarWall"}, templates)
    assert not is_invisible_wall({"template": "SandbagWall1"}, templates)

    scene3d = build_scene3d(
        build_scene(objects),
        descs={"inv": {"template": "HangarWall"}, "vis": {"template": "SandbagWall1"}},
        templates=templates,
    )
    by_id = {s.object_id: s for s in scene3d.solids}
    assert by_id["inv"].category == "wall_invisible"
    assert by_id["vis"].category == "wall"
    # 半透明才能和实体墙区分
    assert STYLES["wall_invisible"].fill[3] < 255


# 电线杆 + 导线（3D）


_POST_TPL = (
    '<g inkscape:groupmode="layer" inkscape:label="templates" id="tpl">'
    '<path id="post1_4" d="M 0,0 L 1,0"><desc>name = post1_4;\n'
    'collision_model_size = 0.4 10.0 0.4;</desc></path></g>'
)


def _powerline_scene(sample=None):
    objects = make(
        _POST_TPL,
        layer("layer1", path("pl", "M 0,0 L 40,0 L 80,0", "post_template = post1_4;")),
    )
    model = build_scene(objects, world_size=(1024, 1024))
    templates = template_index(objects)
    descs = {o.id: o.desc.to_dict() for o in objects.objects if o.id}
    return build_scene3d(model, descs=descs, templates=templates, sample_height=sample)


def test_电线杆高度取自post_template的collision():
    from rwrmap.core.scene3d import WIRE

    scene = _powerline_scene()
    poles = [s for s in scene.solids if s.kind == BOX and s.category == "powerline"]
    assert len(poles) == 3                       # 3 个顶点 3 根杆
    assert poles[0].height == pytest.approx(10.0)  # collision y
    assert poles[0].height_source == "collision"
    # 杆细：~0.4m 见方
    w = abs(poles[0].footprint[1][0] - poles[0].footprint[0][0])
    assert w == pytest.approx(0.4)


def test_电线杆立在各自地形上():
    scene = _powerline_scene(sample=lambda x, y: 3.0 + 0.1 * x)
    poles = sorted(
        (s for s in scene.solids if s.kind == BOX and s.category == "powerline"),
        key=lambda s: s.footprint[0][0],
    )
    # base_z 逐杆跟着地形走（x 越大越高），且盒底贴地
    assert poles[0].base_z == pytest.approx(3.0 - 0.02, abs=0.1) or poles[0].base_z < poles[-1].base_z
    assert poles[0].base_z < poles[-1].base_z


def test_导线挂杆顶且中间下垂():
    from rwrmap.core.scene3d import WIRE

    scene = _powerline_scene(sample=lambda x, y: 0.0)
    wire = next(s for s in scene.solids if s.kind == WIRE)
    zs = [z for _, _, z in wire.wire3d]
    attach = 10.0 * 0.92
    assert max(zs) == pytest.approx(attach, abs=0.01)   # 杆顶挂点
    assert min(zs) < attach                              # 跨中下垂
    assert (attach - min(zs)) < 2.0                      # 只垂一点


def test_导线段有俯仰角而杆没有():
    from rwrmap.core.scene3d import iter_boxes

    scene = _powerline_scene(sample=lambda x, y: 0.0)
    boxes = [b for b in iter_boxes(scene) if b.category == "powerline"]
    wire_boxes = [b for b in boxes if b.size[1] < 0.2]  # 细导线段
    assert any(abs(b.pitch) > 1e-6 for b in wire_boxes)  # 下垂 → 有俯仰


def test_pitch矩阵在0时退化回纯yaw():
    """pitch=0 的盒子（除导线外全都是）矩阵值必须和纯 yaw 老路径一致，
    保证这次改动不动其它任何物件的 3D 摆放。"""
    import math

    from rwrmap.core.render_model import STYLES
    from rwrmap.core.scene3d import BoxInstance
    from rwrmap.ui.view3d import CUBE_UNIT, INSTANCE_ENTRY, pack_instances

    got = INSTANCE_ENTRY.unpack(
        pack_instances([BoxInstance("wall", (1, 2, 3), (4, 5, 6), yaw=30.0, pitch=0.0)])
    )
    sx, sy, sz = (c / CUBE_UNIT for c in (4, 5, 6))
    r = math.radians(30.0)
    cos, sin = math.cos(r), math.sin(r)
    red, green, blue, alpha = STYLES["wall"].fill or (150, 150, 150, 255)
    expect = (
        cos * sx, 0.0, sin * sz, 1, 0.0, sy, 0.0, 2, -sin * sx, 0.0, cos * sz, 3,
        red / 255, green / 255, blue / 255, alpha / 255, 0.0, 0.0, 0.0, 0.0,
    )
    assert got == pytest.approx(expect)


STACK_SVG = """<?xml version="1.0" encoding="UTF-8" standalone="no"?>
<svg xmlns="http://www.w3.org/2000/svg"
     xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"
     width="2048" height="2048" id="svg2">
  <g inkscape:groupmode="layer" inkscape:label="layer1" id="l1">
    <rect id="hull" x="200" y="200" width="200" height="200"><desc
       id="s1">height = 6; material = BuildingDefault;</desc></rect>
    <rect id="hut" x="300" y="300" width="100" height="100"><desc
       id="s2">height = 3; material = BuildingDefault;</desc></rect>
    <rect id="crate_in_hull" x="250" y="250" width="8" height="8"><title>rock</title></rect>
    <rect id="crate_outside" x="900" y="900" width="8" height="8"><title>rock</title></rect>
    <rect id="ladder_near_hull" inkscape:label="#ladder" x="399" y="300" width="6" height="2.25"/>
    <rect id="ladder_far" inkscape:label="#ladder" x="1800" y="1800" width="6" height="2.25"/>
  </g>
  <g inkscape:groupmode="layer" inkscape:label="layer2" id="l2">
    <rect id="tower" x="240" y="240" width="80" height="80"><desc
       id="s3">height = 3; material = BuildingDefault;</desc></rect>
    <rect id="crate_on_tower" x="260" y="260" width="8" height="8"><title>rock</title></rect>
  </g>
</svg>
"""

GROUND = 10.0


def _stacked(**kwargs):
    from rwrmap.core.objects_svg import ObjectsSvg

    objects = ObjectsSvg.from_bytes(STACK_SVG.encode())
    scene = build_scene(objects)
    scene3d = build_scene3d(
        scene,
        descs={o.id: o.desc.to_dict() for o in objects.objects if o.id},
        templates=template_index(objects),
        sample_height=lambda x, y: GROUND,
        **kwargs,
    )
    return {s.object_id: s for s in scene3d.solids}


@pytest.mark.parametrize("path,expected", [
    (("layer1",), 1),
    (("layer2.tdm1", "objects"), 2),
    (("Layer10",), 10),
    (("materials",), 0),
    (("library",), 0),
    ((), 0),
])
def test_图层序号解析(path, expected):
    from rwrmap.core.scene3d import layer_index

    assert layer_index(path) == expected


def test_上层建筑坐在下层建筑顶上():

    solids = _stacked()
    assert solids["hull"].base_z == pytest.approx(GROUND)
    assert solids["tower"].base_z == pytest.approx(solids["hull"].top_z)


def test_轮廓内的物件被抬到楼顶():

    solids = _stacked()
    assert solids["crate_in_hull"].base_z == pytest.approx(solids["hull"].top_z)


def test_楼顶上还能再摞一层():
    """道具站在 layer2 的塔顶上：高度是一层层加起来的，不是只抬一次。"""
    solids = _stacked()
    assert solids["crate_on_tower"].base_z == pytest.approx(solids["tower"].top_z)
    assert solids["crate_on_tower"].base_z > solids["hull"].top_z


def test_同层建筑重叠不互相摞():

    solids = _stacked()
    assert solids["hut"].base_z == pytest.approx(GROUND)


def test_楼外的物件还在地面上():
    solids = _stacked()
    assert solids["crate_outside"].base_z == pytest.approx(GROUND)


def test_可以关掉堆叠():
    solids = _stacked(stacking=False)
    assert solids["tower"].base_z == pytest.approx(GROUND)
    assert solids["crate_in_hull"].base_z == pytest.approx(GROUND)


def test_只建一类时楼板照样参与堆叠():

    from rwrmap.core.render_model import STYLES  # noqa: F401 —— 仅确认类别名有效

    solids = _stacked()
    category = solids["crate_in_hull"].category
    partial = _stacked(categories={category})
    assert set(partial) == {"crate_in_hull", "crate_outside", "crate_on_tower"}
    assert partial["crate_in_hull"].base_z == pytest.approx(solids["crate_in_hull"].base_z)
    assert partial["crate_on_tower"].base_z == pytest.approx(solids["crate_on_tower"].base_z)

def test_梯子的盒高拉到它靠着的楼顶():

    solids = _stacked()
    ladder = solids["ladder_near_hull"]
    assert ladder.base_z == pytest.approx(GROUND)
    assert ladder.top_z == pytest.approx(solids["hull"].top_z)
    assert ladder.height_source == "attached"


def test_够不着结构的梯子保持默认高度():
    solids = _stacked()
    far = solids["ladder_far"]
    assert far.height_source != "attached"
    assert far.top_z < solids["hull"].top_z


def _wall_box_spans(scene3d, object_id):
    """该墙每个盒子的 (起点, 终点, 盒底, 盒顶)，世界米。"""
    from rwrmap.core.scene3d import iter_boxes

    result = []
    for box in iter_boxes(scene3d):
        if box.object_id != object_id:
            continue
        axis = _box_axis(box.yaw)
        half = box.size[0] / 2 / 1.05
        cx, cy, cz = box.center
        a = (cx - axis[0] * half, cz - axis[1] * half)
        b = (cx + axis[0] * half, cz + axis[1] * half)
        result.append((a, b, cy - box.size[1] / 2, cy + box.size[1] / 2))
    return result


def test_墙在斜坡上逐段贴地不悬空():

    from rwrmap.core.objects_svg import ObjectsSvg

    objects = ObjectsSvg.from_bytes(SVG.encode())
    # 向东每米降 0.1m：墙首点在高处，旧实现整面墙取首点高度 → 东段悬空
    slope = lambda x, y: 50.0 - 0.1 * x  # noqa: E731
    scene3d = build_scene3d(
        build_scene(objects),
        descs={o.id: o.desc.to_dict() for o in objects.objects if o.id},
        templates=template_index(objects),
        sample_height=slope,
    )
    wall = next(s for s in scene3d.solids if s.object_id == "wall")
    spans = _wall_box_spans(scene3d, "wall")
    assert spans
    for a, b, bottom, top in spans:
        ground_low = min(slope(*a), slope(*b))
        ground_high = max(slope(*a), slope(*b))
        assert bottom <= ground_low + 1e-6, "盒底高于脚下地面 = 悬空"
        assert top == pytest.approx(ground_high + wall.height, abs=1e-6)


WALL_STACK_SVG = """<?xml version="1.0" encoding="UTF-8" standalone="no"?>
<svg xmlns="http://www.w3.org/2000/svg"
     xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"
     width="2048" height="2048" id="svg2">
  <g inkscape:groupmode="layer" inkscape:label="materials" id="lm">
    <rect id="tpl_wall" x="0" y="0" width="4" height="4"><desc
       id="d0">name = SandbagWall1; height = 1.325; side_texture = w.png;</desc></rect>
  </g>
  <g inkscape:groupmode="layer" inkscape:label="layer1" id="l1">
    <rect id="house" x="300" y="300" width="100" height="100"><desc
       id="s1">height = 6; material = BuildingDefault;</desc></rect>
    <path id="yard" d="M 280,280 L 420,280 L 420,420 L 280,420 L 280,280"><desc
       id="s2">template = SandbagWall1;</desc></path>
    <path id="across" d="M 200,350 L 500,350"><desc
       id="s3">template = SandbagWall1;</desc></path>
  </g>
</svg>
"""


def _wall_stack():
    from rwrmap.core.objects_svg import ObjectsSvg

    objects = ObjectsSvg.from_bytes(WALL_STACK_SVG.encode())
    scene3d = build_scene3d(
        build_scene(objects),
        descs={o.id: o.desc.to_dict() for o in objects.objects if o.id},
        templates=template_index(objects),
        sample_height=lambda x, y: GROUND,
    )
    return scene3d, {s.object_id: s for s in scene3d.solids}


def test_围着楼的院墙不被整面抬上楼顶():

    scene3d, solids = _wall_stack()
    assert solids["yard"].base_z == pytest.approx(GROUND)
    spans = _wall_box_spans(scene3d, "yard")
    assert spans
    for _, _, bottom, _ in spans:
        assert bottom == pytest.approx(GROUND)


def test_穿过楼的墙只有楼内那几段上楼顶():

    scene3d, solids = _wall_stack()
    roof = solids["house"].top_z
    inside = (300 * 0.5, 400 * 0.5)  # world = M×(x,y)×0.5
    on_roof = off_roof = 0
    for a, b, bottom, _ in _wall_box_spans(scene3d, "across"):
        mid = (a[0] + b[0]) / 2
        if inside[0] < mid < inside[1]:
            assert bottom == pytest.approx(roof)
            on_roof += 1
        elif mid < inside[0] - 1 or mid > inside[1] + 1:
            assert bottom == pytest.approx(GROUND)
            off_roof += 1
    assert on_roof and off_roof
