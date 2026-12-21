"""SVG transform 矩阵与 RWR 世界坐标换算。"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass


PIXELS_TO_METERS = 0.5


@dataclass(frozen=True)
class Matrix:
    """SVG 2D 仿射矩阵 ``matrix(a b c d e f)``::

        | a c e |
        | b d f |
        | 0 0 1 |
    """

    a: float = 1.0
    b: float = 0.0
    c: float = 0.0
    d: float = 1.0
    e: float = 0.0
    f: float = 0.0

    @classmethod
    def identity(cls) -> Matrix:
        return cls()

    @classmethod
    def translate(cls, tx: float, ty: float = 0.0) -> Matrix:
        return cls(1, 0, 0, 1, tx, ty)

    @classmethod
    def scale(cls, sx: float, sy: float | None = None) -> Matrix:
        return cls(sx, 0, 0, sx if sy is None else sy, 0, 0)

    @classmethod
    def rotate(cls, deg: float, cx: float = 0.0, cy: float = 0.0) -> Matrix:
        rad = math.radians(deg)
        cos, sin = math.cos(rad), math.sin(rad)
        rot = cls(cos, sin, -sin, cos, 0, 0)
        if cx or cy:
            return cls.translate(cx, cy) @ rot @ cls.translate(-cx, -cy)
        return rot

    @classmethod
    def skew_x(cls, deg: float) -> Matrix:
        return cls(1, 0, math.tan(math.radians(deg)), 1, 0, 0)

    @classmethod
    def skew_y(cls, deg: float) -> Matrix:
        return cls(1, math.tan(math.radians(deg)), 0, 1, 0, 0)

    # -- 运算 -------------------------------------------------------------

    def __matmul__(self, other: Matrix) -> Matrix:
        """矩阵乘法：``self @ other`` 表示先应用 other 再应用 self。"""
        return Matrix(
            self.a * other.a + self.c * other.b,
            self.b * other.a + self.d * other.b,
            self.a * other.c + self.c * other.d,
            self.b * other.c + self.d * other.d,
            self.a * other.e + self.c * other.f + self.e,
            self.b * other.e + self.d * other.f + self.f,
        )

    def apply(self, x: float, y: float) -> tuple[float, float]:
        """把点 (x, y) 变换到父坐标系。"""
        return (self.a * x + self.c * y + self.e, self.b * x + self.d * y + self.f)

    def apply_vector(self, x: float, y: float) -> tuple[float, float]:
        """变换向量（忽略平移分量）。"""
        return (self.a * x + self.c * y, self.b * x + self.d * y)

    def determinant(self) -> float:
        return self.a * self.d - self.b * self.c

    def inverse(self) -> Matrix:
        det = self.determinant()
        if abs(det) < 1e-12:
            raise ValueError("矩阵不可逆")
        return Matrix(
            self.d / det,
            -self.b / det,
            -self.c / det,
            self.a / det,
            (self.c * self.f - self.d * self.e) / det,
            (self.b * self.e - self.a * self.f) / det,
        )

    def as_tuple(self) -> tuple[float, float, float, float, float, float]:
        return (self.a, self.b, self.c, self.d, self.e, self.f)

    # -- 分解 -------------------------------------------------------------

    def scale_factors(self) -> tuple[float, float]:
        """两个基向量的长度，即 x/y 方向的缩放倍率。"""
        return (math.hypot(self.a, self.b), math.hypot(self.c, self.d))

    def has_scaling(self, tolerance: float = 1e-4) -> bool:

        sx, sy = self.scale_factors()
        return abs(sx - 1.0) > tolerance or abs(sy - 1.0) > tolerance

    def rotation_degrees(self) -> float:
        """主旋转角，单位度；北向上视角下顺时针为正。"""
        return math.degrees(math.atan2(self.b, self.a))

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Matrix):
            return NotImplemented
        return all(
            math.isclose(x, y, abs_tol=1e-12)
            for x, y in zip(self.as_tuple(), other.as_tuple())
        )

    def __hash__(self) -> int:
        return hash(self.as_tuple())


_FUNC_RE = re.compile(r"\s*([a-zA-Z]+)\s*\(([^)]*)\)\s*")
_NUM_RE = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")


def parse_transform(value: str | None) -> Matrix:
    """解析 SVG ``transform`` 属性，返回复合矩阵。

    多个变换按 SVG 规范从左到右复合（``"A B"`` 等价于先 B 后 A）。
    遇到未知函数或参数个数不对时抛 :class:`ValueError`——静默忽略会让坐标算错，
    宁可报错。
    """
    if not value or not value.strip():
        return Matrix.identity()

    result = Matrix.identity()
    pos = 0
    text = value.strip()
    while pos < len(text):
        match = _FUNC_RE.match(text, pos)
        if not match:
            raise ValueError(f"无法解析的 transform 片段：{text[pos:]!r}")
        name = match.group(1)
        args = [float(n) for n in _NUM_RE.findall(match.group(2))]
        result = result @ _build(name, args)
        pos = match.end()
        # 允许函数之间用逗号分隔
        while pos < len(text) and text[pos] in ", \t\r\n":
            pos += 1
    return result


def _build(name: str, args: list[float]) -> Matrix:
    match (name, len(args)):
        case ("matrix", 6):
            return Matrix(*args)
        case ("translate", 1):
            return Matrix.translate(args[0])
        case ("translate", 2):
            return Matrix.translate(*args)
        case ("scale", 1):
            return Matrix.scale(args[0])
        case ("scale", 2):
            return Matrix.scale(*args)
        case ("rotate", 1):
            return Matrix.rotate(args[0])
        case ("rotate", 3):
            return Matrix.rotate(*args)
        case ("skewX", 1):
            return Matrix.skew_x(args[0])
        case ("skewY", 1):
            return Matrix.skew_y(args[0])
    raise ValueError(f"不支持的 transform 函数：{name}({', '.join(map(str, args))})")


def svg_to_world(x: float, y: float) -> tuple[float, float]:
    """SVG 用户坐标（px）→ 世界坐标（m）。"""
    return (x * PIXELS_TO_METERS, y * PIXELS_TO_METERS)


def world_to_svg(x: float, y: float) -> tuple[float, float]:
    """世界坐标（m）→ SVG 用户坐标（px）。"""
    return (x / PIXELS_TO_METERS, y / PIXELS_TO_METERS)


def heading_degrees(matrix: Matrix) -> float:
    """物件朝向，单位度。"""
    return matrix.rotation_degrees()
