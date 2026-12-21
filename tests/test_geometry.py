"""路径几何与"按引擎规则折线化"的测试。"""

import math

import pytest

from rwrmap.core.geometry import (
    ENGINE_SEGMENT_LENGTH_PX,
    parse_geometry,
    parse_path_data,
)


def _geom(d: str):
    return parse_geometry("path", {"d": d})


# d 属性解析


def test_相对命令与隐式重复():
    """Inkscape 惯用 `m` 开头 + 省略后续 L 的写法（map1 的墙全是这样）。"""
    segs = parse_path_data("m 10,20 3,-10 7,-2 6,6")
    assert [s.command for s in segs] == ["m", "l", "l", "l"]
    assert segs[-1].end == pytest.approx((26, 14))


def test_水平垂直与闭合():
    segs = parse_path_data("M 0,0 H 10 V 5 Z")
    assert [s.command for s in segs] == ["M", "H", "V", "Z"]
    assert segs[1].end == (10, 0)
    assert segs[2].end == (10, 5)
    assert segs[3].end == (0, 0)


def test_曲线命令识别():
    assert _geom("M 0,0 C 1,1 2,2 3,3").has_curves
    assert _geom("M 0,0 Q 1,1 2,0").has_curves
    assert _geom("M 0,0 A 5,5 0 0 1 10,0").has_curves
    assert not _geom("M 0,0 L 10,0 L 10,10").has_curves


def test_非法路径报错():
    with pytest.raises(ValueError):
        parse_path_data("M 0,0 X 3,4")
    with pytest.raises(ValueError):
        parse_path_data("10,20 L 30,40")


# 折线化


def test_直线不被细分():

    pts = _geom("M 0,0 L 200,0 L 200,100").flatten()
    assert pts == [(0, 0), (200, 0), (200, 100)]


def test_段数正比于弧长且与曲率无关():

    a1 = _geom("M 0,0 C 0,-60 60,-60 60,0").engine_segment_count
    a2 = _geom("M 0,0 C 0,-30 30,-30 30,0").engine_segment_count
    a3 = _geom("M 0,0 C 0,-15 15,-15 15,0").engine_segment_count
    a4 = _geom("M 0,0 C 37,-8 75,-8 112,0").engine_segment_count

    assert a1 == pytest.approx(60, abs=2)  # 弧长 120px = 60m ⇒ 约 60 段
    assert a2 == pytest.approx(a1 / 2, abs=2)
    assert a3 == pytest.approx(a1 / 4, abs=2)
    # 关键：A4 与 A1 弧长相近，段数就该相近——自适应细分会掉到 0.36 倍
    assert a4 == pytest.approx(a1, rel=0.15)


def test_几何读数复现():

    for chord_px, posts in ((30, 30), (15, 15)):
        h = chord_px
        geom = _geom(f"M 0,0 C 0,{-h} {chord_px},{-h} {chord_px},0")
        assert len(geom.flatten()) == pytest.approx(posts, abs=2)


def test_采样点落在曲线上():
    """折线顶点必须真在贝塞尔曲线上，否则预览会跑偏。"""
    geom = _geom("M 0,0 C 0,-60 60,-60 60,0")
    pts = geom.flatten()
    assert pts[0] == (0, 0)
    assert pts[-1] == pytest.approx((60, 0))
    # 对称形状 ⇒ 顶点关于 x=30 对称
    for a, b in zip(pts, reversed(pts)):
        assert a[0] + b[0] == pytest.approx(60)
        assert a[1] == pytest.approx(b[1])


def test_两端段长约为中点的两倍():
    """按参数 t 均匀采样的副作用，与游戏内"中间略密"的观察一致。"""
    pts = _geom("M 0,0 C 0,-60 60,-60 60,0").flatten()
    lengths = [math.dist(a, b) for a, b in zip(pts, pts[1:])]
    mid = lengths[len(lengths) // 2]
    assert lengths[0] / mid == pytest.approx(2.0, rel=0.15)


def test_段长可调():
    coarse = _geom("M 0,0 C 0,-60 60,-60 60,0").flatten(
        segment_length=ENGINE_SEGMENT_LENGTH_PX * 4
    )
    fine = _geom("M 0,0 C 0,-60 60,-60 60,0").flatten()
    assert len(coarse) * 4 == pytest.approx(len(fine), abs=3)


def test_平滑命令S与T():
    """S/T 要按"上一控制点关于当前点镜像"补出控制点。"""
    s = _geom("M 0,0 C 0,-20 20,-20 20,0 S 40,20 40,0")
    t = _geom("M 0,0 Q 10,-20 20,0 T 40,0")
    assert len(s.flatten()) > 4
    assert s.flatten()[-1] == pytest.approx((40, 0))
    assert t.flatten()[-1] == pytest.approx((40, 0))


def test_A命令退化为直线():

    pts = _geom("M 0,0 A 30,30 0 0 1 60,0").flatten()
    assert pts == [(0, 0), (60, 0)]


def test_矩形中心与锚点():
    g = parse_geometry("rect", {"x": "10", "y": "20", "width": "8", "height": "4"})
    assert g.anchor == (10, 20)
    assert g.center == (14, 22)
