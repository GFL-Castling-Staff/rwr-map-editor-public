"""预览窗口：地形 + 物件的俯视图，带图层/模式过滤。

用法::

    python -m rwrmap preview <地图目录>
"""

from __future__ import annotations

import logging
import math
import sys
from collections.abc import Sequence
from pathlib import Path

from PySide6.QtCore import QPointF, Qt, QTimer
from PySide6.QtGui import QImage, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QGraphicsView,
    QLabel,
    QMainWindow,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from rwrmap.core.map_dir import MapDirectory
from rwrmap.core.render_model import (
    rebuild_shapes,
    SceneModel,
    build_scene,
    default_mode,
    template_index,
)
from rwrmap.core.asset_index import AssetIndex
from rwrmap.core.edit_controller import EditController
from rwrmap.core.editing import EditSession
from rwrmap.core.rules import check_map
from rwrmap.core.scene3d import build_scene3d
from rwrmap.core.terrain_mesh import build_terrain_mesh, make_height_sampler
from rwrmap.core.terrain_render import render_terrain
from rwrmap.ui.edit_tool import (
    EditTool,
    SelectionOverlay,
    scene_to_world,
    world_to_scene,
)
from rwrmap.ui.accessibility import identify
from rwrmap.ui.palette_panel import PalettePanel
from rwrmap.ui.problem_panel import ProblemPanel
from rwrmap.ui.terrain_panel import MaterialsBrowser, TerrainPanel
from rwrmap.ui.property_panel import PropertyPanel
from rwrmap.ui.scene import PreviewScene
from rwrmap.ui.view3d import CAMERA_PRESETS, force_d3d11

ZOOM_STEP = 1.25
MIN_SCALE, MAX_SCALE = 0.05, 20.0


def pil_to_pixmap(image) -> QPixmap:
    """Pillow 图像 → QPixmap（core 层不碰 Qt，转换放在这里）。"""
    rgba = image.convert("RGBA")
    data = rgba.tobytes("raw", "RGBA")
    qimage = QImage(data, rgba.width, rgba.height, QImage.Format_RGBA8888).copy()
    return QPixmap.fromImage(qimage)


#: 交互停止多久之后恢复抗锯齿（毫秒）
AA_RESTORE_MS = 180


#: 拾取容差（屏幕像素）。满图缩放下载具只有几像素宽，没有容差就得像素级瞄准
PICK_SLOP_PX = 6.0

#: 旋转手柄的抓取半径（屏幕像素）与它换算成米之后的下限
#: 3D 拾取容差的上限（米）。满图缩放时一像素好几米，不封顶的话
#: 点一下会把光标附近一大片都算成命中——3D 取的是"射线上最近的"，
#: 容易抓到目标前面的小盒子（2D 那边按面积最小优先，没有这个问题）
MAX_PICK_PADDING_M = 2.0
HANDLE_GRAB_PX = 10.0
MIN_HANDLE_GRAB_M = 0.5

#: 旋转手柄伸出的**屏幕长度**（像素）。定长的好处是缩放怎么变手感都一样
HANDLE_REACH_PX = 55.0

#: 路径节点的抓取半径（屏幕像素）
NODE_GRAB_PX = 10.0


