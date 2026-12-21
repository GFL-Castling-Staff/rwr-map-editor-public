from __future__ import annotations

import os
import struct
from dataclasses import dataclass
from pathlib import Path

# 块号（OgreMeshFileFormat.h）
M_MESH = 0x3000
M_SUBMESH = 0x4000
M_SUBMESH_OPERATION = 0x4010
M_SUBMESH_BONE_ASSIGNMENT = 0x4100
M_SUBMESH_TEXTURE_ALIAS = 0x4200
M_GEOMETRY = 0x5000
M_GEOMETRY_VERTEX_DECLARATION = 0x5100
M_GEOMETRY_VERTEX_ELEMENT = 0x5110
M_GEOMETRY_VERTEX_BUFFER = 0x5200
M_GEOMETRY_VERTEX_BUFFER_DATA = 0x5210
M_MESH_SKELETON_LINK = 0x6000
M_MESH_BONE_ASSIGNMENT = 0x7000
M_MESH_BOUNDS = 0x9000

#: readMesh 认的全部顶层子块（其余的我们不关心，按长度跳过）
_MESH_CHILDREN = {
    M_GEOMETRY, M_SUBMESH, M_MESH_SKELETON_LINK, M_MESH_BONE_ASSIGNMENT, 0x8000,
    M_MESH_BOUNDS, 0xA000, 0xB000, 0xC000, 0xD000, 0xE000,
}
_SUBMESH_CHILDREN = {M_SUBMESH_OPERATION, M_SUBMESH_BONE_ASSIGNMENT, M_SUBMESH_TEXTURE_ALIAS}
_CHUNK_HEADER = 6  # STREAM_OVERHEAD_SIZE：uint16 块号 + uint32 长度

VES_POSITION = 1
VET_FLOAT3 = 2


class MeshFormatError(ValueError):
    """文件不是能读的 OGRE 二进制网格。"""


@dataclass(frozen=True)
class MeshBounds:
    """模型坐标系下的轴对齐包围盒（米，+y 向上）。"""

    min: tuple[float, float, float]
    max: tuple[float, float, float]
    #: ``bounds_chunk``（文件自带）或 ``vertices``（按顶点算）
    source: str
    version: str

    @property
    def size(self) -> tuple[float, float, float]:
        return tuple(b - a for a, b in zip(self.min, self.max))  # type: ignore[return-value]

    @property
    def height(self) -> float:
        return self.max[1] - self.min[1]


class _Reader:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0

    def eof(self) -> bool:
        return self.pos >= len(self.data)

    def take(self, fmt: str):
        values = struct.unpack_from("<" + fmt, self.data, self.pos)
        self.pos += struct.calcsize("<" + fmt)
        return values

    def string(self) -> str:
        end = self.data.index(b"\n", self.pos)
        text = self.data[self.pos:end].decode("utf-8", "replace")
        self.pos = end + 1
        return text

    def chunk(self) -> tuple[int, int]:
        """读块头（块号, 含头长度）。"""
        return self.take("HI")  # type: ignore[return-value]

    def back(self) -> None:
        self.pos -= _CHUNK_HEADER


class _Geometry:
    """一份 VertexData：声明 + 缓冲，只为取位置。"""

    def __init__(self) -> None:
        self.vertex_count = 0
        self.position: tuple[int, int] | None = None  # (source, offset)
        self.buffers: dict[int, tuple[int, int]] = {}  # bind → (数据起点, 每顶点字节数)

    def extent(self, data: bytes, acc: list[list[float]]) -> None:
        if self.position is None or self.position[0] not in self.buffers:
            return
        start, stride = self.buffers[self.position[0]]
        base = start + self.position[1]
        if self.vertex_count and base + (self.vertex_count - 1) * stride + 12 > len(data):
            raise MeshFormatError("顶点数据越过文件末尾（文件被截断？）")
        for i in range(self.vertex_count):
            x, y, z = struct.unpack_from("<3f", data, base + i * stride)
            for k, v in enumerate((x, y, z)):
                acc[0][k] = min(acc[0][k], v)
                acc[1][k] = max(acc[1][k], v)


