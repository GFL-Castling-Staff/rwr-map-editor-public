import math

import pytest

from rwrmap.core.camera3d import TopOrthoProjection
from rwrmap.core.pick3d import (
    CameraRig,
    Ray,
    ground_point,
    intersect_box,
    intersect_heightfield,
    pick_box,
    pick_object_id,
)
from rwrmap.core.scene3d import BoxInstance

WORLD = (1024.0, 1024.0)
VIEWPORT = (800, 600)
PIVOT = (512.0, 0.0, 512.0)


def _rig(**kwargs) -> CameraRig:
    base = dict(
        viewport=VIEWPORT,
        pivot=PIVOT,
        pitch_deg=-90.0,
        yaw_deg=0.0,
        distance=1536.0,
        orthographic=True,
        span=1024.0 * 1.08,
    )
    base.update(kwargs)
    return CameraRig(**base)


# 射线


@pytest.mark.parametrize("yaw", [0.0, 30.0, -45.0, 137.0])
@pytest.mark.parametrize("pixel", [(400, 300), (100, 80), (760, 520), (400, 60)])
def test_顶视正交的射线落点与camera3d反投影一致(yaw, pixel):
    """同一套相机，两条实现必须给同一个世界点——否则 2D/3D 会选中不同的东西。"""
    rig = _rig(yaw_deg=yaw)
    ray = rig.ray(*pixel)
    projection = TopOrthoProjection(
        viewport=VIEWPORT, span=rig.span, center=(PIVOT[0], PIVOT[2]), yaw_deg=yaw
    )
    assert (ray.origin[0], ray.origin[2]) == pytest.approx(
        projection.to_world(*pixel), abs=1e-6
    )
    # 顶视：射线笔直向下
    assert ray.direction == pytest.approx((0.0, -1.0, 0.0), abs=1e-9)


@pytest.mark.parametrize("pitch", [-90.0, -55.0, -20.0])
@pytest.mark.parametrize("yaw", [0.0, 25.0, -110.0])
def test_透视中心像素的射线穿过轨道中心(pitch, yaw):
    """相机永远看着 pivot，屏幕正中那条射线必然经过它。"""
    rig = _rig(orthographic=False, pitch_deg=pitch, yaw_deg=yaw, distance=600.0)
    ray = rig.ray(VIEWPORT[0] / 2, VIEWPORT[1] / 2)
    hit = ray.at(600.0)
    assert hit == pytest.approx(PIVOT, abs=1e-6)


def test_相机位置在pivot的后上方():
    rig = _rig(orthographic=False, pitch_deg=-45.0, yaw_deg=0.0, distance=400.0)
    x, y, z = rig.position
    half = 400.0 * math.sqrt(0.5)
    assert (x, y, z) == pytest.approx((512.0, half, 512.0 + half), abs=1e-6)


def test_正交射线方向与像素无关():
    """正交相机所有射线平行，只有起点不同（透视才是从一点发散）。"""
    rig = _rig(pitch_deg=-60.0, yaw_deg=15.0)
    a = rig.ray(10, 10)
    b = rig.ray(790, 590)
    assert a.direction == pytest.approx(b.direction, abs=1e-9)
    assert a.origin != pytest.approx(b.origin, abs=1e-6)


# 与地形求交


def _flat(height: float):
    return lambda x, y: height


def test_斜射线打平地的落点可解析验证():
    """俯角 45° 时，落点沿 +y 方向正好推移一个地形高度。"""
    rig = _rig(orthographic=False, pitch_deg=-45.0, yaw_deg=0.0, distance=400.0)
    hit = ground_point(rig, VIEWPORT[0] / 2, VIEWPORT[1] / 2, _flat(10.0), WORLD)
    assert hit is not None
    assert hit == pytest.approx((512.0, 522.0), abs=0.02)


def test_落点确实落在地面上():
    """斜坡上：射线在落点处的高度 = 地形在落点处的高度。"""
    ramp = lambda x, y: y * 0.05  # noqa: E731 —— 测试里的一行地形
    rig = _rig(orthographic=False, pitch_deg=-45.0, yaw_deg=0.0, distance=400.0)
    ray = rig.ray(VIEWPORT[0] / 2, VIEWPORT[1] / 2)
    hit = intersect_heightfield(ray, ramp, WORLD)
    assert hit is not None
    # 反推参数 t：沿 z 走了多远
    t = (ray.origin[2] - hit[1]) / -ray.direction[2]
    assert ray.at(t)[1] == pytest.approx(ramp(*hit), abs=0.02)
    assert hit[1] > 512.0  # 顺坡往下打，落点比正下方更远


def test_朝天的射线打不到地():
    assert intersect_heightfield(Ray((512.0, 50.0, 512.0), (0.0, 1.0, 0.0)), _flat(10.0), WORLD) is None


def test_打在地图外返回none():
    ray = Ray((-200.0, 50.0, -200.0), (-1.0, 0.0, 0.0))
    assert intersect_heightfield(ray, _flat(10.0), WORLD) is None


