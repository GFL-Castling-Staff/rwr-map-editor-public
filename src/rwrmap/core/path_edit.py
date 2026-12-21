from __future__ import annotations

import math
from dataclasses import dataclass, field

from rwrmap.core.geometry import Geometry, PathSegment

#: 序列化时保留的小数位。多了没意义（1 px = 0.5 m），少了会肉眼可见地跑位
DECIMALS = 4

Point = tuple[float, float]


# 数据结构


@dataclass
class PathPoint:
    """一个锚点及其两根贝塞尔手柄（绝对坐标）。"""

    anchor: Point
    #: 从上一个锚点弯进来的控制点；``None`` = 这一端是直的
    handle_in: Point | None = None
    #: 往下一个锚点弯出去的控制点；``None`` = 这一端是直的
    handle_out: Point | None = None
    #: 平滑锚点：两根手柄共线，拖一根另一根反向跟随
    smooth: bool = False


@dataclass
class SubPath:
    """一条子路径：一串锚点 + 是否闭合。"""

    points: list[PathPoint] = field(default_factory=list)
    closed: bool = False


#: 节点引用：``(子路径序号, 锚点序号)``
NodeRef = tuple[int, int]
#: 手柄引用：``(子路径序号, 锚点序号, "in" 或 "out")``
HandleRef = tuple[int, int, str]


# 段列表 ↔ 节点模型


def absolute_segments(segments: list[PathSegment]) -> list[tuple[str, list[float]]]:
    """把原始段列表转成"绝对坐标 + 大写命令"的形式（只含 M/L/C/Z）。

    原始 ``args`` 可能是相对的（小写命令），逐段换算成绝对坐标；``S/Q/T`` 降级成
    三次贝塞尔、``A`` 降级成直线——编辑器不原样复现它们，也**绝不把 A 传下去**。
    """
    result: list[tuple[str, list[float]]] = []
    cursor = (0.0, 0.0)
    start = (0.0, 0.0)
    for segment in segments:
        command = segment.command.upper()
        relative = segment.command.islower()
        args = list(segment.args)
        if relative and command != "Z":
            for index in range(0, len(args) - 1, 2):
                args[index] += cursor[0]
                args[index + 1] += cursor[1]
            if command == "H":
                args[0] = segment.args[0] + cursor[0]
            elif command == "V":
                args[0] = segment.args[0] + cursor[1]
        if command == "H":
            command, args = "L", [args[0], cursor[1]]
        elif command == "V":
            command, args = "L", [cursor[0], args[0]]
        elif command in ("S", "Q", "T", "A"):
            if segment.is_curve and command != "A":
                x, y = segment.end
                c1 = (cursor[0] + (x - cursor[0]) / 3, cursor[1] + (y - cursor[1]) / 3)
                c2 = (cursor[0] + 2 * (x - cursor[0]) / 3, cursor[1] + 2 * (y - cursor[1]) / 3)
                command, args = "C", [*c1, *c2, x, y]
            else:
                command, args = "L", [segment.end[0], segment.end[1]]
        if command == "M":
            start = (args[0], args[1])
        if command == "Z":
            args = []
            cursor = start
        else:
            cursor = (args[-2], args[-1])
        result.append((command, args))
    return result


def to_subpaths(segments: list[tuple[str, list[float]]]) -> list[SubPath]:
    """段列表 → 节点模型。段列表须先经 :func:`absolute_segments`。"""
    subpaths: list[SubPath] = []
    current: SubPath | None = None
    for command, args in segments:
        if command == "M":
            current = SubPath(points=[PathPoint(anchor=(args[0], args[1]))])
            subpaths.append(current)
        elif command == "L" and current is not None:
            current.points.append(PathPoint(anchor=(args[0], args[1])))
        elif command == "C" and current is not None:
            current.points[-1].handle_out = (args[0], args[1])
            current.points.append(
                PathPoint(anchor=(args[4], args[5]), handle_in=(args[2], args[3]))
            )
        elif command == "Z" and current is not None:
            current.closed = True
    for subpath in subpaths:
        _mark_smooth(subpath)
    return subpaths


