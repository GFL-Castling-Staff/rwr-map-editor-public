from __future__ import annotations

import math
from dataclasses import dataclass, field

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QGraphicsItem

from rwrmap.core.edit_controller import EditController, object_corners
from rwrmap.ui.scene import SCENE_SCALE

#: 选中框的颜色（亮青，压在任何地形色上都看得见）
SELECT_COLOR = QColor(60, 230, 255)
#: 拖拽预览的颜色（半透明白）
PREVIEW_COLOR = QColor(255, 255, 255, 140)
#: 框选矩形
RUBBER_COLOR = QColor(60, 230, 255, 60)

#: 选中/预览层的 z 值：压在所有物件之上
OVERLAY_Z = 1000.0

#: 拖动多少像素以内算"点击"而不是"拖拽"
CLICK_SLOP_PX = 3.0

#: 旋转手柄的抓取半径（米）。视图会按当前缩放覆盖它
HANDLE_GRAB_M = 3.0
#: 手柄圆点的屏幕半径（像素）
HANDLE_RADIUS_PX = 5.0

#: 路径节点的屏幕半径（像素）与抓取半径（米，视图按缩放覆盖）
NODE_RADIUS_PX = 5.0
NODE_GRAB_M = 2.0

#: 曲线段上的节点用另一种颜色，一眼看出哪几段会被引擎切成一堆折线
CURVE_NODE_COLOR = QColor(255, 190, 80)

#: 绕了一大圈（尖刺/折返/平行墙）的段——画红，一眼看出哪段有问题
OVERSHOOT_COLOR = QColor(255, 70, 70)


