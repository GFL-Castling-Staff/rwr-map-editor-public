from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Iterable, Literal

from rwrmap.core.commands import (
    EditPathNodes,
    MacroCommand,
    MoveObject,
    RotateObject,
    _to_local_delta,
)
from rwrmap.core.editing import EditSession
from rwrmap.core.objects_svg import MapObject

#: 可以整体拖拽的元素类型
EDITABLE_TAGS = frozenset({"rect", "image", "circle", "ellipse", "use"})


PATH_TAGS = frozenset({"path"})

#: 节点抓取半径（米）。视图会按缩放覆盖
NODE_GRAB_M = 2.0

#: 空间索引的格子边长（米）。和 2D 视图的绘制分块同一量级
GRID_CELL_M = 64.0


#: 不是有意设定的朝向，显示与吸附时都不该当真
HEADING_NOISE_DEG = 1.0

#: 按住 Ctrl 拖旋转手柄时的角度步长（度）
CTRL_ANGLE_STEP_DEG = 15.0

#: 旋转手柄伸出的长度：物件外接半径的多少倍，以及最短多少米
ROTATE_HANDLE_FACTOR = 1.8
ROTATE_HANDLE_MIN_M = 4.0

SelectMode = Literal["replace", "add", "toggle"]


def _snap_to(value: float, step: float) -> float:
    """就近取整到 ``step`` 的倍数，**正好一半时向上取**。

    不能用内置 ``round``：它是银行家舍入，105 吸到 10m 网格会得到 100 而不是 110，
    用户拖到两格正中间时的行为会显得随机。
    """
    return math.floor(value / step + 0.5) * step


@dataclass
class SnapSettings:


    grid_enabled: bool = True
    #: 网格间距（米）
    grid_m: float = 1.0
    angle_enabled: bool = True
    #: 角度步长（度）
    angle_deg: float = 15.0

    def snap_position(self, x: float, y: float) -> tuple[float, float]:
        if not self.grid_enabled or self.grid_m <= 0:
            return x, y
        return (_snap_to(x, self.grid_m), _snap_to(y, self.grid_m))

    def snap_angle(self, degrees: float) -> float:
        if not self.angle_enabled or self.angle_deg <= 0:
            return degrees
        return _snap_to(degrees, self.angle_deg)


def object_corners(obj: MapObject) -> list[tuple[float, float]]:
    """物件在世界坐标里的四角（已套用旋转）。

    非矩形（circle/use 等没有 width/height）退化成中心点周围的一个小方块，
    保证命中测试对它们也有面积。
    """
    from rwrmap.core.transform import svg_to_world

    geometry = obj.geometry
    if geometry.segments:
        # 路径：用节点连成的折线本身当"轮廓"。

        # 折线围出的面积近似为 0，正好让面积优先的拾取把细长的墙排在大矩形前面。
        return [svg_to_world(*obj.ctm.apply(px, py)) for px, py in geometry.points]
    width = geometry.width
    height = geometry.height
    if width is None or height is None:
        cx, cy = obj.world_center
        half = 1.0  # 米
        return [
            (cx - half, cy - half), (cx + half, cy - half),
            (cx + half, cy + half), (cx - half, cy + half),
        ]
    x, y = geometry.anchor
    local = [(x, y), (x + width, y), (x + width, y + height), (x, y + height)]
    return [svg_to_world(*obj.ctm.apply(px, py)) for px, py in local]


def _bounds(points: Iterable[tuple[float, float]]) -> tuple[float, float, float, float]:
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return min(xs), min(ys), max(xs), max(ys)


def _segment_distance(
    x: float, y: float, ax: float, ay: float, bx: float, by: float
) -> float:
    """点到线段的距离。"""
    dx, dy = bx - ax, by - ay
    length_sq = dx * dx + dy * dy
    if length_sq == 0:
        return math.hypot(x - ax, y - ay)
    t = max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / length_sq))
    return math.hypot(x - (ax + t * dx), y - (ay + t * dy))


def _polygon_distance(x: float, y: float, polygon: list[tuple[float, float]]) -> float:
    """点到多边形的距离；点在多边形内为 0。

    **不能拿包围盒距离凑合**：旋转 45° 的矩形，包围盒四角在多边形外但盒距为 0，
    容差设成 0 时也会命中——多边形精度的判定就白做了。
    """
    if _point_in_polygon(x, y, polygon):
        return 0.0
    count = len(polygon)
    return min(
        _segment_distance(x, y, *polygon[i], *polygon[(i + 1) % count])
        for i in range(count)
    )


def _polygon_area(polygon: list[tuple[float, float]]) -> float:
    """多边形面积（鞋带公式，取绝对值）。"""
    total = 0.0
    count = len(polygon)
    for index in range(count):
        x1, y1 = polygon[index]
        x2, y2 = polygon[(index + 1) % count]
        total += x1 * y2 - x2 * y1
    return abs(total) / 2.0