def from_subpaths(subpaths: list[SubPath]) -> list[tuple[str, list[float]]]:
    """节点模型 → 段列表（只含 M/L/C/Z）。"""
    out: list[tuple[str, list[float]]] = []
    for subpath in subpaths:
        points = subpath.points
        if not points:
            continue
        out.append(("M", [points[0].anchor[0], points[0].anchor[1]]))
        for a, b in zip(points, points[1:]):
            out.append(_segment_between(a, b))
        if subpath.closed:
            # Z 自带一条回到起点的直线。只有闭合段是曲线时才显式补一段 C，
            # 否则会在 round-trip 里凭空多出一个和起点重合的锚点
            last, first = points[-1], points[0]
            if last.handle_out is not None or first.handle_in is not None:
                out.append(_segment_between(last, first))
            out.append(("Z", []))
    return out


def _segment_between(a: PathPoint, b: PathPoint) -> tuple[str, list[float]]:
    if a.handle_out is None and b.handle_in is None:
        return ("L", [b.anchor[0], b.anchor[1]])
    c1 = a.handle_out or a.anchor
    c2 = b.handle_in or b.anchor
    return ("C", [c1[0], c1[1], c2[0], c2[1], b.anchor[0], b.anchor[1]])


def to_path_data(segments: list[tuple[str, list[float]]]) -> str:
    """序列化成 ``d`` 属性。只会出现 M / L / C / Z。"""
    parts: list[str] = []
    for command, args in segments:
        if command not in ("M", "L", "C", "Z"):
            raise ValueError(f"编辑器不产出 {command} 命令")
        if command == "Z":
            parts.append("Z")
            continue
        pairs = " ".join(
            f"{_format(args[i])},{_format(args[i + 1])}"
            for i in range(0, len(args), 2)
        )
        parts.append(f"{command} {pairs}")
    return " ".join(parts)


def subpaths_to_path_data(subpaths: list[SubPath]) -> str:
    return to_path_data(from_subpaths(subpaths))


def _format(value: float) -> str:
    text = f"{value:.{DECIMALS}f}".rstrip("0").rstrip(".")
    return text if text not in ("", "-0") else "0"


# 平滑判定与手柄联动


#: 两根手柄夹角接近 180° 的容差（度），判为"平滑"
_SMOOTH_TOLERANCE_DEG = 8.0


def _mark_smooth(subpath: SubPath) -> None:
    """按几何判定每个锚点是尖角还是平滑（供 UI 显示与拖拽联动用）。"""
    for point in subpath.points:
        if point.handle_in is None or point.handle_out is None:
            point.smooth = False
            continue
        v_in = _sub(point.anchor, point.handle_in)   # 指向锚点外侧
        v_out = _sub(point.handle_out, point.anchor)
        point.smooth = _angle_between(v_in, v_out) < _SMOOTH_TOLERANCE_DEG


def _sub(a: Point, b: Point) -> Point:
    return (a[0] - b[0], a[1] - b[1])


def _angle_between(u: Point, v: Point) -> float:
    lu, lv = math.hypot(*u), math.hypot(*v)
    if lu < 1e-9 or lv < 1e-9:
        return 180.0
    cos = max(-1.0, min(1.0, (u[0] * v[0] + u[1] * v[1]) / (lu * lv)))
    return math.degrees(math.acos(cos))


# 查询


@dataclass(frozen=True)
class Node:
    """给 UI 的节点视图。"""

    ref: NodeRef
    anchor: Point
    smooth: bool
    is_start: bool
    #: 走到这个锚点的那一段是不是曲线
    curved: bool


def nodes(geometry: Geometry) -> list[Node]:
    return nodes_from_subpaths(to_subpaths(absolute_segments(geometry.segments)))


def nodes_from_subpaths(subpaths: list[SubPath]) -> list[Node]:
    result: list[Node] = []
    for si, subpath in enumerate(subpaths):
        for pi, point in enumerate(subpath.points):
            prev = subpath.points[pi - 1] if pi > 0 else None
            curved = point.handle_in is not None or (
                prev is not None and prev.handle_out is not None
            )
            result.append(
                Node(
                    ref=(si, pi),
                    anchor=point.anchor,
                    smooth=point.smooth,
                    is_start=pi == 0,
                    curved=curved,
                )
            )
    return result


