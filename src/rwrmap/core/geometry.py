"""SVG 几何元素的局部几何解析（rect / path / circle / use ...）。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field


CURVE_COMMANDS = frozenset("CcSsQqTtAa")

#: 引擎切曲线用的段长，单位 SVG px（1 米 = 2 px）。
#:

#: 即段长 1.00~1.07m，取 1.0m 为工作值。
ENGINE_SEGMENT_LENGTH_PX = 2.0

_NUM_RE = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_CMD_RE = re.compile(r"[MmZzLlHhVvCcSsQqTtAa]")

#: 各路径命令的参数个数
_ARITY = {
    "M": 2, "L": 2, "T": 2,
    "H": 1, "V": 1,
    "C": 6, "S": 4, "Q": 4,
    "A": 7,
    "Z": 0,
}


@dataclass(frozen=True)
class PathSegment:
    """一段路径命令及其绝对终点。"""

    command: str
    #: 原始参数（未转绝对）
    args: tuple[float, ...]
    #: 该段的绝对终点；``Z`` 段为子路径起点
    end: tuple[float, float]
    is_curve: bool


@dataclass
class Geometry:
    """元素的局部几何（未套用任何 transform）。"""

    kind: str
    anchor: tuple[float, float] = (0.0, 0.0)
    width: float | None = None
    height: float | None = None
    segments: list[PathSegment] = field(default_factory=list)

    @property
    def has_curves(self) -> bool:
        return any(seg.is_curve for seg in self.segments)

    @property
    def points(self) -> list[tuple[float, float]]:
        """路径各段终点（曲线只取端点，不展开）。"""
        return [seg.end for seg in self.segments]

    def flatten(
        self, segment_length: float = ENGINE_SEGMENT_LENGTH_PX
    ) -> list[tuple[float, float]]:
        """按引擎的规则把路径折线化，返回局部坐标下的顶点序列。"""
        return flatten_segments(self.segments, segment_length)

    @property
    def engine_segment_count(self) -> int:

        return max(len(self.flatten()) - 1, 0)

    @property
    def center(self) -> tuple[float, float]:
        """形状中心；只有 rect 与锚点不同。"""
        if self.kind == "rect" and self.width is not None and self.height is not None:
            return (self.anchor[0] + self.width / 2, self.anchor[1] + self.height / 2)
        return self.anchor


def _num(value: str | None, default: float = 0.0) -> float:
    if value is None:
        return default
    match = _NUM_RE.match(value.strip())
    return float(match.group()) if match else default


def parse_geometry(tag: str, attrib) -> Geometry:
    """按标签名解析局部几何。``attrib`` 是 lxml 的属性映射。"""
    match tag:
        case "rect":
            return Geometry(
                kind="rect",
                anchor=(_num(attrib.get("x")), _num(attrib.get("y"))),
                width=_num(attrib.get("width")),
                height=_num(attrib.get("height")),
            )
        case "path":
            segments = parse_path_data(attrib.get("d"))
            anchor = segments[0].end if segments else (0.0, 0.0)
            return Geometry(kind="path", anchor=anchor, segments=segments)
        case "circle":
            return Geometry(
                kind="circle",
                anchor=(_num(attrib.get("cx")), _num(attrib.get("cy"))),
                width=_num(attrib.get("r")) * 2,
                height=_num(attrib.get("r")) * 2,
            )
        case "ellipse":
            return Geometry(
                kind="ellipse",
                anchor=(_num(attrib.get("cx")), _num(attrib.get("cy"))),
                width=_num(attrib.get("rx")) * 2,
                height=_num(attrib.get("ry")) * 2,
            )
        case "use" | "image":
            return Geometry(
                kind=tag,
                anchor=(_num(attrib.get("x")), _num(attrib.get("y"))),
                width=_num(attrib.get("width")) or None,
                height=_num(attrib.get("height")) or None,
            )
        case "line":
            return Geometry(
                kind="line", anchor=(_num(attrib.get("x1")), _num(attrib.get("y1")))
            )
        case "polygon" | "polyline":
            nums = [float(n) for n in _NUM_RE.findall(attrib.get("points") or "")]
            anchor = (nums[0], nums[1]) if len(nums) >= 2 else (0.0, 0.0)
            return Geometry(kind=tag, anchor=anchor)
    return Geometry(kind=tag)


def parse_path_data(d: str | None) -> list[PathSegment]:
    """解析 ``d`` 属性，返回带绝对终点的段列表。"""
    if not d:
        return []

    tokens = _tokenize_path(d)
    segments: list[PathSegment] = []
    cx = cy = 0.0
    subpath_start = (0.0, 0.0)
    command: str | None = None

    index = 0
    while index < len(tokens):
        token = tokens[index]
        if isinstance(token, str):
            command = token
            index += 1
        elif command is None:
            raise ValueError(f"路径数据以数字开头：{d[:40]!r}")
        # 隐式重复：M 之后的重复参数按 L 处理
        upper = command.upper()
        arity = _ARITY.get(upper)
        if arity is None:
            raise ValueError(f"未知路径命令 {command!r}")

        if arity == 0:  # Z / z
            segments.append(PathSegment(command, (), subpath_start, is_curve=False))
            cx, cy = subpath_start
            if index < len(tokens) and not isinstance(tokens[index], str):
                raise ValueError("闭合命令 Z 后不应跟参数")
            continue

        args = tokens[index : index + arity]
        if len(args) < arity or any(isinstance(a, str) for a in args):
            raise ValueError(f"路径命令 {command} 参数不足")
        index += arity
        values = tuple(float(a) for a in args)  # type: ignore[arg-type]
        relative = command.islower()

        match upper:
            case "H":
                nx, ny = (cx + values[0] if relative else values[0]), cy
            case "V":
                nx, ny = cx, (cy + values[0] if relative else values[0])
            case _:
                ex, ey = values[-2], values[-1]
                nx, ny = (cx + ex, cy + ey) if relative else (ex, ey)

        segments.append(
            PathSegment(command, values, (nx, ny), is_curve=command in CURVE_COMMANDS)
        )
        cx, cy = nx, ny
        if upper == "M":
            subpath_start = (nx, ny)
            # 后续重复参数降级为 L / l
            command = "l" if relative else "L"

    return segments


def flatten_segments(
    segments: list[PathSegment], segment_length: float = ENGINE_SEGMENT_LENGTH_PX
) -> list[tuple[float, float]]:
    """把段列表折线化成顶点序列（局部坐标）。见 :meth:`Geometry.flatten`。"""
    points: list[tuple[float, float]] = []
    current = (0.0, 0.0)
    #: 上一段的最后一个控制点，S/T 的"平滑"要靠它做反射
    last_ctrl: tuple[float, float] | None = None

    for seg in segments:
        upper = seg.command.upper()
        relative = seg.command.islower()
        absolute = _absolute_args(seg, current, relative)

        if upper == "M":
            points.append(seg.end)
            last_ctrl = None
        elif upper in ("L", "H", "V", "Z", "A"):

            points.append(seg.end)
            last_ctrl = None
        elif upper in ("C", "S", "Q", "T"):
            controls = _curve_controls(upper, absolute, current, last_ctrl, seg.end)
            points.extend(_sample_bezier(controls, segment_length))
            last_ctrl = controls[-2]
        else:  # pragma: no cover —— 解析阶段已挡掉未知命令
            points.append(seg.end)
            last_ctrl = None
        current = seg.end

    return points


def flatten_subpaths(
    segments: list[PathSegment],
    segment_length: float = ENGINE_SEGMENT_LENGTH_PX,
    *,
    sample_curves: bool = True,
) -> list[tuple[list[tuple[float, float]], bool]]:
    """按子路径分组折线化：**每个 ``M`` 起一条新折线**，返回 ``[(顶点, 是否闭合), ...]``。"""
    groups: list[tuple[list[tuple[float, float]], bool]] = []
    current_pts: list[tuple[float, float]] = []
    closed = False
    current = (0.0, 0.0)
    last_ctrl: tuple[float, float] | None = None

    def flush() -> None:
        nonlocal current_pts, closed
        if current_pts:
            groups.append((current_pts, closed))
        current_pts = []
        closed = False

    for seg in segments:
        upper = seg.command.upper()
        relative = seg.command.islower()
        absolute = _absolute_args(seg, current, relative)

        if upper == "M":
            flush()
            current_pts = [seg.end]
            last_ctrl = None
        elif upper == "Z":
            current_pts.append(seg.end)  # 回到子路径起点
            closed = True
            last_ctrl = None
        elif upper in ("L", "H", "V", "A"):
            current_pts.append(seg.end)
            last_ctrl = None
        elif upper in ("C", "S", "Q", "T") and sample_curves:
            controls = _curve_controls(upper, absolute, current, last_ctrl, seg.end)
            current_pts.extend(_sample_bezier(controls, segment_length))
            last_ctrl = controls[-2]
        else:
            current_pts.append(seg.end)
            last_ctrl = None
        current = seg.end
    flush()
    return groups


def _absolute_args(
    seg: PathSegment, current: tuple[float, float], relative: bool
) -> list[tuple[float, float]]:
    """把段参数按坐标对取出并转成绝对坐标（H/V/Z 无坐标对，返回空）。"""
    if seg.command.upper() in ("H", "V", "Z"):
        return []
    pairs = [(seg.args[i], seg.args[i + 1]) for i in range(0, len(seg.args) - 1, 2)]
    if not relative:
        return pairs
    return [(current[0] + x, current[1] + y) for x, y in pairs]


def _curve_controls(
    upper: str,
    absolute: list[tuple[float, float]],
    current: tuple[float, float],
    last_ctrl: tuple[float, float] | None,
    end: tuple[float, float],
) -> list[tuple[float, float]]:
    """统一成三次贝塞尔的 4 个控制点。"""
    if upper == "C":
        c1, c2 = absolute[0], absolute[1]
    elif upper == "S":
        c1 = _reflect(last_ctrl, current)
        c2 = absolute[0]
    else:  # Q / T —— 二次贝塞尔升阶为三次
        q = absolute[0] if upper == "Q" else _reflect(last_ctrl, current)
        c1 = (current[0] + 2 / 3 * (q[0] - current[0]), current[1] + 2 / 3 * (q[1] - current[1]))
        c2 = (end[0] + 2 / 3 * (q[0] - end[0]), end[1] + 2 / 3 * (q[1] - end[1]))
    return [current, c1, c2, end]


def _reflect(
    ctrl: tuple[float, float] | None, about: tuple[float, float]
) -> tuple[float, float]:
    """S/T 的平滑控制点 = 上一控制点关于当前点的镜像；无前控制点时取当前点。"""
    if ctrl is None:
        return about
    return (2 * about[0] - ctrl[0], 2 * about[1] - ctrl[1])


def _bezier_at(p: list[tuple[float, float]], t: float) -> tuple[float, float]:
    u = 1 - t
    a, b, c, d = u * u * u, 3 * u * u * t, 3 * u * t * t, t * t * t
    return (
        a * p[0][0] + b * p[1][0] + c * p[2][0] + d * p[3][0],
        a * p[0][1] + b * p[1][1] + c * p[2][1] + d * p[3][1],
    )


def _sample_bezier(
    controls: list[tuple[float, float]], segment_length: float
) -> list[tuple[float, float]]:
    """按弧长定段数、按参数 t 均匀取点，返回不含起点的顶点序列。"""
    dense = [_bezier_at(controls, i / 64) for i in range(65)]
    arc = sum(
        ((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.5
        for a, b in zip(dense, dense[1:])
    )
    count = max(1, round(arc / segment_length))
    return [_bezier_at(controls, i / count) for i in range(1, count + 1)]


def _tokenize_path(d: str) -> list[str | float]:
    tokens: list[str | float] = []
    pos = 0
    length = len(d)
    while pos < length:
        ch = d[pos]
        if ch in ", \t\r\n":
            pos += 1
            continue
        if _CMD_RE.match(ch):
            tokens.append(ch)
            pos += 1
            continue
        match = _NUM_RE.match(d, pos)
        if not match:
            raise ValueError(f"路径数据中的非法字符 {ch!r}（位置 {pos}）")
        tokens.append(float(match.group()))
        pos = match.end()
    return tokens
