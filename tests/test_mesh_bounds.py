import struct
from pathlib import Path

import pytest

from rwrmap.core.mesh_bounds import MeshFormatError, read_mesh_bounds, read_mesh_bounds_bytes


def _chunk(cid: int, body: bytes, length: int | None = None) -> bytes:
    """块 = uint16 块号 + uint32 长度（含 6 字节头）+ 内容。length 可故意写错。"""
    return struct.pack("<HI", cid, length if length is not None else 6 + len(body)) + body


def _mesh(points, *, with_bounds: bool, bad_submesh_length: bool = False) -> bytes:
    """一个子网格、独立几何、只有 FLOAT3 位置的最小网格。"""
    count = len(points)
    element = _chunk(0x5110, struct.pack("<5H", 0, 2, 1, 0, 0))  # source 0, FLOAT3, POSITION
    declaration = _chunk(0x5100, element)
    data = _chunk(0x5210, b"".join(struct.pack("<3f", *p) for p in points))
    buffer = _chunk(0x5200, struct.pack("<2H", 0, 12) + data)
    geometry = _chunk(0x5000, struct.pack("<I", count) + declaration + buffer)
    submesh_body = (
        b"Material\n" + struct.pack("<?I?", False, 3, False) + struct.pack("<3H", 0, 1, 2)
        + geometry + _chunk(0x4010, struct.pack("<H", 4))
    )
    submesh = _chunk(0x4000, submesh_body, length=7 if bad_submesh_length else None)
    body = struct.pack("<?", False) + submesh
    if with_bounds:
        body += _chunk(0x9000, struct.pack("<7f", -1, 0, -2, 1, 3, 2, 3.7))
    return struct.pack("<H", 0x1000) + b"[MeshSerializer_v1.41]\n" + _chunk(0x3000, body)


POINTS = [(-0.5, 0.0, -1.0), (0.5, 2.5, 1.0), (0.0, 1.0, 0.0)]


def test_有包围盒块就用它():
    b = read_mesh_bounds_bytes(_mesh(POINTS, with_bounds=True))
    assert b.source == "bounds_chunk" and b.version == "[MeshSerializer_v1.41]"
    assert b.min == (-1, 0, -2) and b.max == (1, 3, 2) and b.height == 3


def test_没有包围盒块就按顶点算():
    b = read_mesh_bounds_bytes(_mesh(POINTS, with_bounds=False))
    assert b.source == "vertices"
    assert b.min == (-0.5, 0.0, -1.0) and b.max == (0.5, 2.5, 1.0)


def test_子网格长度字段写错也能读():
    """vanilla 约四成文件如此；OGRE 按内容顺序读、不靠长度跳，我们也一样。"""
    b = read_mesh_bounds_bytes(_mesh(POINTS, with_bounds=True, bad_submesh_length=True))
    assert b.source == "bounds_chunk" and b.max == (1, 3, 2)


def test_不是网格文件报格式错():
    with pytest.raises(MeshFormatError):
        read_mesh_bounds_bytes(b"<mesh/>")
    with pytest.raises(MeshFormatError):
        read_mesh_bounds_bytes(_mesh(POINTS, with_bounds=True)[:40])


def test_截断的文件只抛格式错_不抛别的():

    for data in (_mesh(POINTS, with_bounds=False), _mesh(POINTS, with_bounds=True)):
        for cut in range(1, len(data)):
            try:
                read_mesh_bounds_bytes(data[:cut])
            except MeshFormatError:
                pass


def test_资产索引给出mesh路径_带不带后缀都行(tmp_path: Path):
    from rwrmap.core.asset_index import AssetIndex
    from rwrmap.core.mesh_bounds import MeshHeights

    models = tmp_path / "packages" / "vanilla" / "models"
    models.mkdir(parents=True)
    (models / "Bush5.mesh").write_bytes(_mesh(POINTS, with_bounds=True))
    (models / "broken.mesh").write_bytes(b"not a mesh")
    index = AssetIndex._scan([tmp_path / "packages"])
    assert index.mesh_file("bush5") == index.mesh_file("BUSH5.mesh") == models / "Bush5.mesh"
    heights = MeshHeights(index)
    assert heights("bush5.mesh") == 3.0
    assert heights("broken") is None and heights("nowhere") is None and heights(None) is None