def _distance(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def world_to_scene(x: float, y: float) -> QPointF:
    return QPointF(x * SCENE_SCALE, y * SCENE_SCALE)


def scene_to_world(point: QPointF) -> tuple[float, float]:
    return (point.x() / SCENE_SCALE, point.y() / SCENE_SCALE)


class SelectionOverlay(QGraphicsItem):
    """画选中轮廓、拖拽预览与框选矩形。"""

    def __init__(self, controller: EditController) -> None:
        super().__init__()
        self.setZValue(OVERLAY_Z)
        self._controller = controller
        self._rubber: QRectF | None = None
        self._bounds = QRectF(0, 0, 2048 * SCENE_SCALE / 2, 2048 * SCENE_SCALE / 2)

    def set_bounds(self, rect: QRectF) -> None:
        self.prepareGeometryChange()
        self._bounds = rect

    def boundingRect(self) -> QRectF:  # noqa: N802 —— Qt 虚函数
        return self._bounds

    def set_rubber_band(self, rect: QRectF | None) -> None:
        self._rubber = rect
        self.update()

    def _paint_rotate_preview(self, painter: QPainter, obj, heading: float) -> None:
        """拖手柄时实时画出转到那个角度的样子。

        和拖拽的虚线预览同一套思路：**过程中不改文档**，只把预览画出来。
        """
        import math

        from rwrmap.core.edit_controller import (
            ROTATE_HANDLE_FACTOR,
            effective_heading,
            heading_vector,
        )

        delta = math.radians(heading - (effective_heading(obj) or 0.0))
        cos, sin = math.cos(delta), math.sin(delta)
        cx, cy = obj.world_center
        corners = [
            (
                cx + (px - cx) * cos - (py - cy) * sin,
                cy + (px - cx) * sin + (py - cy) * cos,
            )
            for px, py in object_corners(obj)
        ]
        pen = QPen(PREVIEW_COLOR)
        pen.setCosmetic(True)
        pen.setWidthF(2.0)
        pen.setStyle(Qt.DashLine)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawPolygon(QPolygonF([world_to_scene(*p) for p in corners]))

        reach = self._controller.handle_reach_m or (
            max(math.hypot(px - cx, py - cy) for px, py in corners) * ROTATE_HANDLE_FACTOR
        )
        dx, dy = heading_vector(heading)
        tip = (cx + dx * reach, cy + dy * reach)
        painter.drawLine(world_to_scene(cx, cy), world_to_scene(*tip))

    def paint(self, painter: QPainter, option, widget=None) -> None:  # noqa: N802
        controller = self._controller
        objects = controller.session.objects
        dx, dy = controller.drag_offset

        pen = QPen(SELECT_COLOR)
        pen.setCosmetic(True)  # 缩放时线宽不变，放大 20 倍也不会糊成一片
        pen.setWidthF(2.0)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)

        for object_id in controller.selection:
            obj = objects.object_by_id(object_id)
            if obj is None:
                continue
            corners = object_corners(obj)
            painter.drawPolygon(QPolygonF([world_to_scene(*p) for p in corners]))

        if dx or dy:
            preview = QPen(PREVIEW_COLOR)
            preview.setCosmetic(True)
            preview.setWidthF(2.0)
            preview.setStyle(Qt.DashLine)
            painter.setPen(preview)
            for object_id in controller.selection:
                obj = objects.object_by_id(object_id)
                if obj is None:
                    continue
                moved = [(x + dx, y + dy) for x, y in object_corners(obj)]
                painter.drawPolygon(QPolygonF([world_to_scene(*p) for p in moved]))

        selection = controller.selection
        preview_heading = controller.preview_heading
        if preview_heading is not None and len(selection) == 1:
            obj = objects.object_by_id(next(iter(selection)))
            if obj is not None:
                self._paint_rotate_preview(painter, obj, preview_heading)

        # 绕圈段（尖刺/折返/平行墙）先用红粗线描出来，压在墙身上
        from rwrmap.core.path_edit import _point_on_segment
        red = QPen(OVERSHOOT_COLOR)
        red.setCosmetic(True)
        red.setWidthF(3.5)
        for object_id in selection:
            bad = controller.overshooting_path_segments(object_id)
            if not bad:
                continue
            subs = controller._subpaths(object_id)
            painter.setPen(red)
            painter.setBrush(Qt.NoBrush)
            for si, pi in bad:
                a, b = subs[si].points[pi - 1], subs[si].points[pi]
                pts = [
                    controller._to_world(object_id, _point_on_segment(a, b, i / 24))
                    for i in range(25)
                ]
                painter.drawPolyline(QPolygonF([world_to_scene(*p) for p in pts]))

        scale = abs(painter.transform().m11()) or 1.0


        # 够不着任何结构=红圈警示（这个梯子游戏里可能不生成）
        for object_id in selection:
            obj = objects.object_by_id(object_id)
            if obj is None or obj.label != "#ladder":
                continue
            lc = obj.world_center
            preview = controller.ladder_snap_preview(*lc)
            attached = bool(preview and preview[2])
            color = QColor(60, 230, 120) if attached else QColor(255, 70, 70)
            pen = QPen(color)
            pen.setCosmetic(True)
            pen.setWidthF(2.5)
            painter.setPen(pen)
            painter.setBrush(Qt.NoBrush)
            if preview is not None:
                target = preview[0]
                painter.drawLine(world_to_scene(*lc), world_to_scene(*target))
                tp = world_to_scene(*target)
                painter.drawEllipse(tp, 4.0 / scale, 4.0 / scale)
            if not attached:
                # 红圈套住梯子：附近够不着可吸附结构
                c = world_to_scene(*lc)
                r = 6.0 / scale
                painter.drawEllipse(c, r, r)

                painter.setPen(QPen(QColor(255, 150, 150)))
                painter.drawText(
                    QPointF(c.x() + r + 2 / scale, c.y() - r),
                    "吸附检测不完备：可能仍吸地形等未识别结构",
                )


        node_radius = NODE_RADIUS_PX / scale
        for object_id in selection:
            anchor_by_ref = {ref: p for ref, p, _ in controller.path_nodes(object_id)}
            # 先画贝塞尔手柄（细线 + 小方块），压在锚点下面一层
            handle_pen = QPen(CURVE_NODE_COLOR)
            handle_pen.setCosmetic(True)
            handle_pen.setWidthF(1.0)
            for handle_ref, cp in controller.path_handles(object_id):
                anchor = anchor_by_ref.get(controller.anchor_of_handle(object_id, handle_ref))
                if anchor is not None:
                    painter.setPen(handle_pen)
                    painter.drawLine(world_to_scene(*anchor), world_to_scene(*cp))
                painter.setBrush(QBrush(CURVE_NODE_COLOR))
                painter.setPen(Qt.NoPen)
                r = node_radius * 0.8
                painter.drawRect(
                    world_to_scene(*cp).x() - r, world_to_scene(*cp).y() - r, r * 2, r * 2
                )
            # 锚点：曲线端用橙色，直线端用青色
            for _ref, point, curved in controller.path_nodes(object_id):
                color = CURVE_NODE_COLOR if curved else SELECT_COLOR
                painter.setPen(QPen(color))
                painter.setBrush(QBrush(color))
                painter.drawEllipse(world_to_scene(*point), node_radius, node_radius)
        painter.setBrush(Qt.NoBrush)

        handle = controller.rotate_handle() if len(selection) == 1 else None
        if handle is not None and not (dx or dy):
            obj = objects.object_by_id(next(iter(selection)))
            if obj is not None:
                painter.setPen(pen)
                painter.drawLine(
                    world_to_scene(*obj.world_center), world_to_scene(*handle)
                )
                painter.setBrush(QBrush(SELECT_COLOR))
                scale = abs(painter.transform().m11()) or 1.0
                radius = HANDLE_RADIUS_PX / scale
                painter.drawEllipse(world_to_scene(*handle), radius, radius)
                painter.setBrush(Qt.NoBrush)

        if self._rubber is not None:
            painter.setPen(QPen(SELECT_COLOR, 1, Qt.DashLine))
            painter.setBrush(QBrush(RUBBER_COLOR))
            painter.drawRect(self._rubber)