class MapView(QGraphicsView):
    """支持滚轮缩放、拖动平移的视图。"""

    def __init__(self, scene: PreviewScene) -> None:
        super().__init__(scene)
        self.setRenderHint(QPainter.Antialiasing)
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setViewportUpdateMode(QGraphicsView.SmartViewportUpdate)
        self.setOptimizationFlags(
            QGraphicsView.DontSavePainterState | QGraphicsView.DontAdjustForAntialiasing
        )
        self.setBackgroundBrush(Qt.darkGray)

        self._aa_timer = QTimer(self)
        self._aa_timer.setSingleShot(True)
        self._aa_timer.setInterval(AA_RESTORE_MS)
        self._aa_timer.timeout.connect(lambda: self.setRenderHint(QPainter.Antialiasing, True))

        self._tool: EditTool | None = None
        self._edit_mode = False
        self._pan_from = None  # 中键平移的起点（视口像素）
        self.setFocusPolicy(Qt.StrongFocus)  # 方向键微调要能收到键盘

        self._palette = None
        self.setAcceptDrops(True)

    def set_palette(self, palette) -> None:
        self._palette = palette


    def dragEnterEvent(self, event) -> None:  # noqa: N802 —— Qt 虚函数
        from rwrmap.ui.palette_panel import PALETTE_MIME

        if self._edit_mode and event.mimeData().hasFormat(PALETTE_MIME):
            event.acceptProposedAction()

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        from rwrmap.ui.palette_panel import PALETTE_MIME

        if self._edit_mode and event.mimeData().hasFormat(PALETTE_MIME):
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:  # noqa: N802
        from rwrmap.ui.palette_panel import PALETTE_MIME

        if not (self._edit_mode and self._tool and self._palette is not None):
            return
        if not event.mimeData().hasFormat(PALETTE_MIME):
            return
        index = int(bytes(event.mimeData().data(PALETTE_MIME)).decode())
        item = self._palette.item_at(index)
        scene_pt = self.mapToScene(event.position().toPoint())
        wx, wy = scene_to_world(scene_pt)
        self._place_from_palette(item, wx, wy)
        event.acceptProposedAction()

    def _place_from_palette(self, item, wx: float, wy: float) -> None:
        window = self.window()
        mode = getattr(getattr(window, "scene", None), "mode", None)
        try:
            new_id = self._tool.controller.place_at(item, wx, wy, mode=mode)
        except ValueError as error:
            if isinstance(window, PreviewWindow):
                window.statusBar().showMessage(f"放置失败：{error}", 4000)
            return
        # 放下即选中，方便接着拖动/旋转/调属性
        self._tool.controller.select([new_id])
        if isinstance(window, PreviewWindow):
            window.statusBar().showMessage(
                f"已放置 {item.name}（{new_id}）", 3000
            )


    def attach_edit_tool(self, tool: EditTool) -> None:
        self._tool = tool

    def set_edit_mode(self, enabled: bool) -> None:
        self._sync_pick_tolerance()
        self._edit_mode = enabled
        # 编辑模式下左键要用来选中，画布平移改成中键（Qt 的 ScrollHandDrag 只认左键）
        self.setDragMode(
            QGraphicsView.NoDrag if enabled else QGraphicsView.ScrollHandDrag
        )

    def _world(self, event) -> tuple[float, float]:
        return scene_to_world(self.mapToScene(event.position().toPoint()))

    def _sync_pick_tolerance(self) -> None:
        """按当前缩放换算拾取容差：屏幕上 ``PICK_SLOP_PX`` 像素相当于多少米。

        满图缩放下一辆载具只有四五个像素宽，没有容差就得像素级瞄准。
        """
        from rwrmap.ui.scene import SCENE_SCALE

        if self._tool is None:
            return
        scale = abs(self.transform().m11()) or 1.0
        self._tool.tolerance_m = PICK_SLOP_PX / scale / SCENE_SCALE
        # 手柄的抓取半径也跟着缩放走，但给个下限免得放得很大时抓不住
        self._tool.handle_grab_m = max(
            HANDLE_GRAB_PX / scale / SCENE_SCALE, MIN_HANDLE_GRAB_M
        )
        self._tool.controller.handle_reach_m = HANDLE_REACH_PX / scale / SCENE_SCALE
        self._tool.node_grab_m = max(NODE_GRAB_PX / scale / SCENE_SCALE, 0.3)

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        """右键菜单：路径节点的增删、切曲线/直线、平滑/尖角。

        菜单内容随光标下抓到的是**锚点**还是**段身**而变——业界节点编辑器都这样：
        右击锚点管这个节点，右击段身在点到的地方插节点。
        """
        if not self._edit_mode or self._tool is None:
            super().contextMenuEvent(event)
            return
        from PySide6.QtWidgets import QMenu

        world = scene_to_world(self.mapToScene(event.pos()))
        controller = self._tool.controller
        grab = self._tool.node_grab_m
        menu = QMenu(self)

        node = controller.hit_node(*world, tolerance_m=grab)
        segment = controller.hit_segment(*world, tolerance_m=grab)

        if node is not None:
            object_id, ref = node
            info = {n[0]: n for n in controller.path_nodes(object_id)}
            _r, _p, curved = info.get(ref, (ref, world, False))
            from rwrmap.core.path_edit import nodes_from_subpaths as _nfs
            node_obj = next(
                (n for n in _nfs(controller._subpaths(object_id)) if n.ref == ref), None
            )
            two_handles = False
            if node_obj is not None:
                si, pi = ref
                pt = controller._subpaths(object_id)[si].points[pi]
                two_handles = pt.handle_in is not None and pt.handle_out is not None
            menu.addAction("删除节点", lambda: self._path_op(
                controller.remove_path_node, object_id, ref, "删除节点"))
            smooth_action = menu.addAction("对齐手柄（平滑）", lambda: self._path_op(
                controller.set_path_node_smooth, object_id, ref, True, "平滑"))
            # smooth/cusp 不存进 d，靠手柄是否共线推断；只有两根手柄的节点才谈得上
            smooth_action.setEnabled(two_handles and not (node_obj and node_obj.smooth))
        elif segment is not None:
            object_id, ref, t = segment
            menu.addAction("在此处插入节点", lambda: self._path_op(
                controller.insert_path_node, object_id, ref, "插入节点", t))
            info = {n[0]: n for n in controller.path_nodes(object_id)}
            _r, _p, curved = info.get(ref, (ref, world, False))
            if curved:
                menu.addAction("这一段拉直", lambda: self._path_op(
                    controller.set_path_segment_curved, object_id, ref, False, "拉直"))
            else:
                menu.addAction("这一段转曲线", lambda: self._path_op(
                    controller.set_path_segment_curved, object_id, ref, True, "转曲线"))
        else:
            # 既没抓到锚点也没抓到段身：若选中单条路径，提供"在此延长"
            extend = self._extend_target(controller, world)
            if extend is None:
                super().contextMenuEvent(event)
                return
            object_id, si, at_start = extend
            menu.addAction("在此处延长墙", lambda: self._path_op_append(
                controller, object_id, si, world, at_start))
        menu.exec(event.globalPos())

    def _extend_target(self, controller, world):
        """光标离哪条选中路径的端点最近——延长从端点接出去。"""
        best = None
        best_d = 60.0  # 世界米，够宽松
        import math as _m
        for object_id in controller.selection:
            nodes = controller.path_nodes(object_id)
            if not nodes:
                continue
            # 只对首/尾端点延长（子路径 0 的第一个与最后一个）
            first = nodes[0]
            last = nodes[-1]
            for node, at_start in ((first, True), (last, False)):
                (si, _pi), (nx, ny), _c = node
                d = _m.hypot(nx - world[0], ny - world[1])
                if d < best_d:
                    best_d, best = d, (object_id, si, at_start)
        return best

    def _path_op_append(self, controller, object_id, si, world, at_start):
        window = self.window()
        try:
            controller.append_path_node(object_id, si, world, at_start=at_start)
        except Exception as error:
            if isinstance(window, PreviewWindow):
                window.statusBar().showMessage(f"延长失败：{error}", 4000)
            return
        if isinstance(window, PreviewWindow):
            window.statusBar().showMessage("已在光标处延长墙", 3000)

    def _path_op(self, func, object_id: str, ref, label: str, *extra) -> None:
        window = self.window()
        try:
            func(object_id, ref, *extra)
        except Exception as error:  # 至少要留两个节点之类的限制
            if isinstance(window, PreviewWindow):
                window.statusBar().showMessage(f"{label}失败：{error}", 4000)
            return
        if isinstance(window, PreviewWindow):
            preview = self._tool.controller.segment_preview(object_id)
            if preview:
                window.statusBar().showMessage(
                    f"{label}　·　引擎会切成约 {preview['segments']} 段、"
                    f"{preview['separators']} 根分隔柱",
                    5000,
                )

    def keyPressEvent(self, event) -> None:  # noqa: N802
        drawer = getattr(self, "terrain_drawer", None)
        if drawer is not None and drawer.key(event.key()):
            event.accept()
            return
        if self._edit_mode and self._tool:
            steps = {
                Qt.Key_Left: (-1, 0), Qt.Key_Right: (1, 0),
                Qt.Key_Up: (0, -1), Qt.Key_Down: (0, 1),
            }
            if event.key() in steps:
                self._tool.nudge(*steps[event.key()])
                event.accept()
                return
            if event.key() == Qt.Key_Escape:
                self._tool.cancel()
                event.accept()
                return
            if event.key() in (Qt.Key_Delete, Qt.Key_Backspace):

                removed = self._tool.controller.delete_selection()
                window = self.window()
                if removed and isinstance(window, PreviewWindow):
                    window.statusBar().showMessage(
                        f"删除了 {len(removed)} 个物件（可撤销）", 3000
                    )
                event.accept()
                return
        super().keyPressEvent(event)

    def begin_interaction(self) -> None:
        """进入交互态：关抗锯齿并推迟恢复。"""
        self._aa_timer.stop()
        self.setRenderHint(QPainter.Antialiasing, False)

    def end_interaction(self) -> None:
        self._aa_timer.start()

    def wheelEvent(self, event) -> None:  # noqa: N802 —— Qt 命名
        factor = ZOOM_STEP if event.angleDelta().y() > 0 else 1 / ZOOM_STEP
        current = self.transform().m11()
        if MIN_SCALE <= current * factor <= MAX_SCALE:
            self.begin_interaction()
            self.scale(factor, factor)
            self._sync_pick_tolerance()  # 手柄长度与抓取半径都跟着缩放走
            self.end_interaction()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        """**注意只能有一个 mousePressEvent**。"""
        self.begin_interaction()
        if event.button() == Qt.MiddleButton:
            # **中键平移要自己实现**：QGraphicsView 的 ScrollHandDrag 只认左键，

            self._pan_from = event.position().toPoint()
            self.setCursor(Qt.ClosedHandCursor)
            event.accept()
            return
        if self._edit_mode and self._tool and event.button() == Qt.LeftButton:
            drawer = getattr(self, "terrain_drawer", None)
            if drawer is not None:
                drawer.abort_stroke()
            if drawer is not None and drawer.add_point(self._world(event)):
                event.accept()
                return
            self._sync_pick_tolerance()
            self._tool.press(
                self._world(event),
                additive=bool(event.modifiers() & Qt.ShiftModifier),
                snap=bool(event.modifiers() & Qt.ControlModifier),
            )
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        drawer = getattr(self, "terrain_drawer", None)
        if drawer is not None and drawer.drawing and event.button() == Qt.LeftButton:
            if drawer.brushing and drawer.points:
                drawer.add_point(self._world(event))
                drawer.finish_brush()
            self.end_interaction()
            event.accept()
            return
        if event.button() == Qt.MiddleButton and self._pan_from is not None:
            self._pan_from = None
            self.unsetCursor()
            self.end_interaction()
            event.accept()
            return
        if self._edit_mode and self._tool and event.button() == Qt.LeftButton:
            self._tool.release(
                self._world(event),
                additive=bool(event.modifiers() & Qt.ShiftModifier),
                snap=bool(event.modifiers() & Qt.ControlModifier),
            )
            event.accept()
            self.end_interaction()
            return
        super().mouseReleaseEvent(event)
        self.end_interaction()

    def world_at(self, view_pos) -> QPointF:
        """视图坐标 → 世界米，供状态栏显示。"""
        from rwrmap.ui.scene import SCENE_SCALE

        point = self.mapToScene(view_pos)
        return QPointF(point.x() / SCENE_SCALE, point.y() / SCENE_SCALE)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._pan_from is not None:
            delta = event.position().toPoint() - self._pan_from
            self._pan_from = event.position().toPoint()
            self.horizontalScrollBar().setValue(
                self.horizontalScrollBar().value() - delta.x()
            )
            self.verticalScrollBar().setValue(
                self.verticalScrollBar().value() - delta.y()
            )
            event.accept()
            return
        drawer = getattr(self, "terrain_drawer", None)
        if drawer and drawer.brushing and drawer.points and event.buttons() & Qt.LeftButton:
            drawer.add_point(self._world(event))
            event.accept()
            return
        if self._edit_mode and self._tool and self._tool.mode != "idle":
            self._tool.move(
                self._world(event),
                snap=bool(event.modifiers() & Qt.ControlModifier),
            )
            event.accept()
        else:
            super().mouseMoveEvent(event)
        window = self.window()
        if isinstance(window, PreviewWindow):
            window.show_position(self.world_at(event.position().toPoint()))