def test_相机埋进地里也给落点():
    """相机钻到地面以下时不要报"没打中"——就地取点，UI 才不会莫名失灵。"""
    hit = intersect_heightfield(Ray((300.0, 1.0, 400.0), (0.0, -1.0, 0.0)), _flat(10.0), WORLD)
    assert hit == pytest.approx((300.0, 400.0))


def test_点在图外时没有落点():
    """顶视预设留了 8% 边距，角落那几像素本就在地图之外——该报"没落点"。"""
    assert ground_point(_rig(), 0, 0, _flat(5.0), WORLD) is None


def test_落点被夹在地图范围内():
    """贴着边界的那一列像素，落点要夹进 [0, 世界宽]，不能给出 1024.3 这种越界值。"""
    rig = _rig()
    projection = TopOrthoProjection(
        viewport=VIEWPORT, span=rig.span, center=(PIVOT[0], PIVOT[2])
    )
    pixel = projection.to_pixel(WORLD[0], 512.0)
    hit = ground_point(rig, *pixel, _flat(5.0), WORLD)
    assert hit is not None
    assert 0.0 <= hit[0] <= WORLD[0] and 0.0 <= hit[1] <= WORLD[1]
    assert hit == pytest.approx((WORLD[0], 512.0), abs=0.01)


# 与盒子求交


def _box(**kwargs) -> BoxInstance:
    base = dict(
        category="building",
        center=(100.0, 5.0, 200.0),
        size=(10.0, 10.0, 20.0),
        object_id="b1",
    )
    base.update(kwargs)
    return BoxInstance(**base)


def test_竖直射线打中盒子顶面():
    ray = Ray((100.0, 100.0, 200.0), (0.0, -1.0, 0.0))
    assert intersect_box(ray, _box()) == pytest.approx(90.0)


def test_擦过边上就不算中():
    ray = Ray((107.0, 100.0, 200.0), (0.0, -1.0, 0.0))
    assert intersect_box(ray, _box()) is None


def test_容差可以把边上的点算进来():
    ray = Ray((107.0, 100.0, 200.0), (0.0, -1.0, 0.0))
    # 容差各个方向一起撑大，所以顶面也抬高了 3 米（t 从 90 变 87）
    assert intersect_box(ray, _box(), padding=3.0) == pytest.approx(87.0)


def test_偏航把长边转到另一个方向():
    """yaw=90 时，20 米那条边落在世界 x 上、10 米那条落在世界 z 上。

    符号搞反的话这两条断言会正好对调——scene3d 的 ``scene_yaw_for_direction``
    注释里记着同一个坑（铁丝网被"翻开"那次）。
    """
    box = _box(yaw=90.0)
    assert intersect_box(Ray((109.0, 100.0, 200.0), (0.0, -1.0, 0.0)), box) is not None
    assert intersect_box(Ray((100.0, 100.0, 206.0), (0.0, -1.0, 0.0)), box) is None


def test_俯仰盒子占地更短但更高():
    """导线那类带 pitch 的盒子：长轴翘起来，水平投影变短、竖直方向变高。"""
    pitched = _box(size=(40.0, 1.0, 1.0), pitch=45.0)
    flat = _box(size=(40.0, 1.0, 1.0), pitch=0.0)
    # 40 米的长轴翘 45° 后，水平方向只铺开约 14.5 米——17 米外只有平放的那个还在
    beyond = Ray((117.0, 30.0, 200.0), (0.0, -1.0, 0.0))
    assert intersect_box(beyond, pitched) is None
    assert intersect_box(beyond, flat) is not None
    # 翘起的一端更高，所以从高处打下来更早命中
    tip = Ray((112.0, 30.0, 200.0), (0.0, -1.0, 0.0))
    assert intersect_box(tip, pitched) < intersect_box(tip, flat)


def test_取最近的那个盒子():
    near = _box(center=(100.0, 50.0, 200.0), object_id="near")
    far = _box(center=(100.0, 5.0, 200.0), object_id="far")
    ray = Ray((100.0, 300.0, 200.0), (0.0, -1.0, 0.0))
    assert pick_box(ray, [far, near]) == 1


def test_背后的盒子不算中():
    ray = Ray((100.0, 100.0, 200.0), (0.0, 1.0, 0.0))
    assert intersect_box(ray, _box()) is None


def test_按像素拾取物件id():
    rig = _rig()
    boxes = [
        _box(center=(300.0, 5.0, 400.0), object_id="left"),
        _box(center=(700.0, 5.0, 600.0), object_id="right"),
    ]
    projection = TopOrthoProjection(
        viewport=VIEWPORT, span=rig.span, center=(PIVOT[0], PIVOT[2])
    )
    pixel = projection.to_pixel(700.0, 600.0)
    assert pick_object_id(rig, *pixel, boxes) == "right"
    empty = projection.to_pixel(50.0, 50.0)
    assert pick_object_id(rig, *empty, boxes) is None