def _polyline_hits_rect(
    points: list[tuple[float, float]], left: float, top: float, right: float, bottom: float
) -> bool:
    """折线是否与矩形相交（任一顶点在框内，或任一线段穿过框边）。"""
    for x, y in points:
        if left <= x <= right and top <= y <= bottom:
            return True
    edges = [
        (left, top, right, top), (right, top, right, bottom),
        (right, bottom, left, bottom), (left, bottom, left, top),
    ]
    for (ax, ay), (bx, by) in zip(points, points[1:]):
        for ex0, ey0, ex1, ey1 in edges:
            if _segments_cross(ax, ay, bx, by, ex0, ey0, ex1, ey1):
                return True
    return False


def _segments_cross(
    ax: float, ay: float, bx: float, by: float,
    cx: float, cy: float, dx: float, dy: float,
) -> bool:
    """两条线段是否相交（含端点接触）。"""
    def side(px, py, qx, qy, rx, ry):
        return (qx - px) * (ry - py) - (qy - py) * (rx - px)

    d1 = side(cx, cy, dx, dy, ax, ay)
    d2 = side(cx, cy, dx, dy, bx, by)
    d3 = side(ax, ay, bx, by, cx, cy)
    d4 = side(ax, ay, bx, by, dx, dy)
    if ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0)):
        return True
    return False


def _point_in_polygon(x: float, y: float, polygon: list[tuple[float, float]]) -> bool:
    """射线法。旋转过的矩形必须按多边形判，按包围盒判会点到角外的空白。"""
    inside = False
    count = len(polygon)
    for index in range(count):
        x1, y1 = polygon[index]
        x2, y2 = polygon[(index + 1) % count]
        if (y1 > y) != (y2 > y):
            crossing = x1 + (y - y1) / (y2 - y1) * (x2 - x1)
            if crossing > x:
                inside = not inside
    return inside


