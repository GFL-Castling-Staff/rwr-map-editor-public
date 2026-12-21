"""顶视正交相机的投影数学（无头，禁止 import Qt）。"""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class TopOrthoProjection:
    """顶视正交相机的世界 →像素映射。

    QML 侧 ``horizontalMagnification = 视口宽 / viewSpan``，正交相机把场景坐标
    乘上倍率后以视口中心为原点摆放；场景坐标是 ``(world_x, height, world_y)``，
    俯视时屏幕横轴取场景 x、纵轴取场景 z（即世界 y）。
    """

    viewport: tuple[int, int]
    span: float
    center: tuple[float, float]
    yaw_deg: float = 0.0

    @property
    def magnification(self) -> tuple[float, float]:
        """QML 里那两行 magnification 的等价物。"""
        width, height = self.viewport
        return (width / self.span, height / self.span)

    def to_pixel(self, world_x: float, world_y: float) -> tuple[float, float]:
        """世界坐标 → 视口像素（左上角为原点，向右向下为正）。"""
        width, height = self.viewport
        mag_x, mag_y = self.magnification
        dx = world_x - self.center[0]
        dy = world_y - self.center[1]
        if self.yaw_deg:
            # 屏幕右 = 相机的局部 +X 轴，屏幕上 = 局部 +Y 轴；相机节点的旋转是
            # R = Ry(yaw)·Rx(pitch)，俯视（pitch=-90）时 +X=(cos,0,-sin)、
            # +Y=(-sin,0,-cos)，代进去就是下面这组系数。
            # **符号别再反**：原来这里按 -yaw 转，yaw≠0 时拾取会落到绕视图中心
            # 转了 2×yaw 的位置（默认顶视 yaw=0 正好看不出来）。已用 Qt 自己的
            # View3D.mapFrom3DScene 对过账，见 tests/test_view3d.py 的对账用例。
            radians = math.radians(self.yaw_deg)
            cos, sin = math.cos(radians), math.sin(radians)
            dx, dy = dx * cos - dy * sin, dx * sin + dy * cos
        # 俯视时相机头朝 +z（世界 +y / 南），所以屏幕下方就是世界 y 增大的方向
        return (width / 2 + dx * mag_x, height / 2 + dy * mag_y)

    def to_world(self, pixel_x: float, pixel_y: float) -> tuple[float, float]:

        width, height = self.viewport
        mag_x, mag_y = self.magnification
        dx = (pixel_x - width / 2) / mag_x
        dy = (pixel_y - height / 2) / mag_y
        if self.yaw_deg:
            # to_pixel 里按 +yaw 旋转，逆变换按 -yaw 旋回
            radians = math.radians(-self.yaw_deg)
            cos, sin = math.cos(radians), math.sin(radians)
            dx, dy = dx * cos - dy * sin, dx * sin + dy * cos
        return (dx + self.center[0], dy + self.center[1])


def top_ortho_projection(
    world_size: tuple[float, float],
    viewport: tuple[int, int],
    *,
    span_factor: float = 1.08,
    yaw_deg: float = 0.0,
) -> TopOrthoProjection:
    """按顶视预设造投影。``span_factor`` 与 :data:`CAMERA_PRESETS` 里的一致。"""
    return TopOrthoProjection(
        viewport=viewport,
        span=world_size[0] * span_factor,
        center=(world_size[0] / 2, world_size[1] / 2),
        yaw_deg=yaw_deg,
    )


def preview_projection(
    world_size: tuple[float, float], size: int
) -> "TopOrthoProjection":
    """2D 预览图（:func:`rwrmap.core.preview_render.render_preview`）的等价映射。

    2D 是"整张世界铺满画布"，写成同一个数据结构好和 3D 直接比。
    """
    return TopOrthoProjection(
        viewport=(size, size),
        span=world_size[0],
        center=(world_size[0] / 2, world_size[1] / 2),
    )


def alignment_error(
    a: TopOrthoProjection,
    b: TopOrthoProjection,
    world_size: tuple[float, float],
    samples: int = 5,
) -> float:
    """两套投影在归一化画布上的最大偏差（0~1，0 表示完全重合）。

    比的是**去掉各自缩放之后**的相对位置，所以 3D 留了 8% 边距不算误差，
    而镜像、旋转 90°、错位都会立刻放大。
    """
    worst = 0.0
    for row in range(samples):
        for col in range(samples):
            world_x = world_size[0] * col / (samples - 1)
            world_y = world_size[1] * row / (samples - 1)
            ax, ay = _normalized(a, world_x, world_y)
            bx, by = _normalized(b, world_x, world_y)
            worst = max(worst, math.hypot(ax - bx, ay - by))
    return worst


def _normalized(p: TopOrthoProjection, world_x: float, world_y: float) -> tuple[float, float]:
    """投到"以画布中心为原点、以视野为单位"的坐标，消掉缩放差异。"""
    px, py = p.to_pixel(world_x, world_y)
    width, height = p.viewport
    return ((px - width / 2) / width * p.span, (py - height / 2) / height * p.span)