def handles(subpaths: list[SubPath]) -> list[tuple[HandleRef, Point]]:
    """所有存在的手柄：``((子, 点, "in"/"out"), 坐标)``。"""
    out: list[tuple[HandleRef, Point]] = []
    for si, subpath in enumerate(subpaths):
        for pi, point in enumerate(subpath.points):
            if point.handle_in is not None:
                out.append(((si, pi, "in"), point.handle_in))
            if point.handle_out is not None:
                out.append(((si, pi, "out"), point.handle_out))
    return out


def _get(subpaths: list[SubPath], ref: NodeRef) -> PathPoint:
    si, pi = ref
    return subpaths[si].points[pi]


# 编辑操作（都返回新的 subpaths，不改原对象）


def _clone(subpaths: list[SubPath]) -> list[SubPath]:
    return [
        SubPath(
            points=[
                PathPoint(p.anchor, p.handle_in, p.handle_out, p.smooth)
                for p in s.points
            ],
            closed=s.closed,
        )
        for s in subpaths
    ]


def move_node(subpaths: list[SubPath], ref: NodeRef, dx: float, dy: float) -> list[SubPath]:
    """平移一个锚点。它的两根手柄刚性跟随（保持切线方向不变）。"""
    out = _clone(subpaths)
    point = _get(out, ref)
    point.anchor = (point.anchor[0] + dx, point.anchor[1] + dy)
    if point.handle_in is not None:
        point.handle_in = (point.handle_in[0] + dx, point.handle_in[1] + dy)
    if point.handle_out is not None:
        point.handle_out = (point.handle_out[0] + dx, point.handle_out[1] + dy)
    return out


def translate_subpaths(subpaths: list[SubPath], dx: float, dy: float) -> list[SubPath]:
    """整条路径平移：每个锚点和它的两根手柄一起挪。

    拖动整面墙/整条壕沟走的就是这里——所有子路径、所有节点一并位移，形状不变。
    """
    out = _clone(subpaths)
    for subpath in out:
        for p in subpath.points:
            p.anchor = (p.anchor[0] + dx, p.anchor[1] + dy)
            if p.handle_in is not None:
                p.handle_in = (p.handle_in[0] + dx, p.handle_in[1] + dy)
            if p.handle_out is not None:
                p.handle_out = (p.handle_out[0] + dx, p.handle_out[1] + dy)
    return out


def move_handle(
    subpaths: list[SubPath], ref: HandleRef, dx: float, dy: float
) -> list[SubPath]:
    """拖一根手柄。平滑锚点上，另一根手柄反向跟随（业界标准联动）。"""
    out = _clone(subpaths)
    si, pi, side = ref
    point = out[si].points[pi]
    current = point.handle_in if side == "in" else point.handle_out
    if current is None:
        raise ValueError("这个方向没有手柄")
    moved = (current[0] + dx, current[1] + dy)
    if side == "in":
        point.handle_in = moved
    else:
        point.handle_out = moved

    other_side = "out" if side == "in" else "in"
    other = point.handle_out if other_side == "out" else point.handle_in
    if point.smooth and other is not None:
        # 让另一根手柄与被拖的这根共线、在锚点另一侧，长度不变
        length = math.hypot(other[0] - point.anchor[0], other[1] - point.anchor[1])
        vx, vy = point.anchor[0] - moved[0], point.anchor[1] - moved[1]
        norm = math.hypot(vx, vy)
        if norm > 1e-9:
            mirrored = (
                point.anchor[0] + vx / norm * length,
                point.anchor[1] + vy / norm * length,
            )
            if other_side == "out":
                point.handle_out = mirrored
            else:
                point.handle_in = mirrored
    return out


