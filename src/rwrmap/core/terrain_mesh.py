"""由高度图生成地形网格（无头，禁止 import Qt）。"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field

from PIL import Image

from rwrmap.core.map_dir import MapDirectory

#: 默认采样间距（米/顶点）
DEFAULT_SPACING_M = 4.0

#: 顶点上限，防止有人把 spacing 调得太小把内存撑爆
MAX_VERTICES_PER_SIDE = 1025


def to_scene(world_x: float, world_y: float, height: float) -> tuple[float, float, float]:
    """世界坐标（+x 东 / +y 南 / 高度） → QtQuick3D 场景坐标（Y 向上）。"""
    return (world_x, height, world_y)


@dataclass
class TerrainMesh:
    """一张地形网格。坐标已经是场景坐标（Y 向上，米）。"""

    resolution: int
    world_size: tuple[float, float]
    max_height: float
    positions: list[tuple[float, float, float]] = field(default_factory=list)
    normals: list[tuple[float, float, float]] = field(default_factory=list)
    uvs: list[tuple[float, float]] = field(default_factory=list)
    indices: list[int] = field(default_factory=list)

    @property
    def vertex_count(self) -> int:
        return len(self.positions)

    @property
    def triangle_count(self) -> int:
        return len(self.indices) // 3

    @property
    def height_range(self) -> tuple[float, float]:
        if not self.positions:
            return (0.0, 0.0)
        heights = [p[1] for p in self.positions]
        return (min(heights), max(heights))

    def vertex_bytes(self) -> bytes:
        """交错的顶点缓冲：position(3f) + normal(3f) + uv(2f)，共 32 字节/顶点。"""
        packer = struct.Struct("<8f")
        return b"".join(
            packer.pack(*position, *normal, *uv)
            for position, normal, uv in zip(self.positions, self.normals, self.uvs)
        )

    def index_bytes(self) -> bytes:
        """uint32 索引缓冲。"""
        return struct.pack(f"<{len(self.indices)}I", *self.indices)

    def bounds(self) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
        """包围盒（场景坐标），QQuick3DGeometry 要它才能正确剔除。"""
        low, high = self.height_range
        return ((0.0, low, 0.0), (self.world_size[0], high, self.world_size[1]))


def build_terrain_mesh(
    map_dir: MapDirectory,
    *,
    spacing_m: float = DEFAULT_SPACING_M,
    heightmap: Image.Image | None = None,
) -> TerrainMesh:
    """由地图的高度图生成网格。"""
    world = map_dir.world_size or (1024.0, 1024.0)
    max_height = map_dir.terrain.max_height or 25.0

    if heightmap is None:
        meta = map_dir.heightmap
        if meta is None:
            return _flat_mesh(world, max_height, spacing_m)
        with Image.open(meta.path) as raw:
            heightmap = raw.convert("L").copy()
    else:
        heightmap = heightmap.convert("L")

    side = min(MAX_VERTICES_PER_SIDE, max(2, int(round(world[0] / spacing_m)) + 1))
    sampled = heightmap if heightmap.size == (side, side) else heightmap.resize(
        (side, side), Image.BILINEAR
    )
    grey = sampled.tobytes()

    scale = max_height / 255.0
    step_x = world[0] / (side - 1)
    step_y = world[1] / (side - 1)

    mesh = TerrainMesh(resolution=side, world_size=world, max_height=max_height)
    heights = [grey[row * side + col] * scale for row in range(side) for col in range(side)]

    for row in range(side):
        for col in range(side):
            world_x = col * step_x
            world_y = row * step_y
            mesh.positions.append(to_scene(world_x, world_y, heights[row * side + col]))
            mesh.uvs.append((col / (side - 1), row / (side - 1)))
            mesh.normals.append(
                _normal_at(heights, side, row, col, step_x, step_y)
            )

    for row in range(side - 1):
        base = row * side
        for col in range(side - 1):
            a = base + col
            b = a + 1
            c = a + side
            d = c + 1
            mesh.indices.extend((a, c, b, b, c, d))

    return mesh


def _normal_at(
    heights: list[float], side: int, row: int, col: int, step_x: float, step_y: float
) -> tuple[float, float, float]:
    """中心差分求法线。边界退化成单侧差分。"""
    left = heights[row * side + max(col - 1, 0)]
    right = heights[row * side + min(col + 1, side - 1)]
    up = heights[max(row - 1, 0) * side + col]
    down = heights[min(row + 1, side - 1) * side + col]

    span_x = step_x * (2 if 0 < col < side - 1 else 1)
    span_y = step_y * (2 if 0 < row < side - 1 else 1)
    dx = (right - left) / span_x
    dy = (down - up) / span_y

    # 场景坐标里 y 是高度、z 是世界 y
    length = math.sqrt(dx * dx + 1.0 + dy * dy)
    return (-dx / length, 1.0 / length, -dy / length)


def _flat_mesh(
    world: tuple[float, float], max_height: float, spacing_m: float
) -> TerrainMesh:
    """没有高度图时的平板，保证 3D 视图不至于空白。"""
    side = 2
    mesh = TerrainMesh(resolution=side, world_size=world, max_height=max_height)
    for row in range(side):
        for col in range(side):
            mesh.positions.append(to_scene(col * world[0], row * world[1], 0.0))
            mesh.normals.append((0.0, 1.0, 0.0))
            mesh.uvs.append((float(col), float(row)))
    mesh.indices.extend((0, 2, 1, 1, 2, 3))
    return mesh


def interpolate_gray(data: bytes, width: int, height: int, col: float, row: float) -> float:
    """在灰度高度图上取 (col, row) 处的值——**照搬引擎的算法**，不是普通双线性。"""
    col = min(max(col, 0.0), width - 1.0)
    row = min(max(row, 0.0), height - 1.0)
    xi, zi = int(col), int(row)
    if xi >= width - 1:
        xi, fx = max(width - 2, 0), 1.0
    else:
        fx = col - xi
    if zi >= height - 1:
        zi, fz = max(height - 2, 0), 1.0
    else:
        fz = row - zi
    if width < 2 or height < 2:
        return float(data[0])
    t1 = data[zi * width + xi]
    t2 = data[zi * width + xi + 1]
    b1 = data[(zi + 1) * width + xi]
    b2 = data[(zi + 1) * width + xi + 1]
    mid = (b1 + t2) / 2.0
    if fx + fz <= 1:
        b2 = mid + (mid - t1)
    else:
        t1 = mid + (mid - b2)
    top = t1 * (1 - fx) + t2 * fx
    bottom = b1 * (1 - fx) + b2 * fx
    return top * (1 - fz) + bottom * fz


def make_height_sampler(map_dir: MapDirectory, *, heightmap: Image.Image | None = None):
    """返回 ``(world_x, world_y) -> 米`` 的地形采样闭包。"""
    meta = map_dir.heightmap
    world = map_dir.world_size or (1024.0, 1024.0)
    max_height = map_dir.terrain.max_height or 25.0
    if meta is None and heightmap is None:
        return lambda x, y: 0.0

    if heightmap is not None:
        grey = heightmap.convert("L").copy()
    else:
        with Image.open(meta.path) as raw:
            grey = raw.convert("L").copy()
    width, height = grey.size
    data = grey.tobytes()
    scale = max_height / 255.0

    def sample(world_x: float, world_y: float) -> float:

        col = world_x / world[0] * (width - 1)
        row = world_y / world[1] * (height - 1)
        return interpolate_gray(data, width, height, col, row) * scale

    return sample