@dataclass
class EditController:
    """选中 / 拖拽 / 旋转的状态机。所有坐标都是**世界坐标（米）**。"""

    session: EditSession
    snap: SnapSettings = field(default_factory=SnapSettings)

    #: 可选中的物件 id 集合；``None`` 表示不限制。
    #:
    #: **必须跟着视图的模式与图层开关走**。不限制的话会点中当前模式根本不渲染的

    #: 的基地矩形，它盖住大半张图又完全不显示，表现成"怎么点都点不中东西"。
    selectable_ids: set[str] | None = None

    _selection: set[str] = field(default_factory=set, repr=False)
    _index: dict[tuple[int, int], list[str]] | None = field(default=None, repr=False)
    #: 物件 id → 文件里的顺序。**必须缓存**：每次命中测试都重建 16688 条的字典，

    _order: dict[str, int] | None = field(default=None, repr=False)
    _drag_origin: tuple[float, float] | None = field(default=None, repr=False)
    _drag_offset: tuple[float, float] = field(default=(0.0, 0.0), repr=False)
    _rotate_center: tuple[float, float] | None = field(default=None, repr=False)
    _rotate_start: float = field(default=0.0, repr=False)
    _rotate_heading: float = field(default=0.0, repr=False)
    #: 拖拽旋转时的预览朝向（度）；不在旋转中时为 None。视图拿它画预览
    preview_heading: float | None = field(default=None, repr=False)
    #: 旋转手柄伸出多少米。视图按"屏幕固定像素"换算后写进来；
    #: 为 None 时退回"按物件大小"的算法（无头调用时用）
    handle_reach_m: float | None = field(default=None, repr=False)
    _selection_listeners: list = field(default_factory=list, repr=False)

    def __post_init__(self) -> None:

        self.session.subscribe(self._on_change)

    def _on_change(self, change) -> None:
        if change.added or change.removed:
            self.invalidate_index()
            before = set(self._selection)
            self._selection -= set(change.removed)
            if self._selection != before:
                self._emit_selection()

    # -- 空间索引 ---------------------------------------------------------

    def _editable(self) -> list[MapObject]:
        allowed = self.selectable_ids
        return [
            obj
            for obj in self.session.objects.objects
            if (obj.tag in EDITABLE_TAGS or obj.tag in PATH_TAGS)
            and obj.id
            and (allowed is None or obj.id in allowed)
        ]

    def _ensure_index(self) -> dict[tuple[int, int], list[str]]:

        if self._index is not None:
            return self._index
        index: dict[tuple[int, int], list[str]] = {}
        for obj in self._editable():
            x0, y0, x1, y1 = _bounds(object_corners(obj))
            for cx in range(int(x0 // GRID_CELL_M), int(x1 // GRID_CELL_M) + 1):
                for cy in range(int(y0 // GRID_CELL_M), int(y1 // GRID_CELL_M) + 1):
                    index.setdefault((cx, cy), []).append(obj.id)
        self._index = index
        self._order = {
            obj.id: i for i, obj in enumerate(self.session.objects.objects) if obj.id
        }
        return index

    def set_selectable(self, ids: Iterable[str] | None) -> None:
        """限定可选中的范围（视图切模式或开关图层后调用）。"""
        self.selectable_ids = None if ids is None else set(ids)
        before = set(self._selection)
        self._selection &= self.selectable_ids or self._selection
        self.invalidate_index()
        if self._selection != before:
            self._emit_selection()

    def invalidate_index(self) -> None:
        """物件几何变了以后调用（移动/旋转后视图会自己重建）。"""
        self._index = None
        self._order = None
        self._attach_boxes = None

    #: 梯子放置的吸附提示半径（米）。与校验规则 ladder_unattached 同值同候选集。
    LADDER_SNAP_RADIUS_M = 8.0

    def _attachable_boxes(self):

        if getattr(self, "_attach_boxes", None) is not None:
            return self._attach_boxes
        from rwrmap.core.rules import _build_ladder_candidates

        self._attach_boxes = _build_ladder_candidates(self.session.objects)
        return self._attach_boxes

    def ladder_snap_preview(self, world_x: float, world_y: float):
        """放置梯子时预测吸附：返回 ``(最近可吸附边上的点, 距离, 是否够近)``；无候选返回 None。

        候选集与校验规则一致（全图层形状）。rect/点候选取 bbox 上最近点；path 候选取折线
        上最近点，避免整图环形 path 的 bbox 角点给出误导性的吸附点。
        """
        from rwrmap.core.rules import _box_dist

        def closest_on_seg(px, py, ax, ay, bx, by):
            dx, dy = bx - ax, by - ay
            seg2 = dx * dx + dy * dy
            if seg2 == 0.0:
                return (ax, ay)
            t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / seg2))
            return (ax + t * dx, ay + t * dy)

        best = None
        for bbox, poly in self._attachable_boxes():
            if poly is None:
                cx = min(max(world_x, bbox[0]), bbox[2])
                cy = min(max(world_y, bbox[1]), bbox[3])
                d = math.hypot(world_x - cx, world_y - cy)
                pt = (cx, cy)
            else:
                # bbox 粗筛：bbox 距离已比当前最优远则跳过（bbox 距离 ≤ 真实距离）
                if best is not None and _box_dist(world_x, world_y, bbox) >= best[1]:
                    continue
                pt, d = None, None
                for i in range(len(poly) - 1):
                    qx, qy = closest_on_seg(world_x, world_y, *poly[i], *poly[i + 1])
                    dd = math.hypot(world_x - qx, world_y - qy)
                    if d is None or dd < d:
                        pt, d = (qx, qy), dd
                if pt is None:
                    continue
            if best is None or d < best[1]:
                best = (pt, d)
        if best is None:
            return None
        (px, py), dist = best
        return ((px, py), dist, dist <= self.LADDER_SNAP_RADIUS_M)

    def _candidates(self, x0: float, y0: float, x1: float, y1: float) -> list[str]:
        index = self._ensure_index()
        found: list[str] = []
        seen: set[str] = set()
        for cx in range(int(x0 // GRID_CELL_M), int(x1 // GRID_CELL_M) + 1):
            for cy in range(int(y0 // GRID_CELL_M), int(y1 // GRID_CELL_M) + 1):
                for object_id in index.get((cx, cy), ()):
                    if object_id not in seen:
                        seen.add(object_id)
                        found.append(object_id)
        return found

    # -- 命中测试 ---------------------------------------------------------

    def hit_test(self, x: float, y: float, tolerance_m: float = 0.0) -> str | None:
        """点选：返回光标下**最小**的物件 id，同样大小时取文件里靠后的（画在上面）。"""
        best: str | None = None
        best_key: tuple[int, float, int] | None = None
        self._ensure_index()
        order = self._order or {}
        pad = max(tolerance_m, 0.0)
        for object_id in self._candidates(x - pad, y - pad, x + pad, y + pad):
            obj = self.session.objects.object_by_id(object_id)
            if obj is None:
                continue
            corners = object_corners(obj)
            distance = _polygon_distance(x, y, corners)
            if distance > pad:
                continue
            # **面积在前、距离在后**。反过来（"真正点中的优先"）会让 9670m² 的基地

            key = (_polygon_area(corners), distance, -order.get(object_id, 0))
            if best_key is None or key < best_key:
                best, best_key = object_id, key
        return best

    def objects_in_rect(
        self, x0: float, y0: float, x1: float, y1: float, *, contained: bool = False
    ) -> list[str]:
        """框选。``contained=True`` 时要求完全落在框内，否则相交即选中。"""
        left, right = min(x0, x1), max(x0, x1)
        top, bottom = min(y0, y1), max(y0, y1)
        picked: list[str] = []
        for object_id in self._candidates(left, top, right, bottom):
            obj = self.session.objects.object_by_id(object_id)
            if obj is None:
                continue
            corners = object_corners(obj)
            bx0, by0, bx1, by1 = _bounds(corners)
            if contained:
                ok = left <= bx0 and bx1 <= right and top <= by0 and by1 <= bottom
            elif obj.tag in PATH_TAGS:
                # **墙/路径按真几何判**。包围盒判会把远处的斜墙也框进来：一堵
                # 从 (620,515) 到 (655,481) 的斜墙，包围盒是 35×34m 的整块，框空地

                ok = _polyline_hits_rect(corners, left, top, right, bottom)
            else:
                ok = not (bx1 < left or bx0 > right or by1 < top or by0 > bottom)
            if ok:
                picked.append(object_id)
        return picked


    def _subpaths(self, object_id: str):
        from rwrmap.core.path_edit import absolute_segments, to_subpaths

        obj = self.session.objects.object_by_id(object_id)
        return to_subpaths(absolute_segments(obj.geometry.segments))

    def _apply_subpaths(self, object_id: str, subpaths, title: str) -> None:
        self.session.execute(EditPathNodes(object_id, subpaths, title))
        self.invalidate_index()

    def _to_world(self, object_id: str, point):
        from rwrmap.core.transform import svg_to_world

        obj = self.session.objects.object_by_id(object_id)
        return svg_to_world(*obj.ctm.apply(*point))

    def path_nodes(self, object_id: str) -> list:
        """选中路径的锚点：``(节点引用, (x, y) 世界, 是否曲线端)``。"""
        from rwrmap.core.path_edit import nodes_from_subpaths

        obj = self.session.objects.object_by_id(object_id)
        if obj is None or obj.tag not in PATH_TAGS or obj.terrain_nodes_readonly:
            return []
        return [
            (node.ref, self._to_world(object_id, node.anchor), node.curved)
            for node in nodes_from_subpaths(self._subpaths(object_id))
        ]

    def path_handles(self, object_id: str) -> list:
        """曲线手柄：``(手柄引用, (x, y) 世界)``。手柄引用是 (子, 点, 'in'/'out')。"""
        from rwrmap.core.path_edit import handles

        obj = self.session.objects.object_by_id(object_id)
        if obj is None or obj.tag not in PATH_TAGS or obj.terrain_nodes_readonly:
            return []
        return [
            (ref, self._to_world(object_id, point))
            for ref, point in handles(self._subpaths(object_id))
        ]

    def anchor_of_handle(self, object_id: str, handle_ref):
        """手柄连到的锚点引用（视图画连线用）。"""
        si, pi, _side = handle_ref
        return (si, pi)

    def hit_node(self, x: float, y: float, tolerance_m: float = NODE_GRAB_M):
        """光标下的锚点 ``(物件 id, 节点引用)``。只在选中的路径里找。"""
        best, best_distance = None, tolerance_m
        for object_id in self._selection:
            for ref, (nx, ny), _curved in self.path_nodes(object_id):
                distance = math.hypot(nx - x, ny - y)
                if distance <= best_distance:
                    best, best_distance = (object_id, ref), distance
        return best

    def hit_handle(self, x: float, y: float, tolerance_m: float = NODE_GRAB_M):
        """光标下的手柄 ``(物件 id, 手柄引用)``。"""
        best, best_distance = None, tolerance_m
        for object_id in self._selection:
            for ref, (hx, hy) in self.path_handles(object_id):
                distance = math.hypot(hx - x, hy - y)
                if distance <= best_distance:
                    best, best_distance = (object_id, ref), distance
        return best

    def hit_segment(self, x: float, y: float, tolerance_m: float = NODE_GRAB_M):
        """光标最近的那一段 ``(物件 id, 节点引用, t)``——在段身插点落到点的地方。"""
        from rwrmap.core.path_edit import _point_on_segment

        best, best_distance = None, tolerance_m
        for object_id in self._selection:
            subpaths = self._subpaths(object_id)
            for si, subpath in enumerate(subpaths):
                for pi in range(1, len(subpath.points)):
                    a, b = subpath.points[pi - 1], subpath.points[pi]
                    for i in range(17):
                        t = i / 16
                        wx, wy = self._to_world(object_id, _point_on_segment(a, b, t))
                        distance = math.hypot(wx - x, wy - y)
                        if distance <= best_distance:
                            best, best_distance = (object_id, (si, pi), t), distance
        return best

    def move_path_node(self, object_id: str, ref, dx_m: float, dy_m: float) -> None:

        from rwrmap.core.path_edit import move_node

        obj = self.session.objects.object_by_id(object_id)
        if self.snap.grid_enabled:
            world = next((p for r, p, _ in self.path_nodes(object_id) if r == ref), None)
            if world is not None:
                sx, sy = self.snap.snap_position(world[0] + dx_m, world[1] + dy_m)
                dx_m, dy_m = sx - world[0], sy - world[1]
        dx, dy = _to_local_delta(obj, dx_m, dy_m)
        self._apply_subpaths(
            object_id, move_node(self._subpaths(object_id), ref, dx, dy), "移动节点"
        )

    def move_path_handle(self, object_id, handle_ref, dx_m, dy_m) -> None:
        """拖一根贝塞尔手柄（只改弧度，锚点不动）。"""
        from rwrmap.core.path_edit import move_handle

        obj = self.session.objects.object_by_id(object_id)
        dx, dy = _to_local_delta(obj, dx_m, dy_m)
        self._apply_subpaths(
            object_id, move_handle(self._subpaths(object_id), handle_ref, dx, dy),
            "调整曲线",
        )


    def palette(self) -> list:
        """本图可放置的物件样品清单（物件面板的数据来源）。"""
        from rwrmap.core.placement import collect_palette

        return collect_palette(self.session.objects)

    def create_mesh_template(self, name: str, mesh_name: str) -> str:

        from rwrmap.core.mesh_templates import create_mesh_template

        return create_mesh_template(self.session, name, mesh_name)

    def place_object(
        self, item, world_x: float, world_y: float, *, after_object_id: str
    ) -> str:
        """把面板里的一个样品放到世界坐标 (world_x, world_y)，返回新 id。"""
        from rwrmap.core.commands import InsertObject
        from rwrmap.core.placement import placement_xml, unique_id
        from rwrmap.core.transform import world_to_svg

        objects = self.session.objects
        reference = objects.object_by_id(after_object_id)
        if reference is None or reference.layer is None:
            raise ValueError(f"参照元素 {after_object_id} 不存在或不在图层里")

        cx, cy = reference.layer.ctm.inverse().apply(*world_to_svg(world_x, world_y))
        w, h = item.size
        new_id = unique_id(objects, item.kind)
        xml = placement_xml(item, new_id, cx - w / 2, cy - h / 2)
        self.session.execute(InsertObject(after_object_id, xml, new_id))
        self.invalidate_index()
        return new_id


    def terrain_layers(self) -> list:
        """本图的地形材质层（按 index 升序，带承载物件 id）。"""
        from rwrmap.core.terrain_materials import terrain_layers

        return terrain_layers(self.session.objects)

    def materials_entries(self) -> list:
        """materials 层里除地形层外的定义（只读浏览器用；问题 A：v1 只读）。"""
        from rwrmap.core.terrain_materials import materials_entries

        return materials_entries(self.session.objects)

    def set_terrain_layer(
        self, object_id: str, *, index=None, texture=None, alpha=None
    ) -> None:
        """改一层的 index / texture / alpha。``alpha=""`` 表示清掉 alpha（变基底层）。"""
        from rwrmap.core.commands import (
            MacroCommand,
            RemoveDescEntry,
            SetDescEntry,
        )

        cmds: list = []
        if index is not None:
            cmds.append(SetDescEntry(object_id, "index", str(int(index))))
        if texture is not None:
            cmds.append(SetDescEntry(object_id, "texture", texture))
        if alpha is not None:
            cmds.append(
                RemoveDescEntry(object_id, "alpha")
                if alpha == ""
                else SetDescEntry(object_id, "alpha", alpha)
            )
        if not cmds:
            return
        self.session.execute(
            cmds[0] if len(cmds) == 1 else MacroCommand(cmds, "改地形层")
        )

    def remove_terrain_layer(self, object_id: str) -> None:
        from rwrmap.core.commands import RemoveObject

        self.session.execute(RemoveObject(object_id))
        self.invalidate_index()

    def add_terrain_layer(self, index: int, texture: str, alpha: str | None = None) -> str:
        """新增一层。参照一条现有地形层插入（空 materials 从零建层留待后续）。返回新 id。"""
        from rwrmap.core.commands import InsertObject
        from rwrmap.core.terrain_edit import (
            build_terrain_layer_xml,
            unique_terrain_id,
        )

        objects = self.session.objects
        reference = self._terrain_layer_reference()
        if reference is None:
            raise ValueError("图里没有现成的地形层可作参照，暂不支持从零建层")
        new_id = unique_terrain_id(objects)
        xml = build_terrain_layer_xml(new_id, index, texture, alpha, reference)
        self.session.execute(InsertObject(reference.id, xml, new_id))
        self.invalidate_index()
        return new_id

    def _terrain_layer_reference(self):
        """挑一个原有的地形层物件当插入参照（同层、有 span）。"""
        from rwrmap.core.terrain_edit import TERRAIN_LAYER_LABEL

        objects = self.session.objects
        for obj in objects.objects:
            if (
                obj.label == TERRAIN_LAYER_LABEL
                and obj.id is not None
                and objects.document.has_span(obj.element)
            ):
                return obj
        return None

    def place_at(self, item, world_x: float, world_y: float, *, mode=None) -> str:
        """UI 拖放入口：自动挑一个**同类、原有、在画布内**的物件当参照/图层，放下 item。

        参照永远是原有元素（不是刚插入的），所以连续放多个也不会撞上 InsertObject
        "不能插在新元素后"的限制——批量放置自然成立。
        """
        from rwrmap.core.mesh_templates import is_mesh_template, place_template

        source = self.session.objects.object_by_id(item.source_id)
        if source is not None and is_mesh_template(source):
            return place_template(self.session, item, world_x, world_y, mode)
        ref = self._placement_reference(item.kind, mode)
        if ref is None:
            raise ValueError(f"图里没有可作参照的 {item.kind} 原有物件，无法放置")
        return self.place_object(item, world_x, world_y, after_object_id=ref)

    def _placement_reference(self, kind: str, mode) -> str | None:
        """挑放置参照：同类 > 任意；优先与当前模式一致的图层；必须是原有、非 materials。"""
        from rwrmap.core.bake import is_bake_only_layer
        from rwrmap.core.placement import classify_object
        from rwrmap.core.render_model import split_mode

        objects = self.session.objects
        doc = objects.document

        def usable(obj) -> bool:
            # 必须是原有、在画布内的**游戏物件层**——materials 是样品架、
            # alpha_*/map_view_*/height 等是烘焙专用层，放进去引擎不当物件
            return (
                obj.id is not None
                and obj.layer is not None
                and obj.layer.path
                and obj.layer.path[-1] != "materials"
                and not is_bake_only_layer(obj.layer.path[0])
                and not obj.is_template_definition
                and doc.has_span(obj.element)
            )

        def obj_mode(obj):
            return split_mode(obj.layer.path[0])[1] if obj.layer.path else None

        same_kind = [o for o in objects.objects if usable(o) and classify_object(o) == kind]
        # 优先：同类 + 模式匹配（当前模式或通用）
        for obj in same_kind:
            if mode is None or obj_mode(obj) in (None, mode):
                return obj.id
        if same_kind:
            return same_kind[0].id
        # 同类找不到，退而求其次：任意可用物件（至少能落进一个游戏层）
        for obj in objects.objects:
            if usable(obj):
                return obj.id
        return None

    def insert_path_node(self, object_id, ref, t: float = 0.5) -> None:
        """沿当前段插一个锚点（曲线用 de Casteljau，形状不变）。"""
        from rwrmap.core.path_edit import insert_on_segment

        self._apply_subpaths(
            object_id, insert_on_segment(self._subpaths(object_id), ref, t), "插入节点"
        )

    def append_path_node(self, object_id, si, world_xy, *, at_start=False) -> None:
        """在子路径末端接一个新锚点（在曲线外添加节点）。"""
        from rwrmap.core.path_edit import append_node
        from rwrmap.core.transform import world_to_svg

        obj = self.session.objects.object_by_id(object_id)
        local = obj.ctm.inverse().apply(*world_to_svg(*world_xy))
        self._apply_subpaths(
            object_id,
            append_node(self._subpaths(object_id), si, local, at_start=at_start),
            "新增节点",
        )

    def remove_path_node(self, object_id, ref) -> None:
        from rwrmap.core.path_edit import remove_node

        self._apply_subpaths(
            object_id, remove_node(self._subpaths(object_id), ref), "删除节点"
        )

    def set_path_segment_curved(self, object_id, ref, curved: bool) -> None:
        from rwrmap.core.path_edit import set_segment_curved

        self._apply_subpaths(
            object_id, set_segment_curved(self._subpaths(object_id), ref, curved),
            "转曲线" if curved else "拉直",
        )

    def set_path_node_smooth(self, object_id, ref, smooth: bool) -> None:
        from rwrmap.core.path_edit import set_node_smooth

        self._apply_subpaths(
            object_id, set_node_smooth(self._subpaths(object_id), ref, smooth),
            "平滑" if smooth else "尖角",
        )

    def straighten_path_segment(self, object_id, ref) -> None:
        """兼容旧名：拉直走到 ref 的那一段。"""
        self.set_path_segment_curved(object_id, ref, False)

    def overshooting_path_segments(self, object_id: str) -> list:
        """选中路径里绕了一大圈（尖刺/折返/平行墙）的段的锚点引用。"""
        from rwrmap.core.path_edit import overshooting_segments

        obj = self.session.objects.object_by_id(object_id)
        if obj is None or obj.tag not in PATH_TAGS:
            return []
        return overshooting_segments(self._subpaths(object_id))

    def segment_preview(self, object_id: str) -> dict:

        obj = self.session.objects.object_by_id(object_id)
        if obj is None or obj.tag not in PATH_TAGS:
            return {}
        count = obj.geometry.engine_segment_count
        return {
            "segments": count,
            "separators": count + 1,
            "has_curves": obj.geometry.has_curves,
        }

    # -- 选择 -------------------------------------------------------------

    def subscribe_selection(self, listener) -> None:
        """订阅选择变化。"""
        self._selection_listeners.append(listener)

    def _emit_selection(self) -> None:
        for listener in list(self._selection_listeners):
            listener(self.selection)

    @property
    def selection(self) -> frozenset[str]:
        return frozenset(self._selection)

    def select(self, ids: Iterable[str], mode: SelectMode = "replace") -> frozenset[str]:
        incoming = {i for i in ids if i}
        if mode == "replace":
            self._selection = set(incoming)
        elif mode == "add":
            self._selection |= incoming
        elif mode == "toggle":
            self._selection ^= incoming
        else:
            raise ValueError(f"未知的选择模式 {mode}")
        self._emit_selection()
        return self.selection

    def clear_selection(self) -> None:
        if self._selection:
            self._selection.clear()
            self._emit_selection()

    def select_at(self, x: float, y: float, mode: SelectMode = "replace") -> frozenset[str]:
        """点选的便捷入口。点到空白时 replace 模式会清空选择。"""
        hit = self.hit_test(x, y)
        if hit is None:
            if mode == "replace":
                self.clear_selection()
            return self.selection
        return self.select([hit], mode)

    # -- 拖拽 -------------------------------------------------------------

    def rotate_handle(self, object_id: str | None = None) -> tuple[float, float] | None:
        """旋转手柄的世界坐标：从物件中心沿当前朝向伸出去一段。"""
        target = object_id
        if target is None:
            reference = self._reference_object()
            target = reference.id if reference is not None else None
        if target is None:
            return None
        obj = self.session.objects.object_by_id(target)
        if obj is None:
            return None
        cx, cy = obj.world_center
        if self.handle_reach_m is not None:
            # 屏幕上定长：缩放怎么变，手柄看起来都一样长（用户要求）
            reach = self.handle_reach_m
        else:
            radius = max(
                max(math.hypot(px - cx, py - cy) for px, py in object_corners(obj)),
                ROTATE_HANDLE_MIN_M / ROTATE_HANDLE_FACTOR,
            )
            reach = radius * ROTATE_HANDLE_FACTOR
        return _offset_along_heading(
            (cx, cy), effective_heading(obj) or 0.0, reach
        )

    @property
    def dragging(self) -> bool:
        return self._drag_origin is not None

    @property
    def drag_offset(self) -> tuple[float, float]:
        """当前拖拽的累计位移（米，已吸附）。视图拿它画预览。"""
        return self._drag_offset

    def begin_drag(self, x: float, y: float) -> None:
        if not self._selection:
            raise ValueError("没有选中任何物件")
        self._drag_origin = (x, y)
        self._drag_offset = (0.0, 0.0)

    def update_drag(self, x: float, y: float) -> tuple[float, float]:
        """更新拖拽位移。**不碰文档**，只算偏移。"""
        if self._drag_origin is None:
            raise ValueError("没有正在进行的拖拽")
        ox, oy = self._drag_origin
        dx, dy = x - ox, y - oy
        if self.snap.grid_enabled:
            # 吸的是**参照物件的落点**，不是位移量——否则物件永远对不齐网格
            reference = self._reference_object()
            if reference is not None:
                cx, cy = reference.world_center
                sx, sy = self.snap.snap_position(cx + dx, cy + dy)
                dx, dy = sx - cx, sy - cy
        self._drag_offset = (dx, dy)
        return self._drag_offset

    def commit_drag(self) -> tuple[float, float]:
        """提交拖拽：**一次拖拽只产生一步撤销**。"""
        if self._drag_origin is None:
            raise ValueError("没有正在进行的拖拽")
        dx, dy = self._drag_offset
        self._drag_origin = None
        self._drag_offset = (0.0, 0.0)
        if dx or dy:
            self.move_selection(dx, dy)
        return (dx, dy)

    def cancel_drag(self) -> None:
        self._drag_origin = None
        self._drag_offset = (0.0, 0.0)

    def _reference_object(self) -> MapObject | None:
        """多选时以哪一个为吸附基准：取选择集里文件顺序最靠前的那个，
        这样同一批选择的基准是稳定的（用 set 的任意顺序会让吸附结果时好时坏）。"""
        for obj in self.session.objects.objects:
            if obj.id in self._selection:
                return obj
        return None

    # -- 移动 / 微调 -------------------------------------------------------

    def move_selection(self, dx_m: float, dy_m: float) -> None:
        """移动选中的物件。多选合成一条宏命令 ⇒ 一步撤销。"""
        if not self._selection or (not dx_m and not dy_m):
            return
        ordered = [
            obj.id for obj in self.session.objects.objects if obj.id in self._selection
        ]
        commands = [MoveObject(object_id, dx_m, dy_m) for object_id in ordered]
        self.session.execute(
            commands[0] if len(commands) == 1 else MacroCommand(commands, "移动物件")
        )
        self.invalidate_index()

    def nudge(self, dx_m: float, dy_m: float) -> None:
        """方向键微调。默认步长交给调用方，通常是一格网格。"""
        self.move_selection(dx_m, dy_m)

    # -- 旋转 -------------------------------------------------------------

    def set_heading(self, degrees: float) -> None:

        if not self._selection:
            return
        degrees = self.snap.snap_angle(degrees)
        ordered = [
            obj.id for obj in self.session.objects.objects if obj.id in self._selection
        ]
        commands = [RotateObject(object_id, degrees) for object_id in ordered]
        self.session.execute(
            commands[0] if len(commands) == 1 else MacroCommand(commands, "旋转物件")
        )
        self.invalidate_index()

    def rotate_selection(self, delta_deg: float) -> None:
        """在各自**当前朝向**的基础上转 ``delta_deg`` 度（键盘旋转用）。

        与 :meth:`set_heading` 的区别是每个物件各转各的，多选时不会被拉成同一个角度。
        """
        if not self._selection or not delta_deg:
            return
        commands = [
            RotateObject(obj.id, self.snap.snap_angle(obj.heading + delta_deg))
            for obj in self.session.objects.objects
            if obj.id in self._selection
        ]
        if not commands:
            return
        self.session.execute(
            commands[0] if len(commands) == 1 else MacroCommand(commands, "旋转物件")
        )
        self.invalidate_index()

    # -- 删除 -------------------------------------------------------------

    def delete_selection(self) -> list[str]:
        """删除选中的物件，返回真正删掉的 id。多选合成一条宏命令 ⇒ 一步撤销。

        选择集不用在这里清——``EditSession`` 的变更通知里已经按 ``removed`` 摘掉了。
        """
        from rwrmap.core.commands import RemoveObject

        ordered = [
            obj.id for obj in self.session.objects.objects if obj.id in self._selection
        ]
        if not ordered:
            return []
        commands = [RemoveObject(object_id) for object_id in ordered]
        self.session.execute(
            commands[0] if len(commands) == 1 else MacroCommand(commands, "删除物件")
        )
        self.invalidate_index()
        return ordered

    def begin_rotate(self, x: float, y: float) -> None:
        """开始拖拽旋转。以选择集的参照物件中心为轴。"""
        reference = self._reference_object()
        if reference is None:
            raise ValueError("没有选中任何物件")
        self._rotate_center = reference.world_center
        self._rotate_start = self._angle_at(x, y)
        self._rotate_heading = effective_heading(reference) or 0.0
        self.preview_heading = self._rotate_heading

    def update_rotate(self, x: float, y: float, *, force_snap: bool = False) -> float:
        """返回预览朝向（度，已吸附）。同样不碰文档。

        ``force_snap``：按住 Ctrl 时强制按 15 度一档，不管吸附开关开着没有。
        """
        if self._rotate_center is None:
            raise ValueError("没有正在进行的旋转")
        delta = self._angle_at(x, y) - self._rotate_start
        heading = self._rotate_heading + delta
        heading = (
            _snap_to(heading, CTRL_ANGLE_STEP_DEG)
            if force_snap
            else self.snap.snap_angle(heading)
        )
        # 记下来供视图画实时预览——和拖拽的 drag_offset 是一回事
        self.preview_heading = heading
        return heading

    def commit_rotate(self, x: float, y: float, *, force_snap: bool = False) -> float:
        heading = self.update_rotate(x, y, force_snap=force_snap)
        self._rotate_center = None
        self.preview_heading = None
        # 上面已经吸过一次了，别让 set_heading 按另一档再吸一次
        snap_before = self.snap.angle_enabled
        self.snap.angle_enabled = False
        try:
            self.set_heading(heading)
        finally:
            self.snap.angle_enabled = snap_before
        return heading

    def cancel_rotate(self) -> None:
        self._rotate_center = None
        self.preview_heading = None

    def _angle_at(self, x: float, y: float) -> float:

        cx, cy = self._rotate_center or (0.0, 0.0)
        return math.degrees(math.atan2(-(x - cx), y - cy))


def heading_vector(heading_deg: float) -> tuple[float, float]:
    """朝向角 → 世界方向向量。

    0° = 南 (+y)，顺时针为正，于是 90° = 西 (−x)：``(−sin h, cos h)``。
    和 3D 那边的 :func:`rwrmap.core.scene3d.scene_yaw_for_heading` 用的是同一套。
    """
    radians = math.radians(heading_deg)
    return (-math.sin(radians), math.cos(radians))


def _offset_along_heading(
    center: tuple[float, float], heading_deg: float, distance: float
) -> tuple[float, float]:
    dx, dy = heading_vector(heading_deg)
    return (center[0] + dx * distance, center[1] + dy * distance)


def effective_heading(obj: MapObject) -> float | None:
    """物件的"有意设定的"朝向；噪声级旋转返回 None。"""
    heading = obj.heading
    normalized = (heading + 180.0) % 360.0 - 180.0
    if abs(normalized) < HEADING_NOISE_DEG:
        return None
    return heading


__all__ = [
    "EDITABLE_TAGS",
    "EditController",
    "SnapSettings",
    "effective_heading",
    "object_corners",
]