def insert_on_segment(
    subpaths: list[SubPath], ref: NodeRef, t: float = 0.5
) -> list[SubPath]:
    """在**走到 ``ref`` 的那一段**上插一个锚点，形状不变（de Casteljau）。

    这就是"沿着当前曲线添加节点"：曲线段按参数 t 一分为二、分毫不改，
    直线段就取插值点。新节点带上让曲线延续的平滑手柄。
    """
    out = _clone(subpaths)
    si, pi = ref
    if pi == 0:
        raise ValueError("起点之前没有段可插入")
    subpath = out[si]
    a = subpath.points[pi - 1]
    b = subpath.points[pi]

    if a.handle_out is None and b.handle_in is None:
        mid = _lerp(a.anchor, b.anchor, t)
        subpath.points.insert(pi, PathPoint(anchor=mid))
        return out

    # 三次贝塞尔剖分
    p0, p3 = a.anchor, b.anchor
    c1 = a.handle_out or a.anchor
    c2 = b.handle_in or b.anchor
    q0 = _lerp(p0, c1, t)
    q1 = _lerp(c1, c2, t)
    q2 = _lerp(c2, p3, t)
    r0 = _lerp(q0, q1, t)
    r1 = _lerp(q1, q2, t)
    mid = _lerp(r0, r1, t)

    a.handle_out = q0
    b.handle_in = q2
    subpath.points.insert(
        pi, PathPoint(anchor=mid, handle_in=r0, handle_out=r1, smooth=True)
    )
    return out


def append_node(
    subpaths: list[SubPath], si: int, anchor: Point, *, at_start: bool = False
) -> list[SubPath]:
    """在子路径的末端（或首端）**接一个新锚点**——"在曲线外添加节点"。"""
    out = _clone(subpaths)
    point = PathPoint(anchor=anchor)
    if at_start:
        out[si].points.insert(0, point)
    else:
        out[si].points.append(point)
    return out


def remove_node(subpaths: list[SubPath], ref: NodeRef) -> list[SubPath]:
    """删掉一个锚点。相邻两段并成一段（尽量保留邻居的手柄）。"""
    out = _clone(subpaths)
    si, pi = ref
    subpath = out[si]
    if len(subpath.points) <= 2:
        raise ValueError("每条子路径至少要留两个节点")
    removed = subpath.points.pop(pi)
    # 删掉的锚点若在中间，把它两侧的切线各留给邻居，避免形状突变
    if 0 < pi < len(subpath.points):
        before = subpath.points[pi - 1]
        after = subpath.points[pi]
        if removed.handle_in is not None and before.handle_out is not None:
            before.handle_out = removed.handle_in
        if removed.handle_out is not None and after.handle_in is not None:
            after.handle_in = removed.handle_out
    return out


def set_segment_curved(
    subpaths: list[SubPath], ref: NodeRef, curved: bool
) -> list[SubPath]:
    """把走到 ``ref`` 的那一段切成曲线或拉直。"""
    out = _clone(subpaths)
    si, pi = ref
    if pi == 0:
        raise ValueError("起点之前没有段")
    a = out[si].points[pi - 1]
    b = out[si].points[pi]
    if curved:
        a.handle_out = _lerp(a.anchor, b.anchor, 1 / 3)
        b.handle_in = _lerp(a.anchor, b.anchor, 2 / 3)
    else:
        a.handle_out = None
        b.handle_in = None
    return out


def set_node_smooth(
    subpaths: list[SubPath], ref: NodeRef, smooth: bool
) -> list[SubPath]:
    """把锚点设成平滑或尖角。平滑时把两根手柄拉成共线。"""
    out = _clone(subpaths)
    point = _get(out, ref)
    point.smooth = smooth
    if smooth and point.handle_in is not None and point.handle_out is not None:
        # 以两根手柄的平均方向为准，各自保持原长
        din = _sub(point.anchor, point.handle_in)
        dout = _sub(point.handle_out, point.anchor)
        li = math.hypot(*din)
        lo = math.hypot(*dout)
        dirx = din[0] + dout[0]
        diry = din[1] + dout[1]
        norm = math.hypot(dirx, diry)
        if norm > 1e-9:
            ux, uy = dirx / norm, diry / norm
            point.handle_in = (point.anchor[0] - ux * li, point.anchor[1] - uy * li)
            point.handle_out = (point.anchor[0] + ux * lo, point.anchor[1] + uy * lo)
    return out


