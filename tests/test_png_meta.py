"""PNG 元数据读取测试（不解码像素，只走块表）。"""

import zlib
from pathlib import Path

import pytest
from PIL import Image

from rwrmap.core.png_meta import PngError, read_png_meta
from tests.conftest import add_gama, insert_png_chunk


def _write_png(path: Path, size=(8, 8), mode="L", **params) -> Path:
    Image.new(mode, size).save(path, **params)
    return path


def test_灰度高度图(tmp_path: Path):
    meta = read_png_meta(_write_png(tmp_path / "h.png", (1025, 1025), "L"))
    assert meta.size == (1025, 1025)
    assert meta.color_type == 0
    assert meta.color_type_name == "灰度"
    assert meta.bit_depth == 8
    assert meta.is_grayscale
    assert meta.channels == 1
    assert not meta.has_gama
    assert meta.chunks[0] == "IHDR"
    assert meta.chunks[-1] == "IEND"


def test_rgba(tmp_path: Path):
    meta = read_png_meta(_write_png(tmp_path / "m.png", (16, 8), "RGBA"))
    assert meta.color_type == 6
    assert meta.color_type_name == "RGBA"
    assert meta.channels == 4
    assert not meta.is_grayscale


def test_gama块可读出(tmp_path: Path):

    path = add_gama(_write_png(tmp_path / "g.png", (4, 4), "L"), 1 / 2.2)
    meta = read_png_meta(path)
    assert meta.has_gama
    assert meta.gamma == pytest.approx(1 / 2.2, abs=1e-4)


def test_iccp块可读出(tmp_path: Path):

    out = _write_png(tmp_path / "i.png", (4, 4), "L")
    insert_png_chunk(out, b"iCCP", b"name\x00\x00" + zlib.compress(b"fake icc profile"))

    meta = read_png_meta(out)
    assert meta.has_iccp
    assert "iCCP" in meta.chunks
    assert Image.open(out).size == (4, 4)  # 塞进去的块不影响真解码


def test_描述字符串(tmp_path: Path):
    meta = read_png_meta(_write_png(tmp_path / "d.png", (1025, 1025), "L"))
    assert meta.describe() == "1025×1025 灰度 8bit×1"


def test_非png报错(tmp_path: Path):
    bad = tmp_path / "x.png"
    bad.write_bytes(b"not a png at all")
    with pytest.raises(PngError):
        read_png_meta(bad)


def test_截断的png报错(tmp_path: Path):
    bad = tmp_path / "t.png"
    bad.write_bytes(read_png_meta.__module__.encode()[:4] or b"")
    bad.write_bytes(b"\x89PNG\r\n\x1a\n")
    with pytest.raises(PngError):
        read_png_meta(bad)


def test_文件大小(tmp_path: Path):
    path = _write_png(tmp_path / "s.png", (32, 32), "L")
    assert read_png_meta(path).file_size == path.stat().st_size
