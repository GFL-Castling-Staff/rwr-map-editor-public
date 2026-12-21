"""任意视角下的 3D 拾取数学（无头，禁止 import Qt）。"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable, Iterable, Sequence

Vec3 = tuple[float, float, float]

#: 盒子任一边小于这个值（米）时按这个值算，免得贴地薄片永远点不中
MIN_HALF_M = 0.05


def _dot(a: Vec3, b: Vec3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _normalize(v: Vec3) -> Vec3:
    length = math.sqrt(_dot(v, v))
    if length < 1e-12:
        return (0.0, 0.0, -1.0)
    return (v[0] / length, v[1] / length, v[2] / length)


@dataclass(frozen=True)
class Ray:
    """场景坐标下的射线，``direction`` 已归一化。"""

    origin: Vec3
    direction: Vec3

    def at(self, t: float) -> Vec3:
        return (
            self.origin[0] + self.direction[0] * t,
            self.origin[1] + self.direction[1] * t,
            self.origin[2] + self.direction[2] * t,
        )


@dataclass(frozen=True)
class CameraRig:
    """QML 那套「pivot 节点 + 子相机」的无头等价物。

    字段与 QML 属性一一对应：``pivot`` = ``pivotCenter``、``distance`` =
    ``orbitDistance``、``span`` = ``viewSpan``、``orthographic`` = ``bridge.orthographic``。
    """

    viewport: tuple[int, int]
    pivot: Vec3
    pitch_deg: float = -90.0
    yaw_deg: float = 0.0
    distance: float = 1024.0
    orthographic: bool = True
    span: float = 1024.0
    fov_deg: float = 45.0

    @property
    def basis(self) -> tuple[Vec3, Vec3, Vec3]:
        """相机的（右, 上, 后）三轴；后 = 视线的反方向。"""
        yaw = math.radians(self.yaw_deg)
        pitch = math.radians(self.pitch_deg)
        cy, sy = math.cos(yaw), math.sin(yaw)
        cp, sp = math.cos(pitch), math.sin(pitch)
        # R = Ry(yaw)·Rx(pitch) 作用在局部 X / Y / Z 轴上的结果
        right = (cy, 0.0, -sy)
        up = (sy * sp, cp, cy * sp)
        back = (sy * cp, -sp, cy * cp)
        return right, up, back

    @property
    def position(self) -> Vec3:
        """相机在场景里的位置 = pivot + 后方向 × distance。"""
        _, _, back = self.basis
        return (
            self.pivot[0] + back[0] * self.distance,
            self.pivot[1] + back[1] * self.distance,
            self.pivot[2] + back[2] * self.distance,
        )

    def meters_per_pixel(self, depth: float | None = None) -> float:
        """一个屏幕像素在世界里有多少米——拾取容差要按这个换算。

        正交：视野米数 ÷ 视口短边，与深度无关。
        透视：按给定深度处的竖直视野换算，默认取到轨道中心的距离。
        """
        width, height = self.viewport
        if self.orthographic:
            return self.span / max(min(int(width), int(height)), 1)
        distance = self.distance if depth is None else depth
        extent = 2 * math.tan(math.radians(self.fov_deg) / 2) * max(distance, 1e-6)
        return extent / max(int(height), 1)

    def ray(self, pixel_x: float, pixel_y: float) -> Ray:
        """视口像素（左上角为原点）→ 世界射线。"""
        width, height = self.viewport
        width = max(int(width), 1)
        height = max(int(height), 1)
        right, up, back = self.basis
        forward = (-back[0], -back[1], -back[2])
        # 归一化设备坐标：右为 +x、上为 +y
        ndc_x = (pixel_x - width / 2) / (width / 2)
        ndc_y = (height / 2 - pixel_y) / (height / 2)
        origin = self.position
        if self.orthographic:
            # 正交：方向恒定，起点随像素平移
            half = self.span / 2
            origin = (
                origin[0] + right[0] * ndc_x * half + up[0] * ndc_y * half,
                origin[1] + right[1] * ndc_x * half + up[1] * ndc_y * half,
                origin[2] + right[2] * ndc_x * half + up[2] * ndc_y * half,
            )
            return Ray(origin, _normalize(forward))
        tan_half = math.tan(math.radians(self.fov_deg) / 2)
        aspect = width / height
        sx = ndc_x * tan_half * aspect
        sy = ndc_y * tan_half
        direction = (
            forward[0] + right[0] * sx + up[0] * sy,
            forward[1] + right[1] * sx + up[1] * sy,
            forward[2] + right[2] * sx + up[2] * sy,
        )
        return Ray(origin, _normalize(direction))


def _slab(ray: Ray, lo: Vec3, hi: Vec3) -> tuple[float, float] | None:
    """射线与轴对齐包围盒的进出参数区间；不相交或全在身后返回 ``None``。"""
    t_min, t_max = -math.inf, math.inf
    for axis in range(3):
        origin = ray.origin[axis]
        direction = ray.direction[axis]
        if abs(direction) < 1e-12:
            if origin < lo[axis] or origin > hi[axis]:
                return None
            continue
        t1 = (lo[axis] - origin) / direction
        t2 = (hi[axis] - origin) / direction
        if t1 > t2:
            t1, t2 = t2, t1
        t_min = max(t_min, t1)
        t_max = min(t_max, t2)
        if t_min > t_max:
            return None
    if t_max < 0:
        return None
    return (max(t_min, 0.0), t_max)


def intersect_heightfield(
    ray: Ray,
    sample_height: Callable[[float, float], float],
    world_size: tuple[float, float],
    *,
    max_height: float = 64.0,
    step: float = 2.0,
    max_steps: int = 8000,
) -> tuple[float, float] | None:
    """射线 ∩ 地形，返回世界 ``(x, y)``；打不到地面返回 ``None``。

    先用地图包围盒把步进区间夹到图内（斜着看出去的射线大半在图外，不夹一下
    要白跑几千步），再沿射线找第一段「从地面上方跨到地面下方」，最后二分收敛
    到厘米级。地形是高度场不是解析面，只能步进；步长 2 米比最细的地形格
    （官方图 1024/256 = 4 米）还密，不会跨过窄脊。
    """
    width, depth = world_size
    ceiling = abs(max_height) + 50.0
    span = _slab(ray, (0.0, -ceiling, 0.0), (width, ceiling, depth))
    if span is None:
        return None
    t_enter, t_exit = span

    def gap(t: float) -> float:
        x, y, z = ray.at(t)
        return y - sample_height(min(max(x, 0.0), width), min(max(z, 0.0), depth))

    def world_at(t: float) -> tuple[float, float]:
        x, _, z = ray.at(t)
        return (min(max(x, 0.0), width), min(max(z, 0.0), depth))

    if gap(t_enter) <= 0.0:
        # 起点已在地面以下（相机钻进山体）：就地取点，别报「没打中」
        return world_at(t_enter)

    previous_t = t_enter
    steps = min(int((t_exit - t_enter) / step) + 1, max_steps)
    for index in range(1, steps + 1):
        t = min(t_enter + index * step, t_exit)
        if gap(t) <= 0.0:
            low, high = previous_t, t
            for _ in range(40):
                mid = (low + high) / 2
                if gap(mid) > 0.0:
                    low = mid
                else:
                    high = mid
                if high - low < 1e-3:
                    break
            return world_at((low + high) / 2)
        previous_t = t
        if t >= t_exit:
            break
    return None


def _box_axes(box) -> tuple[Vec3, Vec3, Vec3]:
    """盒子实例的三条局部轴（与 ``ui.view3d.pack_instances`` 打的矩阵同源）。"""
    yaw = math.radians(box.yaw)
    pitch = math.radians(getattr(box, "pitch", 0.0))
    cos, sin = math.cos(yaw), math.sin(yaw)
    cp, sp = math.cos(pitch), math.sin(pitch)
    return (
        (cos * cp, sp, -sin * cp),
        (-cos * sp, cp, sin * sp),
        (sin, 0.0, cos),
    )


def intersect_box(ray: Ray, box, *, padding: float = 0.0) -> float | None:
    """射线 ∩ 一个盒子实例，返回入射参数 t（米）；不中返回 ``None``。

    ``padding`` 把盒子各方向撑大若干米，给小物件一点点击容差
    （2D 视图里这件事由 ``EditController`` 的容差半径做）。
    """
    axes = _box_axes(box)
    delta = (
        ray.origin[0] - box.center[0],
        ray.origin[1] - box.center[1],
        ray.origin[2] - box.center[2],
    )
    t_min, t_max = -math.inf, math.inf
    for axis, size in zip(axes, box.size):
        half = max(abs(size) / 2.0, MIN_HALF_M) + padding
        offset = _dot(delta, axis)
        along = _dot(ray.direction, axis)
        if abs(along) < 1e-12:
            if abs(offset) > half:
                return None
            continue
        t1 = (-half - offset) / along
        t2 = (half - offset) / along
        if t1 > t2:
            t1, t2 = t2, t1
        t_min = max(t_min, t1)
        t_max = min(t_max, t2)
        if t_min > t_max:
            return None
    if t_max < 0:
        return None
    return max(t_min, 0.0)


def pick_box(ray: Ray, boxes: Sequence, *, padding: float = 0.0) -> int | None:
    """离相机最近的命中盒子在 ``boxes`` 里的下标。"""
    best_index: int | None = None
    best_t = math.inf
    for index, box in enumerate(boxes):
        t = intersect_box(ray, box, padding=padding)
        if t is not None and t < best_t:
            best_index, best_t = index, t
    return best_index


def pick_object_id(
    rig: CameraRig,
    pixel_x: float,
    pixel_y: float,
    boxes: Iterable,
    *,
    padding: float = 0.0,
) -> str | None:
    """光标下最近那个盒子所属的物件 id；没打中返回 ``None``。"""
    items = list(boxes)
    index = pick_box(rig.ray(pixel_x, pixel_y), items, padding=padding)
    if index is None:
        return None
    return items[index].object_id


def ground_point(
    rig: CameraRig,
    pixel_x: float,
    pixel_y: float,
    sample_height: Callable[[float, float], float],
    world_size: tuple[float, float],
    *,
    max_height: float = 64.0,
) -> tuple[float, float] | None:
    """光标落到地面上的世界坐标（放置、拖动用）。"""
    return intersect_heightfield(
        rig.ray(pixel_x, pixel_y),
        sample_height,
        world_size,
        max_height=max_height,
    )
