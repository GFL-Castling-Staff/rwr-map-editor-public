"""把 :class:`~rwrmap.core.render_model.SceneModel` 变成 Qt 图元。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QPainter, QPainterPath, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (
    QGraphicsItem,
    QGraphicsPixmapItem,
    QGraphicsScene,
    QStyleOptionGraphicsItem,
)

from rwrmap.core.render_model import POINT, POLYGON, RGBA, SceneModel, Shape, ShapeStyle

#: 场景坐标 = 世界米 × 这个倍数。取 2 与 SVG 像素同尺度，读数直观。
SCENE_SCALE = 2.0

#: 默认不显示的类别。烘焙专用图层引擎根本不加载，默认摆出来只会让人误以为

DEFAULT_HIDDEN_CATEGORIES = frozenset({"bake_only"})

#: 空间索引的格子边长（世界米）。1024m 的图 ⇒ 16×16 = 256 格。
GRID_CELL_M = 64.0

#: 点状图元在屏幕上小于这么多像素就不画了（满图视角下的道具属于此列）

_HATCH_CATEGORIES = frozenset({"invisible_barrier", "wall_invisible"})

MIN_POINT_PX = 0.6

#: 屏幕半径小于这个值时不画描边与朝向指针，省一半绘制调用
DETAIL_POINT_PX = 3.0


def _color(rgba: RGBA | None) -> QColor | None:
    return QColor(*rgba) if rgba else None


class ShapeLayerItem(QGraphicsItem):
    """一个类别的全部图元，自带网格裁剪与 LOD。"""

    def __init__(self, shapes: list[Shape], style: ShapeStyle, bounds: QRectF) -> None:
        super().__init__()
        self.style = style
        self._bounds = bounds
        self.count = len(shapes)

        cell = GRID_CELL_M * SCENE_SCALE
        self._cell = cell
        #: 格子 → 该格里的点（QPolygonF，drawPoints 一次画完）
        self._points: dict[tuple[int, int], QPolygonF] = {}
        #: 格子 → 该格里的**多边形**路径（描边 + 填充）
        self._paths: dict[tuple[int, int], QPainterPath] = {}
        #: 格子 → 该格里的**折线**路径（只描边，绝不填充——开放折线被填会糊成一坨）
        self._lines: dict[tuple[int, int], QPainterPath] = {}
        #: 格子 → 朝向指针（只有载具有，放大后才画）
        self._headings: dict[tuple[int, int], QPainterPath] = {}

        for shape in shapes:
            self._add(shape, cell)

        self._pen_fill = self._make_point_pen(style, outline=False)
        self._pen_ring = self._make_point_pen(style, outline=True)
        self._line_pen = self._make_line_pen(style)

        category = shapes[0].category if shapes else None
        if style.fill and category in _HATCH_CATEGORIES:
            self._brush = QBrush(_color(style.fill), Qt.FDiagPattern)
        elif style.fill:
            self._brush = QBrush(_color(style.fill))
        else:
            self._brush = QBrush(Qt.NoBrush)

    # -- 构建 -------------------------------------------------------------

    def _add(self, shape: Shape, cell: float) -> None:
        pts = [QPointF(x * SCENE_SCALE, y * SCENE_SCALE) for x, y in shape.points]
        if not pts:
            return
        key = (int(pts[0].x() // cell), int(pts[0].y() // cell))

        if shape.kind == POINT:
            self._points.setdefault(key, QPolygonF()).append(pts[0])
            if shape.heading is not None and self.style.radius >= 2.0:
                import math

                angle = math.radians(shape.heading + 90.0)
                length = self.style.radius * SCENE_SCALE * 2.2
                path = self._headings.setdefault(key, QPainterPath())
                path.moveTo(pts[0])
                path.lineTo(
                    pts[0].x() + length * math.cos(angle),
                    pts[0].y() + length * math.sin(angle),
                )
            return

        # 多边形进 _paths（会填充），折线进 _lines（只描边）——线被当区域填就是
        # powerline 那两个大黑三角的成因
        target = self._paths if shape.kind == POLYGON else self._lines
        path = target.setdefault(key, QPainterPath())
        path.moveTo(pts[0])
        for point in pts[1:]:
            path.lineTo(point)
        if shape.kind == POLYGON:
            path.closeSubpath()

    def _make_point_pen(self, style: ShapeStyle, *, outline: bool) -> QPen:
        color = _color(style.outline if outline else style.fill) or QColor(150, 150, 150)
        pen = QPen(color)
        extra = 1.2 if outline else 0.0
        pen.setWidthF((style.radius + extra) * 2 * SCENE_SCALE)
        pen.setCapStyle(Qt.RoundCap)
        return pen

    def _make_line_pen(self, style: ShapeStyle) -> QPen:
        outline = _color(style.outline)
        if outline is None:
            return QPen(Qt.NoPen)
        pen = QPen(outline)
        pen.setWidthF(style.width)
        pen.setCosmetic(True)  # 线宽不随缩放变化，远景也看得见
        pen.setJoinStyle(Qt.RoundJoin)
        return pen

    # -- 绘制 -------------------------------------------------------------

    def boundingRect(self) -> QRectF:  # noqa: N802 —— Qt 命名
        return self._bounds

    def paint(  # noqa: N802
        self, painter: QPainter, option: QStyleOptionGraphicsItem, widget=None
    ) -> None:
        lod = QStyleOptionGraphicsItem.levelOfDetailFromTransform(painter.worldTransform())
        exposed = option.exposedRect if not option.exposedRect.isNull() else self._bounds
        cells = list(self._cells_in(exposed))

        # 多边形：描边 + 填充
        if self._paths:
            painter.setPen(self._line_pen)
            painter.setBrush(self._brush if self.style.fill else QBrush(Qt.NoBrush))
            for key in cells:
                path = self._paths.get(key)
                if path is not None:
                    painter.drawPath(path)

        # 折线：只描边，**绝不填充**（开放折线被 Qt 当区域填 = 大黑三角，见 powerline）
        if self._lines:
            painter.setPen(self._line_pen)
            painter.setBrush(QBrush(Qt.NoBrush))
            for key in cells:
                path = self._lines.get(key)
                if path is not None:
                    painter.drawPath(path)

        if not self._points:
            return

        radius_px = self.style.radius * SCENE_SCALE * lod
        if radius_px < MIN_POINT_PX:
            return  # 小到看不见就别画——满图视角下这一步省掉上万次绘制

        detailed = radius_px >= DETAIL_POINT_PX
        if detailed and self.style.outline:
            painter.setPen(self._pen_ring)
            for key in cells:
                points = self._points.get(key)
                if points is not None:
                    painter.drawPoints(points)

        painter.setPen(self._pen_fill)
        for key in cells:
            points = self._points.get(key)
            if points is not None:
                painter.drawPoints(points)

        if detailed and self._headings:
            pen = QPen(_color(self.style.outline) or QColor(255, 255, 255))
            pen.setCosmetic(True)
            painter.setPen(pen)
            for key in cells:
                path = self._headings.get(key)
                if path is not None:
                    painter.drawPath(path)

    def _cells_in(self, rect: QRectF):
        cell = self._cell
        x0, x1 = int(rect.left() // cell), int(rect.right() // cell)
        y0, y1 = int(rect.top() // cell), int(rect.bottom() // cell)
        for gx in range(x0, x1 + 1):
            for gy in range(y0, y1 + 1):
                if (
                    (gx, gy) in self._points
                    or (gx, gy) in self._paths
                    or (gx, gy) in self._lines
                ):
                    yield (gx, gy)


@dataclass
class CategoryLayer:
    """一个类别对应的图元与元数据（UI 拿它做开关）。"""

    category: str
    label: str
    item: ShapeLayerItem
    count: int


class PreviewScene(QGraphicsScene):
    """地形底图 + 按类别分层的物件。"""

    def __init__(self, model: SceneModel, terrain: QPixmap | None = None) -> None:
        super().__init__()
        self.model = model
        self._mode: str | None = None
        self.layers: dict[str, CategoryLayer] = {}

        world_w, world_h = model.world_size
        self._world_size = model.world_size
        self.setSceneRect(QRectF(0, 0, world_w * SCENE_SCALE, world_h * SCENE_SCALE))

        self.terrain_item: QGraphicsPixmapItem | None = None
        if terrain is not None:
            self.terrain_item = QGraphicsPixmapItem(terrain)
            self.terrain_item.setZValue(-1000)
            self.terrain_item.setScale(world_w * SCENE_SCALE / max(terrain.width(), 1))
            self.terrain_item.setTransformationMode(Qt.SmoothTransformation)

            # 放大后的巨幅位图，单帧从 9ms 暴涨到 314ms。直接画反而处处更快。
            self.addItem(self.terrain_item)

        self.rebuild()

    # -- 构建 -------------------------------------------------------------

    def rebuild(self, *, mode: str | None = None) -> None:
        """按模式重建物件图层。"""
        for layer in self.layers.values():
            self.removeItem(layer.item)
        self.layers.clear()
        self._mode = mode

        grouped: dict[str, list[Shape]] = {}
        for shape in self.model.filtered(mode=mode):
            grouped.setdefault(shape.category, []).append(shape)

        bounds = self.sceneRect()
        for category, shapes in grouped.items():
            style = shapes[0].style
            item = ShapeLayerItem(shapes, style, bounds)
            item.setZValue(style.z)
            item.setVisible(category not in DEFAULT_HIDDEN_CATEGORIES)
            self.addItem(item)
            self.layers[category] = CategoryLayer(
                category=category, label=style.label, item=item, count=len(shapes)
            )

    def rebuild_categories(self, categories: Iterable[str]) -> None:
        """只重建给定类别的图元。"""
        grouped: dict[str, list[Shape]] = {}
        for shape in self.model.filtered(mode=self._mode):
            if shape.category in categories:
                grouped.setdefault(shape.category, []).append(shape)

        bounds = self.sceneRect()
        for category in set(categories):
            old = self.layers.pop(category, None)
            visible = old.item.isVisible() if old else True
            if old is not None:
                self.removeItem(old.item)
            shapes = grouped.get(category)
            if not shapes:
                continue
            style = shapes[0].style
            item = ShapeLayerItem(shapes, style, bounds)
            item.setZValue(style.z)
            item.setVisible(visible)
            self.addItem(item)
            self.layers[category] = CategoryLayer(
                category=category, label=style.label, item=item, count=len(shapes)
            )

    @property
    def mode(self) -> str | None:
        return self._mode

    def set_category_visible(self, category: str, visible: bool) -> None:
        layer = self.layers.get(category)
        if layer is not None:
            layer.item.setVisible(visible)

    def set_terrain_visible(self, visible: bool) -> None:
        if self.terrain_item is not None:
            self.terrain_item.setVisible(visible)

    def set_terrain_image(self, pixmap: QPixmap) -> None:

        world_w = self._world_size[0]
        if self.terrain_item is None:
            self.terrain_item = QGraphicsPixmapItem(pixmap)
            self.terrain_item.setZValue(-1000)
            self.terrain_item.setTransformationMode(Qt.SmoothTransformation)
            self.addItem(self.terrain_item)
        else:
            self.terrain_item.setPixmap(pixmap)
        self.terrain_item.setScale(world_w * SCENE_SCALE / max(pixmap.width(), 1))
