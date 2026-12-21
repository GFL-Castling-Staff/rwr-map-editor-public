"""transform 矩阵与世界坐标换算测试。"""

import math

import pytest

from rwrmap.core.transform import (
    Matrix,
    heading_degrees,
    parse_transform,
    svg_to_world,
    world_to_svg,
)


def approx(pt, expected):
    assert pt[0] == pytest.approx(expected[0], abs=1e-6)
    assert pt[1] == pytest.approx(expected[1], abs=1e-6)


def test_恒等变换():
    assert parse_transform(None) == Matrix.identity()
    assert parse_transform("") == Matrix.identity()
    approx(Matrix.identity().apply(3, 4), (3, 4))


def test_translate():
    approx(parse_transform("translate(0,1024)").apply(10, 20), (10, 1044))
    approx(parse_transform("translate(5)").apply(10, 20), (15, 20))


def test_scale_rotate_skew():
    approx(parse_transform("scale(2,3)").apply(10, 20), (20, 60))
    approx(parse_transform("rotate(90)").apply(1, 0), (0, 1))
    approx(parse_transform("rotate(90,1,0)").apply(1, 0), (1, 0))
    approx(parse_transform("skewX(45)").apply(0, 2), (2, 2))


def test_matrix_与空格逗号混排():
    m = parse_transform("matrix(0 1 -1 0 0 0)")
    approx(m.apply(1, 0), (0, 1))
    assert parse_transform("matrix(0,1,-1,0,0,0)") == m


def test_多段变换按从左到右复合():
    """SVG 规定 transform="A B" 等价于先应用 B 再应用 A。"""
    m = parse_transform("translate(100,0) scale(2)")
    approx(m.apply(1, 1), (102, 2))


def test_坦克实例():
    """matrix(0,1,-1,0,0,0) + (1024,-1064) 应落在地图中心偏东 40px = 东 20m。"""
    m = parse_transform("matrix(0,1,-1,0,0,0)")
    user = m.apply(1024, -1064)
    approx(user, (1064, 1024))
    approx(svg_to_world(*user), (532.0, 512.0))

    approx(world_to_svg(532.0, 512.0), (1064, 1024))


def test_朝向默认南随矩阵顺时针旋转():

    assert heading_degrees(Matrix.identity()) == pytest.approx(0.0)
    # matrix(0,1,-1,0,0,0) 把 +x 转到 +y，即北向上视角下顺时针 90°
    assert heading_degrees(parse_transform("matrix(0,1,-1,0,0,0)")) == pytest.approx(90.0)
    assert heading_degrees(parse_transform("rotate(180)")) == pytest.approx(180.0)


def test_矩阵乘法结合律():
    a = parse_transform("translate(3,5)")
    b = parse_transform("rotate(30)")
    c = parse_transform("scale(2,4)")
    lhs = (a @ b) @ c
    rhs = a @ (b @ c)
    for x, y in zip(lhs.as_tuple(), rhs.as_tuple()):
        assert x == pytest.approx(y)


def test_非法_transform_报错():
    with pytest.raises(ValueError):
        parse_transform("wobble(3)")


def test_缩放检测():

    assert parse_transform("matrix(0,1,-1,0,0,0)").scale_factors() == pytest.approx(
        (1.0, 1.0)
    )
    sx, sy = parse_transform("scale(2,3)").scale_factors()
    assert (sx, sy) == pytest.approx((2.0, 3.0))
    assert not parse_transform("rotate(37)").has_scaling()
    assert parse_transform("scale(1.001)").has_scaling()


def test_角度换算无累积误差():
    for deg in (0, 45, 90, 135, 180, 225, 270, 315):
        m = parse_transform(f"rotate({deg})")
        assert heading_degrees(m) % 360 == pytest.approx(deg % 360, abs=1e-9)
        assert math.isclose(m.determinant(), 1.0, abs_tol=1e-9)