@dataclass
class EditTool:
    """鼠标状态机的 Qt 侧壳子。收世界坐标，转手交给 Controller。"""

    controller: EditController
    overlay: SelectionOverlay
    #: 方向键微调步长（米）
    nudge_m: float = 1.0
    #: 拾取容差（米）。视图按当前缩放算好后写进来
    tolerance_m: float = 0.0
    #: 旋转手柄的抓取半径（米），同样由视图按缩放写进来
    handle_grab_m: float = HANDLE_GRAB_M
    #: 路径节点的抓取半径（米）
    node_grab_m: float = NODE_GRAB_M

    _press_world: tuple[float, float] | None = field(default=None, repr=False)
    _mode: str = field(default="idle", repr=False)
    _force_snap: bool = field(default=False, repr=False)
    _node: tuple | None = field(default=None, repr=False)
    _handle: tuple | None = field(default=None, repr=False)

    @property
    def mode(self) -> str:
        """idle / drag 拖物件 / band 框选 / rotate 旋转 / node 拖锚点 / handle 拖手柄。"""
        return self._mode

    def press(
        self, world: tuple[float, float], *, additive: bool = False, snap: bool = False
    ) -> None:
        self._press_world = world
        self._force_snap = snap
        # 贝塞尔手柄优先：它常和锚点挨得很近，不先判就抓不到弧度
        handle = self.controller.hit_handle(*world, tolerance_m=self.node_grab_m)
        if handle is not None:
            self._handle = handle
            self._mode = "handle"
            self.overlay.update()
            return
        # 锚点次之：它画在墙身上，不先判的话一按就变成拖整条墙
        node = self.controller.hit_node(*world, tolerance_m=self.node_grab_m)
        if node is not None:
            self._node = node
            self._mode = "node"
            self.overlay.update()
            return
        # 再看是不是抓住了旋转手柄——它画在物件外面，优先级高于选中
        handle = self.controller.rotate_handle()
        if handle is not None and _distance(world, handle) <= self.handle_grab_m:
            self.controller.begin_rotate(*world)
            self._mode = "rotate"
            self.overlay.update()
            return
        hit = self.controller.hit_test(*world, tolerance_m=self.tolerance_m)
        if hit is not None:
            if hit not in self.controller.selection:
                self.controller.select([hit], mode="add" if additive else "replace")
            elif additive:
                self.controller.select([hit], mode="toggle")
            if self.controller.selection:
                self.controller.begin_drag(*world)
                self._mode = "drag"
        else:
            if not additive:
                self.controller.clear_selection()
            self._mode = "band"
        self.overlay.update()

    def move(self, world: tuple[float, float], *, snap: bool = False) -> None:
        if self._mode in ("node", "handle"):
            return  # 节点/手柄拖拽在松手时一次提交，过程中不改文档
        if self._mode == "rotate":
            self._force_snap = snap
            self.controller.update_rotate(*world, force_snap=snap)
            self.overlay.update()
            return
        if self._mode == "drag":
            self.controller.update_drag(*world)
            self.overlay.update()
        elif self._mode == "band" and self._press_world is not None:
            x0, y0 = self._press_world
            x1, y1 = world
            self.overlay.set_rubber_band(
                QRectF(
                    world_to_scene(min(x0, x1), min(y0, y1)),
                    world_to_scene(max(x0, x1), max(y0, y1)),
                )
            )

    def release(
        self, world: tuple[float, float], *, additive: bool = False, snap: bool = False
    ) -> None:
        # 无论提交动作成功还是抛异常，工具状态一律在 finally 里复位——否则一次命令
        # 失败（如某物件类型不支持移动）会把 _mode 卡在 drag 上，之后每次 mouseMove
        # 都去 update_drag 报"没有正在进行的拖拽"，刷屏且再也点不动（实际踩过）。
        try:
            if self._mode == "handle" and self._handle is not None and self._press_world:
                object_id, handle_ref = self._handle
                dx = world[0] - self._press_world[0]
                dy = world[1] - self._press_world[1]
                if dx or dy:
                    self.controller.move_path_handle(object_id, handle_ref, dx, dy)
            elif self._mode == "node" and self._node is not None and self._press_world:
                object_id, ref = self._node
                dx = world[0] - self._press_world[0]
                dy = world[1] - self._press_world[1]
                if dx or dy:
                    self.controller.move_path_node(object_id, ref, dx, dy)
            elif self._mode == "rotate":
                self.controller.commit_rotate(
                    *world, force_snap=snap or self._force_snap
                )
            elif self._mode == "drag":
                self.controller.commit_drag()
            elif self._mode == "band" and self._press_world is not None:
                x0, y0 = self._press_world
                x1, y1 = world
                if abs(x1 - x0) * SCENE_SCALE > CLICK_SLOP_PX or (
                    abs(y1 - y0) * SCENE_SCALE > CLICK_SLOP_PX
                ):
                    picked = self.controller.objects_in_rect(x0, y0, x1, y1)
                    self.controller.select(picked, mode="add" if additive else "replace")
        finally:
            self._handle = None
            self._node = None
            self._mode = "idle"
            self._press_world = None
            self.overlay.set_rubber_band(None)
            self.overlay.update()

    def cancel(self) -> None:
        """Esc：取消进行中的拖拽/框选/旋转，选择集保持不变。"""
        if self._mode == "drag":
            self.controller.cancel_drag()
        elif self._mode == "rotate":
            self.controller.cancel_rotate()
        self._node = None
        self._handle = None
        self.overlay.set_rubber_band(None)
        self._mode = "idle"
        self._press_world = None
        self.overlay.update()

    def nudge(self, dx: int, dy: int) -> None:
        """方向键微调。步长跟着网格走，吸附关掉时用 nudge_m。"""
        snap = self.controller.snap
        step = snap.grid_m if snap.grid_enabled and snap.grid_m > 0 else self.nudge_m
        self.controller.nudge(dx * step, dy * step)
        self.overlay.update()


__all__ = ["EditTool", "SelectionOverlay", "scene_to_world", "world_to_scene"]