def _read_geometry(r: _Reader) -> _Geometry:
    g = _Geometry()
    (g.vertex_count,) = r.take("I")
    while not r.eof():
        cid, _ = r.chunk()
        if cid == M_GEOMETRY_VERTEX_DECLARATION:
            while not r.eof():
                eid, _ = r.chunk()
                if eid != M_GEOMETRY_VERTEX_ELEMENT:
                    r.back()
                    break
                source, vtype, semantic, offset, _index = r.take("5H")
                if semantic == VES_POSITION and vtype == VET_FLOAT3 and g.position is None:
                    g.position = (source, offset)
        elif cid == M_GEOMETRY_VERTEX_BUFFER:
            bind, vsize = r.take("2H")
            did, _ = r.chunk()
            if did != M_GEOMETRY_VERTEX_BUFFER_DATA:
                raise MeshFormatError("顶点缓冲后面不是顶点数据块")
            g.buffers[bind] = (r.pos, vsize)
            r.pos += g.vertex_count * vsize
            if r.pos > len(r.data):
                raise MeshFormatError("顶点缓冲越过文件末尾（文件被截断？）")
        else:
            r.back()
            break
    return g


def _read_submesh(r: _Reader, geometries: list[_Geometry]) -> None:
    r.string()  # 材质名
    (shared,) = r.take("?")
    (index_count,) = r.take("I")
    (idx32,) = r.take("?")
    r.pos += index_count * (4 if idx32 else 2)
    if not shared:
        cid, _ = r.chunk()
        if cid != M_GEOMETRY:
            raise MeshFormatError("子网格缺几何块")
        geometries.append(_read_geometry(r))
    while not r.eof():
        cid, _ = r.chunk()
        if cid == M_SUBMESH_OPERATION:
            r.take("H")
        elif cid == M_SUBMESH_BONE_ASSIGNMENT:
            r.take("IHf")
        elif cid == M_SUBMESH_TEXTURE_ALIAS:
            r.string()
            r.string()
        else:
            r.back()
            break


def read_mesh_bounds_bytes(data: bytes) -> MeshBounds:
    """解析内存里的 .mesh 字节。格式不对抛 :class:`MeshFormatError`。"""
    r = _Reader(data)
    try:
        (header,) = r.take("H")
        if header != 0x1000:
            raise MeshFormatError(f"不是 OGRE 二进制网格（文件头 0x{header:04X}）")
        version = r.string()
        cid, _ = r.chunk()
        if cid != M_MESH:
            raise MeshFormatError(f"文件头后不是 M_MESH（0x{cid:04X}）")
        r.take("?")  # skeletallyAnimated
        geometries: list[_Geometry] = []
        bounds: tuple[float, ...] | None = None
        while not r.eof():
            cid, length = r.chunk()
            if cid not in _MESH_CHILDREN:
                break
            if cid == M_GEOMETRY:
                geometries.append(_read_geometry(r))
            elif cid == M_SUBMESH:
                _read_submesh(r, geometries)
            elif cid == M_MESH_SKELETON_LINK:
                r.string()
            elif cid == M_MESH_BONE_ASSIGNMENT:
                r.take("IHf")
            elif cid == M_MESH_BOUNDS:
                bounds = r.take("7f")
                break  # 要的就是它
            else:
                # LOD、名字表、边表、姿态、动画、极值：不关心，按长度跳
                r.pos += length - _CHUNK_HEADER
            if r.pos > len(data):
                raise MeshFormatError("块越过文件末尾（文件被截断？）")

        if bounds is not None:
            return MeshBounds(tuple(bounds[0:3]), tuple(bounds[3:6]), "bounds_chunk", version)
        acc = [[float("inf")] * 3, [float("-inf")] * 3]
        for g in geometries:
            g.extent(data, acc)
    except (struct.error, ValueError) as exc:
        if isinstance(exc, MeshFormatError):
            raise
        raise MeshFormatError(f"读到一半格式对不上：{exc}") from exc
    if acc[0][0] == float("inf"):
        raise MeshFormatError("既没有包围盒块，也没读到顶点位置")
    return MeshBounds(tuple(acc[0]), tuple(acc[1]), "vertices", version)


def read_mesh_bounds(path: str | os.PathLike[str]) -> MeshBounds:
    """读一个 .mesh 文件的包围盒。"""
    return read_mesh_bounds_bytes(Path(path).read_bytes())


class MeshHeights:
    """``名字 -> 模型高度（米）`` 的查找器，给 3D 预览当高度回退链的一档。"""

    def __init__(self, assets) -> None:
        self._assets = assets
        self._cache: dict[str, float | None] = {}

    def __call__(self, name: str | None) -> float | None:
        if not name:
            return None
        key = name.lower()
        if key not in self._cache:
            path = self._assets.mesh_file(name)
            height = None
            if path is not None:
                try:
                    height = read_mesh_bounds(path).height
                except (MeshFormatError, OSError, struct.error):
                    height = None
            self._cache[key] = height
        return self._cache[key]