class PreviewWindow(QMainWindow):


    def __init__(
        self,
        map_dir: MapDirectory,
        *,
        size: int = 2048,
        package_roots: Sequence[str | Path] = (),
        recovered: bytes | None = None,
    ) -> None:
        super().__init__()
        self.map_dir = map_dir
        self._package_roots = tuple(package_roots)
        self.model_library = None
        location = f"{map_dir.package_name}/{map_dir.name}" if map_dir.package_name else str(map_dir.path)
        self.setWindowTitle(f"rwrmap 预览 — {location}[*]")
        self._camera_states = {}
        self._camera_preset = CAMERA_PRESETS[0]

        self._interactive = False
        self.recovery = None
        self._copied = []
        self._paste_number = 0
        objects = map_dir.load_objects()
        self._saved_svg = objects.document.raw
        if recovered is not None:
            from rwrmap.core.objects_svg import ObjectsSvg
            from rwrmap.core.svg_document import SvgDocument
            objects = ObjectsSvg(SvgDocument(recovered, map_dir.objects_svg_path))
            self.setWindowModified(recovered != self._saved_svg)
        self.model: SceneModel = build_scene(
            objects, world_size=map_dir.world_size or (1024.0, 1024.0)
        )
        terrain = render_terrain(map_dir, size=size, shading=True)
        self.scene = PreviewScene(self.model, pil_to_pixmap(terrain.image))
        self.scene.rebuild(mode=default_mode(map_dir.map_config.include_layers, self.model))


        self.session = EditSession(objects=objects)
        self.controller = EditController(session=self.session)
        self.overlay = SelectionOverlay(self.controller)
        self.overlay.set_bounds(self.scene.sceneRect())
        self.scene.addItem(self.overlay)

        self.view = MapView(self.scene)
        self.view.attach_edit_tool(EditTool(self.controller, self.overlay))
        self._edit_mode = False
        self._drag3d = False
        self._band3d = None
        # 3D 场景要的 desc / 模板 / 模型高度表，按需建、按变更增量更新
        self._descs = None
        self._templates = None
        self._mesh_heights = None
        self._view3d_stale = False
        # **2D 场景必须订阅变更**——不订阅的话，物件挪了但图上那个红白圆圈还留在

        self.session.subscribe(self._on_objects_changed)

        self.controller.subscribe_selection(self._on_selection_for_3d)
        self._refresh_selectable()
        self._build_shortcuts()
        self._terrain_image = terrain.image
        self._terrain_size = size
        self._terrain_overrides = {}
        self._live_heightmap = None
        self._report_cache: dict[str, int] | None = None

        self.stack = QStackedWidget()
        self.stack.addWidget(self.view)
        # **3D 视图必须在这里就建好，不能等用户点了再建**：QQuickWidget 要原生窗口，
        # 事后加进 widget 树会触发顶层窗口重建——表现为"点 3D 时程序像是退出又

        self._view3d = self._build_view3d()
        self.stack.addWidget(self._view3d)
        self.setCentralWidget(self.stack)
        self._build_sidebar()
        from PySide6.QtWidgets import QDockWidget
        from rwrmap.ui.terrain_shape_panel import TerrainShapePanel

        self.terrain_shapes = TerrainShapePanel(self)
        terrain_dock = QDockWidget("地形形状", self)
        terrain_dock.setWidget(self.terrain_shapes)
        terrain_dock.setObjectName("terrain.dock")
        terrain_dock.visibilityChanged.connect(self._terrain_visibility_changed)
        self.addDockWidget(Qt.RightDockWidgetArea, terrain_dock)
        terrain_dock.hide()
        self.menuBar().addAction(terrain_dock.toggleViewAction())
        self.menuBar().addAction("模型与资源包…", self._resource_dialog)
        self._build_edit_menu()
        if recovered is not None:
            self.terrain_shapes.changed_layers.update(
                layer.path[0] for layer in objects.root_layers
                if layer.path[0] == "height" or layer.path[0].startswith("alpha_"))
            self.terrain_shapes.refresh_preview()
        self._update_status()
        self.view.fitInView(self.scene.sceneRect(), Qt.KeepAspectRatio)
        screen = self.screen().availableGeometry()
        self.resize(min(1280, screen.width() - 32), min(900, screen.height() - 96))

    def _terrain_visibility_changed(self, visible):
        if not visible and self.terrain_shapes.drawing:
            self.terrain_shapes.cancel()
            self.statusBar().showMessage("地形面板关闭，已取消绘制", 3000)

    # -- 侧栏 -------------------------------------------------------------

    def _build_sidebar(self) -> None:
        from PySide6.QtWidgets import QDockWidget

        panel = QWidget()
        panel.setMinimumWidth(240)
        layout = QVBoxLayout(panel)

        world = self.map_dir.world_size or (0, 0)
        terrain = self.map_dir.terrain
        info = QLabel(
            f"世界 {world[0]:g}×{world[1]:g} m\n"
            f"MaxHeight {terrain.max_height or '?'} m\n"
            f"高度图 {terrain.page_size or '?'} px"
        )
        info.setStyleSheet("color:#888")
        layout.addWidget(info)

        layout.addWidget(QLabel("视图"))
        self.view_box = QComboBox()
        self.view_box.addItems(["2D 俯视", "3D"])
        self.view_box.currentIndexChanged.connect(self._on_view_changed)
        layout.addWidget(self.view_box)

        self.camera_box = QComboBox()
        for preset in CAMERA_PRESETS:
            self.camera_box.addItem(preset.label, preset)
        self.camera_box.currentIndexChanged.connect(self._on_camera_changed)
        self.camera_box.setEnabled(False)
        layout.addWidget(self.camera_box)
        identify(self.view_box, "view.mode", "地图视图")
        identify(self.camera_box, "view.camera", "3D 相机预设")
        reset = QPushButton("重置当前视图")
        identify(reset, "view.reset", reset.text())
        reset.clicked.connect(self.reset_view)
        layout.addWidget(reset)
        self.show_models = QCheckBox("显示真实模型")
        self.show_models.setChecked(True)
        identify(self.show_models, "models.enabled", self.show_models.text())
        self.show_models.toggled.connect(self._update_models)
        layout.addWidget(self.show_models)
        self.model_status = QLabel()
        self.model_status.setTextFormat(Qt.PlainText)
        self.model_status.setWordWrap(True)
        identify(self.model_status, "models.status", "真实模型加载统计")
        layout.addWidget(self.model_status)
        self._index_status()
        self.selection_status = QLabel("未选中")
        identify(self.selection_status, "editor.selection", "当前选中对象")
        self.selection_status.setTextFormat(Qt.PlainText)
        self.selection_status.setMinimumWidth(190)
        self.selection_status.setMaximumWidth(360)
        self.statusBar().addPermanentWidget(self.selection_status)
        self.controller.subscribe_selection(self._show_selection)

        modes = self.model.modes
        if modes:
            layout.addWidget(QLabel("游戏模式"))
            self.mode_box = QComboBox()
            self.mode_box.addItems(modes)
            current = self.scene.mode
            if current in modes:
                self.mode_box.setCurrentText(current)
            self.mode_box.currentTextChanged.connect(self._on_mode_changed)
            layout.addWidget(self.mode_box)

        layout.addWidget(QLabel("图层"))
        self.category_box = QWidget()
        self.category_layout = QVBoxLayout(self.category_box)
        self.category_layout.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidget(self.category_box)
        scroll.setWidgetResizable(True)
        layout.addWidget(scroll, 1)

        layout.addWidget(QLabel("编辑"))
        self.property_panel = PropertyPanel(
            self.controller,
            assets=AssetIndex.for_map(self.map_dir.package_dir, self._package_roots),
        )
        self.property_panel.edited.connect(
            lambda text: self.statusBar().showMessage(text, 4000)
        )
        layout.addWidget(self.property_panel, 1)

        layout.addWidget(QLabel("物件库（拖到地图上放置）"))
        self.palette_panel = PalettePanel(self.controller.palette())
        self.palette_panel.create_template_requested.connect(self._new_mesh_template)
        self.view.set_palette(self.palette_panel)
        layout.addWidget(self.palette_panel, 1)

        layout.addWidget(QLabel("地形层（改动实时反映到地表）"))
        self.terrain_panel = TerrainPanel(self.controller, self.map_dir)
        self.terrain_panel.changed.connect(self._refresh_terrain)
        layout.addWidget(self.terrain_panel, 1)

        layout.addWidget(QLabel("materials 其余配置（只读）"))
        self.materials_browser = MaterialsBrowser(self.controller)
        layout.addWidget(self.materials_browser, 1)

        layout.addWidget(QLabel("问题"))
        self.problem_panel = ProblemPanel(
            self.controller, self.map_dir, package_roots=self._package_roots
        )
        self.problem_panel.locate_requested.connect(self._locate_object)
        layout.addWidget(self.problem_panel, 1)

        self.edit_check = QCheckBox("编辑模式（选中/拖拽）")
        self.edit_check.toggled.connect(self._set_edit_mode)
        layout.addWidget(self.edit_check)

        self.snap_check = QCheckBox("网格吸附 1m")
        self.snap_check.setChecked(True)
        self.snap_check.toggled.connect(
            lambda on: setattr(self.controller.snap, "grid_enabled", on)
        )
        layout.addWidget(self.snap_check)

        self.angle_snap_check = QCheckBox("角度吸附 15°")
        self.angle_snap_check.setChecked(True)
        self.angle_snap_check.toggled.connect(
            lambda on: setattr(self.controller.snap, "angle_enabled", on)
        )
        layout.addWidget(self.angle_snap_check)

        terrain_check = QCheckBox("地形底图")
        terrain_check.setChecked(True)
        terrain_check.toggled.connect(self._set_terrain_visible)
        layout.addWidget(terrain_check)

        self._rebuild_category_checks()

        # **整个侧栏放进滚动区**。不放的话，属性面板与图层列表把侧栏的最小高度
        # 撑得很大，窗口就再也收不回去——表现为"拖上边缘往下没反应，往上拉窗口

        sidebar = QScrollArea()
        sidebar.setWidget(panel)
        sidebar.setWidgetResizable(True)
        sidebar.setMinimumWidth(260)

        dock = QDockWidget("显示", self)
        dock.setWidget(sidebar)
        dock.setFeatures(QDockWidget.NoDockWidgetFeatures)
        self.addDockWidget(Qt.LeftDockWidgetArea, dock)

    def _set_category_visible(self, category: str, visible: bool) -> None:
        """图层开关要**同时**作用于 2D 与 3D。"""
        self.scene.set_category_visible(category, visible)
        self._refresh_selectable()
        if self._view3d is not None:
            self._view3d.bridge.set_category_visible(category, visible)

    def _build_shortcuts(self) -> None:
        """Ctrl+S 保存 / Ctrl+Z 撤销 / Ctrl+Shift+Z 重做。"""
        from PySide6.QtGui import QKeySequence, QShortcut

        QShortcut(QKeySequence.Save, self, activated=self._save)
        QShortcut(QKeySequence.Undo, self, activated=lambda: self._history(undo=True))
        QShortcut(QKeySequence.Redo, self, activated=lambda: self._history(undo=False))
        QShortcut(QKeySequence("Ctrl+Shift+Z"), self,
                  activated=lambda: self._history(undo=False))

    def _build_edit_menu(self):
        menu = self.menuBar().addMenu("编辑")
        menu.addAction("保存 SVG    Ctrl+S", self._save)
        menu.addAction("保存并烘焙地形", self.terrain_shapes.save_bake)
        menu.addSeparator()
        self.undo_action = menu.addAction("撤销", lambda: self._history(undo=True))
        self.redo_action = menu.addAction("重做", lambda: self._history(undo=False))
        menu.addAction("操作历史…", self._show_history)
        menu.addAction("按物件 ID 定位…", self._find_object).setShortcut("Ctrl+F")
        menu.addSeparator()
        menu.addAction("复制选中物件", self._copy_objects).setShortcut("Ctrl+C")
        menu.addAction("粘贴物件", self._paste_objects).setShortcut("Ctrl+V")
        menu.addAction("复制并偏移", self._duplicate).setShortcut("Ctrl+D")
        menu.addAction("批量设置属性…", self._batch_property)
        menu.aboutToShow.connect(self._refresh_edit_menu)

    def _refresh_edit_menu(self):
        for action, label, name, key in (
            (self.undo_action, self.session.undo_label, "撤销", "Ctrl+Z"),
            (self.redo_action, self.session.redo_label, "重做", "Ctrl+Y"),
        ):
            action.setEnabled(bool(label))
            action.setText(f"{name} {label or ''}    {key}")

    def _show_history(self):
        from PySide6.QtWidgets import QDialog, QListWidget
        dialog = QDialog(self)
        dialog.setWindowTitle("操作历史 · 本次会话")
        dialog.resize(400, 360)
        items = QListWidget()
        identify(items, "edit.history", "撤销与重做历史")
        done, future = self.session.history_labels
        items.addItems(done + ["—— 当前位置 ——"] + [f"可重做 · {x}" for x in future])
        items.setCurrentRow(len(done))
        QVBoxLayout(dialog).addWidget(items)
        dialog.exec()
        dialog.deleteLater()

    def _copy_objects(self):
        from rwrmap.core.clipboard import capture
        try:
            self._copied = capture(self.session.objects, self.controller.selection)
        except ValueError as error:
            self.statusBar().showMessage(str(error), 5000)
            return False
        self._paste_number = 0
        self.statusBar().showMessage(f"复制了 {len(self._copied)} 个物件", 3000)
        return True

    def _duplicate(self):
        if self._copy_objects():
            self._paste_objects()

    def _paste_objects(self):
        from rwrmap.core.clipboard import Paste
        if not self._copied or self.terrain_shapes.drawing:
            self.statusBar().showMessage("请先结束绘制并复制物件", 3000)
            return
        try:
            change = self.session.execute(Paste(self._copied, 4 * (1 + self._paste_number),
                                                self.model.world_size))
        except ValueError as error:
            self.statusBar().showMessage(str(error), 5000)
            return
        self._paste_number += 1
        self.controller.select(change.added)
        self.overlay.update()
        self.statusBar().showMessage(f"已粘贴 {len(change.added)} 个物件，可一次撤销", 4000)

    def _batch_property(self):
        from PySide6.QtWidgets import QInputDialog
        from rwrmap.core.commands import MacroCommand, SetDescEntry

        ids = sorted(self.controller.selection)
        if not ids:
            self.statusBar().showMessage("请先选中物件", 3000)
            return
        common = set.intersection(*(set(self.session.objects.object_by_id(i).desc.to_dict()) for i in ids))
        common -= {"name", "id"}
        if not common:
            self.statusBar().showMessage("没有可以批量修改的共有属性", 4000)
            return
        key, ok = QInputDialog.getItem(self, "批量修改", "共有属性", sorted(common), 0, False)
        if not ok:
            return
        value, ok = QInputDialog.getText(self, f"修改 {len(ids)} 个物件", f"{key} 的新值")
        if not ok:
            return
        if not value.strip() or any(c in value for c in ";=\n\r"):
            self.statusBar().showMessage("请输入一个有效属性值", 4000)
            return
        try:
            self.session.execute(MacroCommand([SetDescEntry(i, key, value) for i in ids], "批量改属性"))
        except ValueError as error:
            self.statusBar().showMessage(str(error), 5000)

    def enable_recovery(self, recovery):
        self._interactive = True
        self.recovery = recovery
        self._snapshot_timer = QTimer(self)
        self._snapshot_timer.setInterval(15000)
        self._snapshot_timer.setSingleShot(True)
        self._snapshot_timer.timeout.connect(self._snapshot)
        if recovery is None:
            self.statusBar().showMessage("保留旧快照，本次自动恢复已暂停。请及时手动保存。")

    def _snapshot(self):
        if self.recovery:
            try:
                self.recovery.save(self._saved_svg, self.session.objects.document.to_bytes())
            except (OSError, ValueError) as error:
                self.statusBar().showMessage(f"恢复快照写入失败：{error}", 8000)

    def closeEvent(self, event):
        from PySide6.QtWidgets import QMessageBox
        if self._interactive and self.isWindowModified():
            self._snapshot()
            answer = QMessageBox.question(self, "尚未保存",
                "保存当前 SVG？地形 PNG 需通过「保存并烘焙地形」写入。放弃将清除本次恢复快照。",
                QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel, QMessageBox.Cancel)
            if answer == QMessageBox.Cancel or (answer == QMessageBox.Save and not self._save()):
                event.ignore()
                return
        if self.recovery:
            try:
                self.recovery.clear()
            except OSError as error:
                self.statusBar().showMessage(f"快照清理失败：{error}", 5000)
        super().closeEvent(event)

    def _save(self, *, outputs=None) -> bool:
        # 撤销回打开时的字节，也可能与上次已保存的磁盘内容不同。
        try:
            disk = self.map_dir.objects_svg_path.read_bytes()
        except OSError as error:
            self.statusBar().showMessage(f"无法检查磁盘版本：{error}", 8000)
            return False
        if disk != self._saved_svg:
            self.statusBar().showMessage("磁盘 SVG 已被外部修改，已阻止覆盖。请保留快照并重新打开。", 8000)
            return False
        if not outputs and disk == self.session.objects.document.to_bytes():
            self.statusBar().showMessage("没有改动，不用保存", 3000)
            return True
        self.problem_panel.run_full()  # 保存前全量校验一次
        if not self._confirm_wall_overshoots():
            self.statusBar().showMessage("已取消保存", 3000)
            return False
        try:
            from rwrmap.core.recovery import commit_map
            target = self.map_dir.objects_svg_path
            commit_map(target, self._saved_svg, self.session.objects.document.to_bytes(), outputs)
        except Exception as error:  # 写盘失败要说清楚，不能静默
            self.statusBar().showMessage(f"保存失败：{error}", 8000)
            return False
        self._saved_svg = self.session.objects.document.to_bytes()
        self.setWindowModified(False)
        self._snapshot()
        self.statusBar().showMessage(f"已保存 {target.name}", 5000)
        return True

    def _confirm_wall_overshoots(self) -> bool:
        """保存前检查本次编辑碰过的墙有没有绕圈段（尖刺/折返/平行墙）。

        **只查本次编辑碰过的**——地图里原有的装饰折返（如 edelweiss 手绘墙）
        不该每次保存都弹窗。有问题就弹确认框，用户可以坚持保存或回去改。
        """
        from PySide6.QtWidgets import QMessageBox

        bad = []
        for object_id in self.session.touched_ids:
            obj = self.session.objects.object_by_id(object_id)
            if obj is None or obj.tag != "path":
                continue
            if self.controller.overshooting_path_segments(object_id):
                bad.append(object_id)
        if not bad:
            return True
        # 顺手选中第一条并定位，红色段就在眼前
        self._locate_object(bad[0])
        names = "、".join(bad[:5]) + ("…" if len(bad) > 5 else "")
        answer = QMessageBox.warning(
            self,
            "墙有绕圈的段",
            f"这 {len(bad)} 条墙有绕了一大圈的段（已在图中标红）：\n{names}\n\n"
            "游戏里会显示成贴在一起的平行墙或一根尖刺——多半是拖节点/手柄时误拖出来的。\n"
            "仍然保存吗？",
            QMessageBox.Save | QMessageBox.Cancel,
            QMessageBox.Cancel,
        )
        return answer == QMessageBox.Save

    def _history(self, *, undo: bool) -> None:
        change = self.session.undo() if undo else self.session.redo()
        if change is None:
            self.statusBar().showMessage("没有可撤销/重做的操作", 2000)
            return
        self.controller.invalidate_index()
        self.overlay.update()
        self.statusBar().showMessage(
            ("已撤销 " if undo else "已重做 ") + ", ".join(change.object_ids), 3000
        )

    def _on_objects_changed(self, change) -> None:
        """物件变了：只重算动过的那几个 Shape，只重建受影响的类别。"""
        self.setWindowModified(self.session.objects.document.to_bytes() != self._saved_svg)
        if self.recovery and not self._snapshot_timer.isActive():
            self._snapshot_timer.start()
        ids = change.object_ids
        if not ids:
            return
        if hasattr(self, "palette_panel") and (change.added or change.removed):
            self.palette_panel.set_items(self.controller.palette())
            self.materials_browser.reload()
        self._refresh_scene_caches(ids)
        touched = rebuild_shapes(self.model, self.session.objects, ids)
        if touched:
            self.scene.rebuild_categories(touched)
            self._rebuild_category_checks()
        self._refresh_selectable()
        self.overlay.update()
        # 3D 是按类别实例化建的。正在看 3D（在里面编辑）就当场按类别重建；
        # 在 2D 里编辑时只标脏，切过去时再一次性重建，省得每一步都重灌缓冲
        if self._view3d is not None and self.stack.currentWidget() is self._view3d:
            self._rebuild_view3d_categories(touched)
            self._rebuild_category_checks()
        else:
            self._view3d_stale = True

    def _index_status(self):
        assets = AssetIndex.for_map(self.map_dir.package_dir, self._package_roots)
        count = len(assets.mesh_files)
        self.model_status.setText(f"已索引 {count} 个模型，进入 3D 时按需加载。" if count
                                  else "未找到模型。请在「模型与资源包」添加游戏目录。")

    def _resource_dialog(self):
        from rwrmap.ui.resources import ResourceDialog
        dialog = ResourceDialog(self)
        dialog.exec()
        dialog.deleteLater()

    def set_package_roots(self, roots):
        from rwrmap.core.asset_index import clear_index_cache

        clear_index_cache()
        self._package_roots = tuple(roots)
        self._mesh_heights = None
        self.model_library = None
        self.property_panel._assets = AssetIndex.for_map(self.map_dir.package_dir, roots)
        self.problem_panel._package_roots = tuple(roots)
        self._report_cache = None
        self._index_status()
        self._view3d_stale = True
        if self.stack.currentWidget() is self._view3d:
            self._rebuild_view3d_if_stale()
        self._update_status()

    def _update_models(self, checked=None, *, categories=None):
        from PySide6.QtCore import QStandardPaths
        from rwrmap.core.models import MeshLibrary

        if self.stack.currentWidget() is not self._view3d:
            return
        bridge = self._view3d.bridge
        if not self.show_models.isChecked():
            bridge.update_models(None, {}, {})
            self.model_status.setText("已关闭真实模型，使用占位体。")
            return
        assets = AssetIndex.for_map(self.map_dir.package_dir, self._package_roots)
        if self.model_library is None:
            import os
            base = QStandardPaths.writableLocation(QStandardPaths.GenericCacheLocation)
            cache = os.environ.get("RWRMAP_MODEL_CACHE") or Path(base) / "rwrmap" / "models"
            self.model_library = MeshLibrary(assets, cache)
        bridge.update_models(self.model_library, self._descs, self._templates, self.session.objects, categories)
        trees = len(bridge._instancings["tree"].boxes) if "tree" in bridge._instancings else 0
        buildings = len(bridge._instancings["building"].boxes) if "building" in bridge._instancings else 0
        absent = set().union(*(bridge.scenery[k].missing for k in ("tree", "building")))
        models = bridge.models
        info = "、".join(f"{reason} {n}" for reason, n in models.reasons.items())
        if absent:
            info += ("、" if info else "") + f"程序化材质缺图 {len(absent)} 种"
        self.model_status.setText(f"程序化预览 · 建筑 {buildings} · 树木 {trees}\n"
                                  f"道具网格 {models.count} · 缺失占位 {len(models.missing)} · 其他图元 {models.non_mesh}" +
                                  (f"（{info}）" if info else ""))
        if self.model_library.errors:
            self.model_status.setText(self.model_status.text() + "\n" +
                                      next(iter(self.model_library.errors.values()))[:120])
        self.model_status.setToolTip("\n".join(f"{k} · {v}" for k, v in list(models.missing.items())[:20]))

    def _new_mesh_template(self) -> None:
        """从物件库创建定义；窗口共享控制器负责通知、保存与撤销。"""
        from rwrmap.ui.mesh_template_dialog import MeshTemplateDialog

        dialog = MeshTemplateDialog(
            self.controller,
            AssetIndex.for_map(self.map_dir.package_dir, self._package_roots), self,
        )
        dialog.exec()

    def _find_object(self):
        from PySide6.QtWidgets import QInputDialog, QLineEdit

        if self.terrain_shapes.drawing:
            self.statusBar().showMessage("请先完成绘制或按 Esc 取消。", 4000)
            return
        dialog = QInputDialog(self)
        dialog.setWindowTitle("定位物件")
        dialog.setLabelText("物件 ID（精确匹配，留空定位单选物件）")
        dialog.setOkButtonText("定位")
        dialog.setCancelButtonText("取消")
        dialog.setTextValue("")
        identify(dialog.findChild(QLineEdit), "editor.find.id", "物件 ID")
        if not dialog.exec():
            return
        target = dialog.textValue().strip()
        if not target and len(self.controller.selection) == 1:
            target = next(iter(self.controller.selection))
        if not target or target not in (self.controller.selectable_ids or ()):
            self.statusBar().showMessage("当前图层和模式中找不到此 ID，请检查输入和可见性。", 5000)
            return
        self._locate_object(target, focus=True)

    def _locate_object(self, object_id: str, *, focus=False) -> None:
        """问题面板点一条 → 选中并把视图移过去。"""
        obj = self.session.objects.object_by_id(object_id)
        if obj is None:
            self.statusBar().showMessage(f"物件 {object_id} 已不存在", 3000)
            return
        if not self.edit_check.isChecked():
            self.edit_check.setChecked(True)  # 没开编辑模式就先开，否则选中框不显示
        self.controller.select([object_id])
        x, y = obj.world_center
        if self._view3d is not None and self.stack.currentWidget() is self._view3d:
            from PySide6.QtGui import QVector3D

            root = self._view3d.rootObject()
            if root is not None:
                root.setProperty("pivotCenter", QVector3D(x, self._height_sampler(x, y), y))
                if focus:
                    prop = "viewSpan" if self._camera_preset.orthographic else "orbitDistance"
                    root.setProperty(prop, 80.0)
        else:
            if focus:
                from PySide6.QtCore import QRectF

                self.view.fitInView(QRectF(world_to_scene(x-40, y-40), world_to_scene(x+40, y+40)),
                                    Qt.KeepAspectRatio)
                self.view._sync_pick_tolerance()
            self.view.centerOn(world_to_scene(x, y))
        self.statusBar().showMessage(f"定位到 {object_id}", 3000)

    def _refresh_selectable(self) -> None:
        """把"当前模式下、且所属图层开着"的物件交给控制器当作可选范围。

        不做这一步就会点中画面上根本没画的东西（见 edit_controller.selectable_ids
        的注释：一个 199×195m 的隐藏基地矩形能挡住大半张图）。
        """
        hidden = {
            name for name, layer in self.scene.layers.items()
            if not layer.item.isVisible()
        }
        visible_ids = {
            shape.object_id
            for shape in self.model.filtered(mode=self.scene.mode)
            if shape.object_id and shape.category not in hidden
        }
        self.controller.set_selectable(visible_ids)
        self.overlay.update()

    def _set_edit_mode(self, enabled: bool) -> None:
        """编辑模式开着时左键用来选中/拖拽，关掉时恢复成拖动画布。"""
        # 3D 那边也要问这个状态，记在窗口上——不能去读复选框，
        # 代码里直接调本方法时复选框并不会跟着变
        self._edit_mode = bool(enabled)
        self._cancel_3d_interaction()
        self.view.set_edit_mode(enabled)
        if not enabled:
            if hasattr(self, "terrain_shapes"):
                self.terrain_shapes.cancel()
            self.controller.clear_selection()
        self.overlay.setVisible(enabled)
        self.overlay.update()
        self._update_status()

    def _refresh_terrain(self) -> None:
        """地形层改了：用当前（未保存的）层声明重新合成地表，2D/3D 一起换。"""
        layers = self.controller.terrain_layers()
        terrain = render_terrain(
            self.map_dir, size=self._terrain_size, shading=True, layers=layers,
            images=self._terrain_overrides,
        )
        self._height_sampler = make_height_sampler(self.map_dir, heightmap=self._live_heightmap)
        self._terrain_image = terrain.image
        self.scene.set_terrain_image(pil_to_pixmap(terrain.image))
        self._view3d_stale = True  # 3D 切过去时用新贴图重建
        self.statusBar().showMessage("地表已按新地形层刷新", 3000)

    def _set_terrain_visible(self, visible: bool) -> None:
        self.scene.set_terrain_visible(visible)
        if self._view3d is not None:
            self._view3d.bridge.set_terrain_visible(visible)

    def _rebuild_category_checks(self) -> None:
        while self.category_layout.count():
            item = self.category_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for category, layer in sorted(
            self.scene.layers.items(), key=lambda kv: -kv[1].item.zValue()
        ):
            check = QCheckBox(f"{layer.label}（{layer.count}）")
            # 勾选框要反映图元的**实际**可见性，不能一律 True——
            # 烘焙专用图层默认是关的，勾选框显示成开的会对不上
            check.setChecked(layer.item.isVisible())
            check.toggled.connect(
                lambda visible, name=category: self._set_category_visible(name, visible)
            )
            self.category_layout.addWidget(check)
        self.category_layout.addStretch(1)

    # -- 交互 -------------------------------------------------------------

    def _build_view3d(self):
        """建 3D 视图。**只在窗口构造时与切模式时调用**，见 __init__ 的注释。"""
        from rwrmap.ui.view3d import Scene3DBridge, Scene3DWidget

        # 场景数据取自**会话里**的物件而不是重新读盘（见 _view3d_scene_args）：
        # 编辑过但没保存的 desc（如改了 height）也要在 3D 里生效
        # 高度采样器要读整张高度图，建一次留着——3D 拾取每次点击都要用它步进射线
        if getattr(self, "_height_sampler", None) is None:
            self._height_sampler = make_height_sampler(self.map_dir)

        scene3d = build_scene3d(self.model, **self._view3d_scene_args())
        bridge = Scene3DBridge(
            scene3d, build_terrain_mesh(self.map_dir, heightmap=getattr(self, "_live_heightmap", None)),
            self._terrain_image
        )
        widget = Scene3DWidget(bridge)

        bridge.pickRequested.connect(self._on_3d_pick)
        bridge.strokeCanceled.connect(self._abort_terrain_stroke)

        bridge.set_edit_hooks(
            begin_drag=self._begin_3d_drag,
            update_drag=self._update_3d_drag,
            end_drag=self._end_3d_drag,
        )
        widget.set_key_hook(self._on_3d_key)
        widget.set_drop_hook(self._on_3d_drop)
        bridge.set_selection(self.controller.selection)
        return widget

    def _view3d_scene_args(self) -> dict:
        """建 3D 场景要的那几样东西，建整份和按类别重建共用一份。"""
        from rwrmap.core.mesh_bounds import MeshHeights

        objects = self.session.objects
        if self._descs is None:
            self._descs = {o.id: o.desc.to_dict() for o in objects.objects if o.id}
        if self._templates is None:
            self._templates = template_index(objects)
        if self._mesh_heights is None:
            self._mesh_heights = MeshHeights(
                AssetIndex.for_map(self.map_dir.package_dir, self._package_roots)
            )
        return dict(
            descs=self._descs,
            templates=self._templates,
            sample_height=self._height_sampler,
            mode=self.scene.mode,
            mesh_height=self._mesh_heights,
        )

    def _refresh_scene_caches(self, ids) -> None:
        """按变更过的 id 就地更新 desc 表；动到 materials 才重算模板表。"""
        objects = self.session.objects
        for object_id in ids:
            obj = objects.object_by_id(object_id)
            if obj is None:
                # 删掉的可能正是一条模板定义，模板表只能整表重算
                if self._descs is not None:
                    self._descs.pop(object_id, None)
                self._templates = None
                continue
            if self._descs is not None:
                self._descs[object_id] = obj.desc.to_dict()
            layer = getattr(obj, "layer", None)
            path = getattr(layer, "path", ()) if layer is not None else ()
            if path and path[0].strip().lower() == "materials":
                self._templates = None

    def _rebuild_view3d_categories(self, categories) -> None:

        from rwrmap.core.scene3d import iter_boxes

        view = self._view3d
        if view is None or not categories:
            return
        wanted = set(categories)
        scene3d = build_scene3d(self.model, categories=wanted, **self._view3d_scene_args())
        grouped: dict[str, list] = {category: [] for category in wanted}
        for box in iter_boxes(scene3d):
            grouped.setdefault(box.category, []).append(box)
        for category, boxes in grouped.items():
            view.bridge.rebuild_category(category, boxes)
        if wanted & {"prop", "tree", "building"}:
            self._update_models(categories=wanted)

    def _show_selection(self, selection):
        if len(selection) == 1:
            oid = next(iter(selection))
            obj = self.session.objects.object_by_id(oid)
            text = f"{obj.layer.label} · {oid}" if obj else oid
        else:
            text = f"已选 {len(selection)} 个对象" if selection else "未选中"
        self.selection_status.setText(text)
        self.selection_status.setToolTip(text)
        if len(selection) == 1 and self._view3d and self._view3d.bridge.models:
            reason = self._view3d.bridge.models.missing.get(oid)
            if reason:
                self.statusBar().showMessage(f"{oid} · {reason}", 6000)

    def _on_selection_for_3d(self, selection) -> None:
        """选中集变化 → 3D 高亮同步（2D/3D 双向一致）。"""
        if self._view3d is not None:
            self._view3d.bridge.set_selection(selection)

    def _camera_rig(self):
        """读 3D 视图**实时**的相机状态，装成无头可算的 :class:`CameraRig`。

        必须读实时值：用户缩放/平移/旋转过之后 span/pivot/yaw/pitch 全变了，
        拿预设默认值算出来的射线会指向别处。
        """
        from rwrmap.core.pick3d import CameraRig

        view = self._view3d
        if view is None:
            return None
        root = view.rootObject()
        if root is None:
            return None
        width, height = view.width(), view.height()
        if width <= 0 or height <= 0:
            return None
        from rwrmap.ui.view3d import QML_FIELD_OF_VIEW as field_of_view

        pivot = root.property("pivotCenter")
        return CameraRig(
            viewport=(width, height),
            pivot=(pivot.x(), pivot.y(), pivot.z()),
            pitch_deg=float(root.property("orbitPitch") or 0.0),
            yaw_deg=float(root.property("orbitYaw") or 0.0),
            distance=float(root.property("orbitDistance") or 0.0),
            orthographic=bool(view.bridge.orthographic),
            span=float(root.property("viewSpan") or 1.0),
            fov_deg=field_of_view,
        )

    def _world_at_pixel(self, pixel_x: float, pixel_y: float):
        """3D 视口像素 → 地面上的世界坐标（放置/拖动落点）。"""
        from rwrmap.core.pick3d import ground_point

        rig = self._camera_rig()
        if rig is None:
            return None
        return ground_point(
            rig,
            pixel_x,
            pixel_y,
            self._height_sampler,
            self.map_dir.world_size or (1024.0, 1024.0),
            max_height=self.map_dir.terrain.max_height or 25.0,
        )

    def _on_3d_pick(self, pixel_x: float, pixel_y: float, modifiers: int) -> None:
        """3D 点击拾取：光标射线先打盒子，打不中再落到地面走 2D 那套命中测试。"""
        from PySide6.QtCore import Qt

        from rwrmap.core.pick3d import pick_object_id

        rig = self._camera_rig()
        log = logging.getLogger(__name__)
        log.debug("[3D pick] pixel=(%.1f, %.1f) camera=%s", pixel_x, pixel_y, rig)
        if rig is None:
            return
        # modifiers 从 QML 信号来本就是 int；Qt 枚举取整用 .value（PySide6 6.x）
        shift = int(modifiers) & Qt.ShiftModifier.value
        mode = "toggle" if shift else "replace"

        allowed = self.controller.selectable_ids
        padding = min(PICK_SLOP_PX * rig.meters_per_pixel(), MAX_PICK_PADDING_M)
        hit = pick_object_id(
            rig, pixel_x, pixel_y, self._view3d.bridge.visible_boxes(), padding=padding
        )
        if hit is not None and (allowed is None or hit in allowed):
            log.debug("[3D pick] hit=%s mode=%s", hit, mode)
            self.controller.select([hit], mode)
            return
        ground = self._world_at_pixel(pixel_x, pixel_y)
        if ground is None:
            if mode == "replace":
                self.controller.clear_selection()
            return
        selected = self.controller.select_at(*ground, mode=mode)
        log.debug("[3D pick] ground=%s selection=%s", ground, selected)


    def _pick_3d(self, pixel_x: float, pixel_y: float) -> str | None:
        """光标下可选中的物件 id（已按类别可见性与可选范围过滤）。"""
        from rwrmap.core.pick3d import pick_object_id

        rig = self._camera_rig()
        if rig is None:
            return None
        padding = min(PICK_SLOP_PX * rig.meters_per_pixel(), MAX_PICK_PADDING_M)
        hit = pick_object_id(
            rig, pixel_x, pixel_y, self._view3d.bridge.visible_boxes(), padding=padding
        )
        allowed = self.controller.selectable_ids
        if hit is None or (allowed is not None and hit not in allowed):
            return None
        return hit

    def _top_view_locked(self) -> bool:
        """当前是不是"顶视正交"——框选只在这个预设下抢左键。

        转过角度之后左键要留给相机（3D 里没它就没法用），而顶视正交本就是
        "和 2D 等效"的那一档，橡皮筋多选在这里才说得通。
        """
        rig = self._camera_rig()
        return rig is not None and rig.orthographic and abs(rig.pitch_deg + 90.0) < 1.0

    def _begin_3d_drag(self, pixel_x: float, pixel_y: float, modifiers: int) -> int:
        """QML 按下左键时问：这一下归谁（相机 / 拖物件 / 框选）。

        按在可选物件上 = 拖物件；顶视正交下按在空白处 = 框选；其余一律让给相机——
        3D 里转视角比在 2D 里平移常用得多，抢了它整个视图就不好用了。
        """
        from PySide6.QtCore import Qt

        from rwrmap.ui.view3d import DRAG_BAND, DRAG_CAMERA, DRAG_OBJECT

        if not self._edit_mode or self._view3d is None:
            return DRAG_CAMERA
        if self.terrain_shapes.drawing:
            self.terrain_shapes.abort_stroke()
            self._terrain_point_3d(pixel_x, pixel_y)
            return 3  # 地形工具独占左键，松手不再触发物件拾取
        self._band3d = None
        additive = bool(int(modifiers) & Qt.ShiftModifier.value)
        hit = self._pick_3d(pixel_x, pixel_y)
        if hit is None:
            if not self._top_view_locked():
                return DRAG_CAMERA
            self._band3d = [(pixel_x, pixel_y), (pixel_x, pixel_y), additive]
            return DRAG_BAND
        if hit not in self.controller.selection:
            self.controller.select([hit], mode="add" if additive else "replace")
        elif additive:
            # Shift 点已选中的物件 = 取消选中（与 2D 的 EditTool.press 同一支）
            self.controller.select([hit], mode="toggle")
        ground = self._world_at_pixel(pixel_x, pixel_y)
        if ground is None or not self.controller.selection:
            return DRAG_CAMERA
        self.controller.begin_drag(*ground)
        self._drag3d = True
        return DRAG_OBJECT

    def _abort_terrain_stroke(self):
        if hasattr(self, "terrain_shapes") and self.sender() is self._view3d.bridge:
            self.terrain_shapes.abort_stroke()

    def _terrain_point_3d(self, x, y):
        ground = self._world_at_pixel(x, y)
        if ground is None:
            self.terrain_shapes.message.setText("请在地图范围内落笔。")
            return
        self.terrain_shapes.add_point(ground)
        root = self._view3d.rootObject()
        if root is not None:
            root.appendTerrainPoint(ground[0], self._height_sampler(*ground), ground[1])

    def _update_3d_drag(self, pixel_x: float, pixel_y: float) -> None:
        """拖拽中：只算位移并让 3D 里的实例跟着走，**不动文档**（与 2D 一致）。"""
        if self.terrain_shapes.drawing:
            if self.terrain_shapes.brushing:
                self._terrain_point_3d(pixel_x, pixel_y)
            return
        if getattr(self, "_band3d", None) is not None:
            self._band3d[1] = (pixel_x, pixel_y)
            return
        if not getattr(self, "_drag3d", False):
            return
        ground = self._world_at_pixel(pixel_x, pixel_y)
        if ground is None:
            return
        dx, dy = self.controller.update_drag(*ground)
        self._view3d.bridge.preview_offset(self.controller.selection, dx, dy)
        self.overlay.update()

    def _end_3d_drag(self, commit: bool) -> None:
        """松手：提交成一步撤销；预览偏移由随后的按类别重建冲掉。"""
        if self.terrain_shapes.drawing:
            self.terrain_shapes.finish_brush()
            return
        if getattr(self, "_band3d", None) is not None:
            band, self._band3d = self._band3d, None
            if commit:
                self._select_in_band(*band)
            return
        if not getattr(self, "_drag3d", False):
            return
        self._drag3d = False
        selection = set(self.controller.selection)
        try:
            if commit:
                moved = self.controller.commit_drag()
                if moved != (0.0, 0.0):
                    self.statusBar().showMessage(
                        f"移动 {len(selection)} 个物件 Δ({moved[0]:.2f}, {moved[1]:.2f}) m", 3000
                    )
            else:
                self.controller.cancel_drag()
        finally:
            # 没有真正改到文档时（零位移 / 取消）不会有重建，这里手动把预览撤回去
            self._view3d.bridge.preview_offset((), 0.0, 0.0)
            self.overlay.update()

    def _select_in_band(self, start, end, additive: bool) -> None:
        """框选：把屏幕上的矩形四角投到地面，取它们的世界包围盒。

        偏航不为 0 时屏幕矩形在世界里是斜的，这里按包围盒算 ⇒ **可能多选到边角上
        的物件**。顶视正交下这点误差换来的是和 2D 一致的操作，划算；真要精确就
        把视图摆正（yaw=0）。
        """
        corners = [
            self._world_at_pixel(x, y)
            for x, y in (
                (start[0], start[1]), (end[0], start[1]),
                (end[0], end[1]), (start[0], end[1]),
            )
        ]
        points = [point for point in corners if point is not None]
        if len(points) < 2:
            return
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        picked = self.controller.objects_in_rect(min(xs), min(ys), max(xs), max(ys))
        self.controller.select(picked, mode="add" if additive else "replace")
        if picked:
            self.statusBar().showMessage(f"框选中 {len(picked)} 个物件", 3000)

    def _on_3d_key(self, key: int, modifiers: int) -> bool:
        """3D 视图里的键盘：Delete 删除、方向键微调、``[`` ``]`` 旋转、Esc 取消。

        方向键按**屏幕方向**微调：相机转过之后还按世界 +x/+y 走的话，
        按"右"物件却往斜上方跑（3D 里这点比 2D 明显得多）。
        """
        from PySide6.QtCore import Qt

        if not self._edit_mode:
            return False
        if self.terrain_shapes.key(key):
            return True
        if key == Qt.Key_Escape:
            if getattr(self, "_drag3d", False):
                self._end_3d_drag(False)
            else:
                self.controller.clear_selection()
            return True
        if not self.controller.selection:
            return False
        if key in (Qt.Key_Delete, Qt.Key_Backspace):
            removed = self.controller.delete_selection()
            if removed:
                self.statusBar().showMessage(f"删除了 {len(removed)} 个物件（可撤销）", 3000)
            return True
        if key in (Qt.Key_BracketLeft, Qt.Key_BracketRight):
            step = self.controller.snap.angle_deg or 15.0
            self.controller.rotate_selection(-step if key == Qt.Key_BracketLeft else step)
            return True
        steps = {
            Qt.Key_Left: (-1.0, 0.0), Qt.Key_Right: (1.0, 0.0),
            Qt.Key_Up: (0.0, -1.0), Qt.Key_Down: (0.0, 1.0),
        }
        if key in steps:
            rig = self._camera_rig()
            if rig is None:
                return False
            screen_x, screen_y = steps[key]
            right, up, back = rig.basis
            # 屏幕"上"落到地面上的方向：取相机上方向在水平面的投影。
            # **不能用视线的水平投影**——正俯视（pitch=-90，也就是默认预设）时
            # 视线是垂直向下的，水平投影为零，上下方向键会整个失灵
            forward = (up[0], up[2])
            if math.hypot(*forward) < 1e-6:
                forward = (-back[0], -back[2])
            length = math.hypot(*forward) or 1.0
            forward = (forward[0] / length, forward[1] / length)
            grid = self.controller.snap.grid_m or 1.0
            dx = (right[0] * screen_x + forward[0] * -screen_y) * grid
            dy = (right[2] * screen_x + forward[1] * -screen_y) * grid
            self.controller.nudge(dx, dy)
            return True
        return False

    def _on_3d_drop(self, mime, pixel_x: float, pixel_y: float) -> bool:
        """物件库拖进 3D：落到光标下的地面上（2D 那边是拖进画布）。"""
        from rwrmap.ui.palette_panel import PALETTE_MIME

        if not self._edit_mode:
            return False
        if mime is None or not mime.hasFormat(PALETTE_MIME):
            return False
        item = self.palette_panel.item_at(int(bytes(mime.data(PALETTE_MIME)).decode()))
        if item is None:
            return False
        world = self._world_at_pixel(pixel_x, pixel_y)
        if world is None:
            self.statusBar().showMessage("放在地图之外了，没有落点", 3000)
            return False
        try:
            object_id = self.controller.place_at(item, *world, mode=self.scene.mode)
        except ValueError as error:
            self.statusBar().showMessage(f"放置失败：{error}", 5000)
            return False
        self.controller.select([object_id])
        self.statusBar().showMessage(f"放下 {item.name}（{object_id}）", 3000)
        return True

    def _rebuild_view3d_if_stale(self) -> None:
        """3D 视图按类别实例化建成，编辑后延迟到"真的要看"时才重建。"""
        if not self._view3d_stale or self._view3d is None:
            return
        old = self._view3d
        was_active = self.stack.currentWidget() is old
        self._remember_camera()
        self._view3d = self._build_view3d()
        self._restore_camera(self._camera_preset)
        self.stack.insertWidget(self.stack.indexOf(old), self._view3d)
        self.stack.removeWidget(old)
        if was_active:
            self.stack.setCurrentWidget(self._view3d)
            self._update_models()
        old.deleteLater()
        self._view3d_stale = False

    def _cancel_3d_interaction(self) -> None:
        """切视图 / 切模式 / 关编辑时，把进行中的 3D 拖拽或框选收干净。

        不收的话 `EditController` 会一直停在"拖拽中"，下次 `begin_drag` 前的
        `update_drag` 会抛"没有正在进行的拖拽"——2D 那边踩过同款（见 EditTool.release
        的 try/finally 注释）。
        """
        if getattr(self, "_drag3d", False) or getattr(self, "_band3d", None) is not None:
            self._end_3d_drag(False)

    def _on_view_changed(self, index: int) -> None:
        if hasattr(self, "terrain_shapes"):
            self.terrain_shapes.cancel()
            if self.terrain_shapes.timer.isActive():
                self.terrain_shapes.refresh_preview()
        self._cancel_3d_interaction()
        if index == 1:
            self._rebuild_view3d_if_stale()
            self.stack.setCurrentWidget(self._view3d)
            self.camera_box.setEnabled(True)
            self._update_models()
        else:
            self.stack.setCurrentWidget(self.view)
            self.camera_box.setEnabled(False)
        self._update_status()

    def _remember_camera(self):
        root = self._view3d.rootObject()
        if root is not None:
            self._camera_states[self._camera_preset.key] = {
                name: root.property(name) for name in
                ("pivotCenter", "orbitPitch", "orbitYaw", "orbitDistance", "viewSpan")
            }

    def _restore_camera(self, preset):
        old = self._camera_preset
        previous = self._camera_states.get(old.key)
        self._camera_preset = preset
        self._view3d.apply_preset(preset)
        root = self._view3d.rootObject()
        if root is None:
            return
        saved = self._camera_states.get(preset.key)
        if saved:
            for name, value in saved.items():
                root.setProperty(name, value)
        elif previous:
            # 首次进入新预设沿用关注点和缩放比例，保留新预设自己的视角与俯仰锁。
            root.setProperty("pivotCenter", previous["pivotCenter"])
            prop = "viewSpan" if old.orthographic else "orbitDistance"
            factor = old.span_factor if old.orthographic else old.distance_factor
            zoom = previous[prop] / (self._view3d.bridge.worldSize * factor)
            new_prop = "viewSpan" if preset.orthographic else "orbitDistance"
            limit = self._view3d.bridge.worldSize * (4 if preset.orthographic else 6)
            root.setProperty(new_prop, max(20, min(limit, root.property(new_prop) * zoom)))

    def _on_camera_changed(self, index: int) -> None:
        preset = self.camera_box.itemData(index)
        if self._view3d is not None and preset is not None:
            self._remember_camera()
            self._restore_camera(preset)

    def reset_view(self):
        if self.stack.currentWidget() is self._view3d:
            self._view3d.apply_preset(self._camera_preset)
        else:
            self.view.fitInView(self.scene.sceneRect(), Qt.KeepAspectRatio)
            self.view._sync_pick_tolerance()

    def _on_mode_changed(self, mode: str) -> None:
        self._cancel_3d_interaction()
        self.scene.rebuild(mode=mode)
        self._rebuild_category_checks()
        # rebuild 会清掉场景里的图元，覆盖层要放回去；可选范围也跟着模式变
        if self.overlay.scene() is not self.scene:
            self.scene.addItem(self.overlay)
        self._refresh_selectable()
        # 3D 场景是按模式建的，换模式就得重建
        if self._view3d is not None:
            self._view3d_stale = True
            self._rebuild_view3d_if_stale()
        self._update_status()

    def _report_counts(self) -> dict[str, int]:
        """校验结果按地图缓存。"""
        if self._report_cache is None:
            self._report_cache = check_map(
                self.map_dir, extra_package_roots=self._package_roots
            ).counts()
        return self._report_cache

    def _update_status(self) -> None:
        drawn = sum(layer.count for layer in self.scene.layers.values())
        counts = self._report_counts()
        view_name = "3D" if self.stack.currentWidget() is self._view3d else "2D"
        self.statusBar().showMessage(
            f"{view_name}｜模式 {self.scene.mode or '-'}｜"
            f"图元 {drawn}/{len(self.model.shapes)}｜"
            f"校验 错误 {counts['error']} / 警告 {counts['warning']} / 提示 {counts['info']}"
        )

    def show_position(self, world: QPointF) -> None:
        self.statusBar().showMessage(
            f"世界坐标 ({world.x():.1f}, {world.y():.1f}) m", 2000
        )


def main(argv: list[str] | None = None) -> int:
    """独立启动预览窗口。"""
    force_d3d11()
    args = list(sys.argv[1:] if argv is None else argv)
    roots = [args[i + 1] for i, a in enumerate(args) if a == "--packages" and i + 1 < len(args)]
    positional = [a for i, a in enumerate(args)
                  if not a.startswith("--") and (i == 0 or args[i - 1] != "--packages")]
    if not positional:
        print("用法：python -m rwrmap preview <地图目录> [--packages <目录>]", file=sys.stderr)
        return 2
    path = Path(positional[0])
    if not path.is_dir():
        print(f"不是目录：{path}", file=sys.stderr)
        return 2

    from rwrmap.ui.workspace import start
    return start(path, roots or None)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