def _lerp(a: Point, b: Point, t: float) -> Point:
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)


def nearest_t_on_segment(
    subpaths: list[SubPath], ref: NodeRef, x: float, y: float, samples: int = 24
) -> float:
    """光标最接近段上的哪个参数 t——右键"在此处插点"要在点到的地方插。"""
    si, pi = ref
    a = subpaths[si].points[pi - 1]
    b = subpaths[si].points[pi]
    best_t, best_d = 0.5, float("inf")
    for i in range(samples + 1):
        t = i / samples
        px, py = _point_on_segment(a, b, t)
        d = math.hypot(px - x, py - y)
        if d < best_d:
            best_d, best_t = d, t
    return best_t


#: 单段"弧长 / 端点直线距离"超过这个比值，判为**绕了一大圈**——被拖出了尖刺或
#: 折返，展平后贴着自己走，游戏里摆成两道贴在一起的平行墙或一根尖刺

#:

#: edelweiss 的手绘装饰墙（弧/弦 ~7）。尖刺/折返轻松上 30。取 4.0 干净分开。
#: **不做成语料规则**（会误报那 3 段装饰墙），只当编辑期提示，且只对本次编辑碰过的
#: 墙发保存前警告。
OVERSHOOT_RATIO = 4.0


def segment_arc_over_chord(a: PathPoint, b: PathPoint, samples: int = 32) -> float:
    """一段的 弧长 / 端点直线距离。直线段恒为 1；端点重合返回 inf。"""
    chord = math.dist(a.anchor, b.anchor)
    if a.handle_out is None and b.handle_in is None:
        return 1.0
    pts = [_point_on_segment(a, b, i / samples) for i in range(samples + 1)]
    arc = sum(math.dist(u, v) for u, v in zip(pts, pts[1:]))
    if chord < 1e-6:
        return float("inf") if arc > 1e-6 else 1.0
    return arc / chord


def overshooting_segments(
    subpaths: list[SubPath], ratio: float = OVERSHOOT_RATIO
) -> list[NodeRef]:
    """返回**绕了一大圈**的段（走到该锚点的那一段）——尖刺 / 折返 / 平行墙。"""
    out: list[NodeRef] = []
    for si, subpath in enumerate(subpaths):
        for pi in range(1, len(subpath.points)):
            a, b = subpath.points[pi - 1], subpath.points[pi]
            if segment_arc_over_chord(a, b) > ratio:
                out.append((si, pi))
    return out


def _point_on_segment(a: PathPoint, b: PathPoint, t: float) -> Point:
    if a.handle_out is None and b.handle_in is None:
        return _lerp(a.anchor, b.anchor, t)
    p0, p3 = a.anchor, b.anchor
    c1 = a.handle_out or a.anchor
    c2 = b.handle_in or b.anchor
    mt = 1 - t
    x = mt**3 * p0[0] + 3 * mt**2 * t * c1[0] + 3 * mt * t**2 * c2[0] + t**3 * p3[0]
    y = mt**3 * p0[1] + 3 * mt**2 * t * c1[1] + 3 * mt * t**2 * c2[1] + t**3 * p3[1]
    return (x, y)


__all__ = [
    "DECIMALS",
    "HandleRef",
    "Node",
    "NodeRef",
    "PathPoint",
    "SubPath",
    "OVERSHOOT_RATIO",
    "absolute_segments",
    "append_node",
    "overshooting_segments",
    "segment_arc_over_chord",
    "from_subpaths",
    "handles",
    "insert_on_segment",
    "move_handle",
    "move_node",
    "nearest_t_on_segment",
    "nodes",
    "nodes_from_subpaths",
    "remove_node",
    "set_node_smooth",
    "set_segment_curved",
    "subpaths_to_path_data",
    "to_path_data",
    "to_subpaths",
    "translate_subpaths",
]
