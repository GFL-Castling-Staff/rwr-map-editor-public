from __future__ import annotations

import math
import os
import struct
from dataclasses import dataclass
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QAbstractListModel, QModelIndex, Property, QByteArray, QObject, QSize, QUrl, Signal, Slot
from PySide6.QtGui import QVector3D
from PySide6.QtQml import QQmlContext, QQmlEngine
from PySide6.QtQuick3D import QQuick3DGeometry, QQuick3DInstancing, QQuick3DTextureData
from PySide6.QtQuickWidgets import QQuickWidget

from rwrmap.core.render_model import STYLES
from rwrmap.core.scene3d import BoxInstance, Scene3D, iter_boxes
from rwrmap.core.terrain_mesh import TerrainMesh

QML_FILE = Path(__file__).parent / "qml" / "preview3d.qml"

#: QtQuick3D 内置 ``#Cube`` 的边长（单位），缩放时要除掉它
CUBE_UNIT = 100.0

#: 实例表每条 80 字节：row0/row1/row2/color/customData 各 4 个 float
INSTANCE_ENTRY = struct.Struct("<20f")


def force_d3d11() -> None:

    os.environ.setdefault("QSG_RHI_BACKEND", "d3d11")


# 相机预设


@dataclass(frozen=True)
class CameraPreset:
    """一个相机预设。``pitch`` 为负表示从上往下看。"""

    key: str
    label: str
    pitch: float
    yaw: float
    #: 相机到轨道中心的距离，按世界尺寸的倍数给
    distance_factor: float
    orthographic: bool
    #: 正交视野要装下的世界米数（按世界尺寸的倍数）
    span_factor: float = 1.08
    #: 锁死俯仰角。游戏视角要锁——RWR 本体就是固定俯角的摄像机，
    #: 不锁的话它和自由视角操控完全一样，这个预设就白设了。
    lock_pitch: bool = False


CAMERA_PRESETS: tuple[CameraPreset, ...] = (
    CameraPreset("top", "顶视正交（对齐 2D）", -90.0, 0.0, 1.5, True, 1.08, lock_pitch=True),
    CameraPreset(
        "game", "游戏视角（俯角 55°，锁定）", -55.0, 0.0, 1.3, False, lock_pitch=True
    ),
    CameraPreset("free", "自由视角", -35.0, -30.0, 1.5, False),
)


# Qt 资源包装


class TerrainGeometry(QQuick3DGeometry):
    """把 :class:`TerrainMesh` 灌进 QQuick3DGeometry。"""

    def __init__(self, mesh: TerrainMesh) -> None:
        # 注意：QQuick3DObject 的 parent 必须也是 QQuick3DObject，不能挂在
        # 普通 QObject 上。这几个资源对象一律不设 parent，靠 bridge 持引用保活，
        # 并钉成 CppOwnership 免得被 QML 的 GC 回收。
        super().__init__()
        _keep_alive(self)
        self.set_mesh(mesh)

    def set_mesh(self, mesh: TerrainMesh) -> None:
        self.clear()
        self.setStride(32)  # position(3f) + normal(3f) + uv(2f)
        self.setVertexData(QByteArray(mesh.vertex_bytes()))
        self.setIndexData(QByteArray(mesh.index_bytes()))
        self.setPrimitiveType(QQuick3DGeometry.PrimitiveType.Triangles)

        attribute = QQuick3DGeometry.Attribute
        self.addAttribute(attribute.Semantic.PositionSemantic, 0, attribute.ComponentType.F32Type)
        self.addAttribute(attribute.Semantic.NormalSemantic, 12, attribute.ComponentType.F32Type)
        self.addAttribute(attribute.Semantic.TexCoordSemantic, 24, attribute.ComponentType.F32Type)
        self.addAttribute(attribute.Semantic.IndexSemantic, 0, attribute.ComponentType.U32Type)

        low, high = mesh.bounds()
        self.setBounds(QVector3D(*low), QVector3D(*high))
        self.update()


def _instancing_for(category: str, boxes) -> "BoxInstancing":
    """建一个类别的实例表；半透明类别打开**实例深度排序**。

    半透明模型不写深度，同一模型里的实例默认按缓冲顺序画——重叠的隐形墙/基地贴片
    会远的盖近的。Qt 的 ``depthSortingEnabled`` 按到相机的距离从远到近画，代价是
    每帧排序，只给半透明的少数类别开。
    """
    instancing = BoxInstancing(boxes)
    instancing.setDepthSortingEnabled(fill_3d(category)[1])
    return instancing


def _keep_alive(obj: QObject) -> QObject:
    """把对象钉成 C++ 所有权。

    **交给 QML 的 QObject 默认是 JavaScriptOwnership**，几轮 GC 之后就被回收，
    而 C++ 侧还在回调它——表现为「转一会镜头，物件全没了，原点冒出一个巨型方块」。
    凡是经由属性/槽交给 QML 的对象都要过这一手。
    """
    QQmlEngine.setObjectOwnership(obj, QQmlEngine.CppOwnership)
    return obj


class BoxInstancing(QQuick3DInstancing):
    """一个类别的全部盒子。整包一次性打好，Qt 只在脏了的时候要一次。"""

    def __init__(self, boxes: list[BoxInstance]) -> None:
        super().__init__()
        _keep_alive(self)
        self._buffer = QByteArray()
        #: 与 ``_buffer`` 同内容的可写副本。拖拽预览只改其中几条的平移量，

        self._raw = bytearray()
        self._offset_indices: frozenset[int] = frozenset()
        self._count = 0
        self._boxes: list[BoxInstance] = []
        self._object_ids: list[str | None] = []
        self._by_object: dict[str, list[int]] = {}
        self._highlight: frozenset[int] = frozenset()
        self.set_boxes(boxes)

    def set_boxes(self, boxes: list[BoxInstance]) -> None:

        self._boxes = list(boxes)
        self._count = len(boxes)
        self._object_ids = [box.object_id for box in boxes]
        self._by_object = {}
        for index, object_id in enumerate(self._object_ids):
            if object_id is not None:
                self._by_object.setdefault(object_id, []).append(index)
        # 重灌时保留仍然有效的高亮序号
        self._highlight = frozenset(i for i in self._highlight if i < self._count)
        self._repack()

    def _repack(self) -> None:
        self._raw = bytearray(pack_instances(self._boxes, self._highlight))
        self._offset_indices = frozenset()
        self._buffer = QByteArray(bytes(self._raw))
        # QtQuick3D 依赖实例表标脏重新上传；update() 本身不会刷新实例缓冲。
        self.markDirty()
        self.update()


    def offset_instances(self, indices, dx: float, dy: float, dz: float) -> None:
        """把这些实例**临时**平移 (dx, dy, dz) 米，用于拖拽时的实时预览。

        只改缓冲里的平移量，``_boxes`` 不动——松手后按真实数据重建会把预览冲掉，
        中途取消（Esc）也只要用零位移再调一次。
        """
        wanted = frozenset(i for i in indices if 0 <= i < self._count)
        if not wanted and not self._offset_indices:
            return
        # 上一轮偏移过、这一轮不在名单里的，要按原位写回去
        for index in self._offset_indices | wanted:
            box = self._boxes[index]
            shift = (dx, dy, dz) if index in wanted else (0.0, 0.0, 0.0)
            base = index * INSTANCE_ENTRY.size
            for axis, slot in enumerate((3, 7, 11)):  # 三行矩阵的第 4 列 = 平移
                struct.pack_into(
                    "<f", self._raw, base + slot * 4, box.center[axis] + shift[axis]
                )
        self._offset_indices = wanted
        self._buffer = QByteArray(bytes(self._raw))
        self.markDirty()
        self.update()

    def set_highlight(self, indices) -> None:
        """把这些实例序号染成高亮色（选中）、其余恢复本色。只重打包，不动映射。"""
        new = frozenset(i for i in indices if 0 <= i < self._count)
        if new != self._highlight:
            self._highlight = new
            self._repack()


    def object_id_at(self, index: int) -> str | None:
        """实例序号 → 物件 id。3D 拾取拿到的是实例序号，得能问出是哪个物件。

        一个物件可能对应多个实例（墙按折线逐段放盒子），所以是一对多。
        """
        if 0 <= index < len(self._object_ids):
            return self._object_ids[index]
        return None

    @property
    def boxes(self) -> list[BoxInstance]:

        return list(self._boxes)

    def indices_of(self, object_id: str) -> list[int]:
        """物件 id → 它占的全部实例序号（选中高亮要把整条墙都点亮）。"""
        return list(self._by_object.get(object_id, ()))

    @property
    def count(self) -> int:
        return self._count

    def getInstanceBuffer(self, *args):  # noqa: N802 —— Qt 虚函数
        """Qt 要实例数据时回调。

        C++ 那边是 ``getInstanceBuffer(int *instanceCount)``。PySide6 6.11 的约定是：
        调用 Python 覆写时**不传参数**，返回值要给 **(缓冲区, 实例数) 元组**——
        那个 int* 出参就是元组的第二项。

        这两点写错都只在**真实图形后端**下才暴露：offscreen 走软件渲染器，
        而软件渲染器根本不跑 QtQuick3D，什么错都不会报。
        """
        return self._buffer, self._count


#: 左键按下时这一次拖拽归谁（``Scene3DBridge.beginDrag`` 的返回值，QML 照这个分派）
DRAG_CAMERA, DRAG_OBJECT, DRAG_BAND = 0, 1, 2

#: QML 里 PerspectiveCamera.fieldOfView 的镜像（竖直方向，度）。
#: **改 QML 就要改这里**——拾取射线按它算，对不上就会点偏。
QML_FIELD_OF_VIEW = 45.0


HIGHLIGHT_FILL = (255, 40, 210, 255)


#:
#: 样式表是给 2D 叠图定的——建筑 235、道具 200、树 205 这类"略透"在 2D 里是为了
#: 看见底下的地形，**搬进 3D 就是错的**：QtQuick3D 的半透明模型不写深度、
#: 同一个实例化模型内也不按实例排序，于是远处的楼透过近处的楼画出来、楼顶小体块

#: 3D 里只有"本来就该看穿"的类别（贴地决策区 40~45、隐形墙 70、隐形阻挡体 80）才半透明，
#: 其余一律不透明。
TRANSLUCENT_ALPHA_3D = 128


def fill_3d(category: str) -> tuple[tuple[int, int, int, int], bool]:
    """类别在 3D 里的 ``(RGBA, 是否半透明)``。不透明类别的 alpha 一律抬到 255。"""
    style = STYLES.get(category, STYLES["other"])
    red, green, blue, alpha = style.fill or (150, 150, 150, 255)
    blended = alpha < TRANSLUCENT_ALPHA_3D
    return (red, green, blue, alpha if blended else 255), blended


def pack_instances(boxes: list[BoxInstance], highlight_indices=()) -> bytes:
    """按 QtQuick3D 的实例表格式打包。

    每条 80 字节：前三行是 4×3 的变换矩阵（行主序、第 4 列是平移），
    然后是颜色，最后 4 个 float 是自定义数据（这里留空）。

    ``highlight_indices`` 里的实例用 :data:`HIGHLIGHT_FILL` 覆盖本色（选中高亮）。
    """
    highlight = frozenset(highlight_indices)
    chunks: list[bytes] = []
    for index, box in enumerate(boxes):
        if index in highlight:
            red, green, blue, alpha = HIGHLIGHT_FILL
        elif box.tint is not None:
            red, green, blue = box.tint
            alpha = 255
        elif box.category == "mesh":
            red, green, blue, alpha = (255, 255, 255, 255)
        else:
            (red, green, blue, alpha), _ = fill_3d(box.category)
        sx, sy, sz = (component / CUBE_UNIT for component in box.size)
        radians = math.radians(box.yaw)
        cos, sin = math.cos(radians), math.sin(radians)
        # 俯仰角：绕盒子水平横轴（局部 Z）转 pitch，让局部 X（长度轴）上下倾。
        # pitch=0 时下面的矩阵原样退化回纯 yaw（导线之外的盒子都是 0）
        prad = math.radians(getattr(box, "pitch", 0.0))
        cp, sp = math.cos(prad), math.sin(prad)
        px, py, pz = box.center
        chunks.append(
            INSTANCE_ENTRY.pack(
                # 列 = 局部 X/Y/Z 轴经 yaw+pitch 旋转再乘缩放；平移在第 4 列
                cos * cp * sx, -cos * sp * sy, sin * sz, px,
                sp * sx,        cp * sy,        0.0,      py,
                -sin * cp * sx, sin * sp * sy,  cos * sz, pz,
                red / 255, green / 255, blue / 255, alpha / 255,
                0.0, 0.0, 0.0, 0.0,
            )
        )
    return b"".join(chunks)


class TerrainTexture(QQuick3DTextureData):


    def __init__(self, image: Image.Image) -> None:
        super().__init__()
        _keep_alive(self)
        self.set_image(image)

    def set_image(self, image: Image.Image) -> None:
        rgba = image.convert("RGBA")
        self.setSize(QSize(*rgba.size))
        self.setFormat(QQuick3DTextureData.Format.RGBA8)
        self.setTextureData(QByteArray(rgba.tobytes()))
        self.update()


# QML 桥


class DrawList(QAbstractListModel):
    """按实例表保留已有 Model。重建整个 Repeater3D 会令共享几何在编辑后丢失。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.rows = []

    def roleNames(self):
        return {257: b"batch"}

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def data(self, index, role):
        if role == 257 and index.isValid() and 0 <= index.row() < len(self.rows):
            return self.rows[index.row()]

    def sync(self, scenery, visible):
        pending = {draw["instances"]: dict(draw, shown=visible.get(category, True))
                   for category, batches in scenery.items() for draw in batches.draws}
        if self.rows and not pending:
            self.beginRemoveRows(QModelIndex(), 0, len(self.rows)-1)
            self.rows.clear()
            self.endRemoveRows()
            return
        for i in range(len(self.rows)-1, -1, -1):
            current = self.rows[i]
            updated = pending.pop(current["instances"], None)
            if updated is None:
                self.beginRemoveRows(QModelIndex(), i, i)
                self.rows.pop(i)
                self.endRemoveRows()
            elif updated != current:
                self.rows[i] = updated
                self.dataChanged.emit(self.index(i), self.index(i), [257])
        if pending:
            self.beginInsertRows(QModelIndex(), len(self.rows), len(self.rows)+len(pending)-1)
            self.rows.extend(pending.values())
            self.endInsertRows()


class Scene3DBridge(QObject):
    """QML 侧通过 ``bridge`` 拿到的一切。"""

    changed = Signal()

    #: 窗口侧接住它，反投影成世界坐标、走 EditController 选中（适配层只翻译坐标）。
    pickRequested = Signal(float, float, int)
    strokeCanceled = Signal()

    def __init__(
        self,
        scene: Scene3D,
        mesh: TerrainMesh,
        terrain_image: Image.Image | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._scene = scene
        self.models = None
        self.scenery = {}
        self._draw_list = DrawList(self)
        self._world = scene.world_size[0]
        self._selection: frozenset[str] = frozenset()
        self._geometry = TerrainGeometry(mesh)
        self._texture = (
            TerrainTexture(terrain_image) if terrain_image is not None else None
        )
        self._orthographic = True
        self._terrain_visible = True

        grouped: dict[str, list[BoxInstance]] = {}
        for box in iter_boxes(scene):
            grouped.setdefault(box.category, []).append(box)
        self._instancings = {
            category: _instancing_for(category, boxes) for category, boxes in grouped.items()
        }
        self._visible = {category: True for category in self._instancings}
        self._categories_cache: list | None = None
        self._begin_drag = None
        self._update_drag = None
        self._end_drag = None

    # -- 给 QML 的属性 ---------------------------------------------------

    @Property(float, notify=changed)
    def worldSize(self) -> float:  # noqa: N802 —— QML 命名
        return self._world

    @Property(QObject, notify=changed)
    def terrainGeometry(self) -> QObject:  # noqa: N802
        return self._geometry

    @Property(QObject, notify=changed)
    def terrainTexture(self) -> QObject:  # noqa: N802
        return self._texture

    @Property(bool, notify=changed)
    def orthographic(self) -> bool:
        return self._orthographic

    @Property(bool, notify=changed)
    def terrainVisible(self) -> bool:  # noqa: N802
        return self._terrain_visible

    @Property("QVariantList", notify=changed)
    def categories(self):
        """给 Repeater3D 的类别表。

        **必须缓存**：QML 每帧都可能读这个属性，每次重建 dict 列表会白烧 CPU。
        """
        if self._categories_cache is not None:
            return self._categories_cache
        result = []
        for category, instancing in sorted(
            self._instancings.items(), key=lambda kv: -STYLES.get(kv[0], STYLES["other"]).z
        ):
            style = STYLES.get(category, STYLES["other"])
            # 半透明只留给贴地类别（基地 87m 见方，不透明会盖掉地形）与隐形墙/阻挡体
            # （游戏内看不见，要和实体墙区分），判据见 TRANSLUCENT_ALPHA_3D
            (red, green, blue, alpha), blended = fill_3d(category)
            result.append(
                {
                    "name": category,
                    "instances": (self.scenery[category].fallback if category in self.scenery
                                  else self.instancingFor(category)),
                    "label": style.label,
                    "count": instancing.count,
                    "color": f"#{red:02x}{green:02x}{blue:02x}",
                    "opacity": alpha / 255,
                    "blended": blended,
                    "visible": self._visible.get(category, True),
                }
            )
        self._categories_cache = result
        return result

    @Property(QObject, constant=True)
    def drawList(self):
        return self._draw_list

    @property
    def modelDraws(self):
        return [draw for category, batches in self.scenery.items()
                if self._visible.get(category, True) for draw in batches.draws]

    def update_models(self, library, descs, templates, objects=None, categories=None):
        from rwrmap.ui.model_batches import ModelBatches
        from rwrmap.ui.scenery_batches import SceneryBatches

        if library is None:
            self.models = None
            self.scenery.clear()
        else:
            if self.models is None or self.models.library is not library:
                self.models = ModelBatches(library)
                self.scenery = {"prop": self.models, "tree": SceneryBatches(library),
                                "building": SceneryBatches(library)}
                categories = None
            for category, batches in self.scenery.items():
                if categories is not None and category not in categories:
                    continue
                table = self._instancings.get(category)
                boxes = table.boxes if table else []
                if category == "prop":
                    batches.build(boxes, descs, templates)
                else:
                    batches.build(boxes, descs, templates, objects)
                batches.select(self._selection)
        self._draw_list.sync(self.scenery, self._visible)
        self._categories_cache = None
        self.changed.emit()

    @Slot(str, result=QObject)
    def instancingFor(self, category: str) -> QObject:  # noqa: N802
        # 拾取和拖拽使用完整索引，QML 方块层只接收没有替代几何的实例。
        return self._instancings.get(category)

    # -- 控制 -------------------------------------------------------------

    def set_orthographic(self, value: bool) -> None:
        self._orthographic = bool(value)
        self.changed.emit()

    def set_terrain_visible(self, value: bool) -> None:
        self._terrain_visible = bool(value)
        self.changed.emit()

    def set_category_visible(self, category: str, value: bool) -> None:
        if category in self._visible:
            self._visible[category] = bool(value)
            if category in self.scenery:
                self._draw_list.sync(self.scenery, self._visible)
            self._categories_cache = None
            self.changed.emit()

    def instance_counts(self) -> dict[str, int]:
        return {name: item.count for name, item in self._instancings.items()}


    def locate(self, category: str, index: int) -> str | None:
        """(类别, 实例序号) → 物件 id。3D 拾取的落点。"""
        instancing = self._instancings.get(category)
        return instancing.object_id_at(index) if instancing else None

    def visible_boxes(self) -> list[BoxInstance]:
        """当前**显示着**的全部盒子，按类别开关过滤。

        3D 拾取只认看得见的东西——关掉的类别在画面上没有，点不中才是对的
        （2D 侧同样的规矩见 ``EditController.selectable_ids``）。
        """
        boxes: list[BoxInstance] = []
        for category, instancing in self._instancings.items():
            if self._visible.get(category, True):
                boxes.extend(instancing.boxes)
        return boxes

    def instances_of(self, object_id: str) -> dict[str, list[int]]:
        """物件 id → 各类别下它占的实例序号。选中高亮用。"""
        found: dict[str, list[int]] = {}
        for category, instancing in self._instancings.items():
            indices = instancing.indices_of(object_id)
            if indices:
                found[category] = indices
        return found

    def preview_offset(self, object_ids, dx: float, dz: float) -> None:
        """拖拽预览：把这些物件的实例临时平移（场景 x/z = 世界 x/y）。"""
        wanted = set(object_ids)
        for batches in self.scenery.values():
            batches.offset(wanted, dx, dz)
        for category, instancing in self._instancings.items():
            indices: list[int] = []
            for object_id in wanted:
                indices.extend(instancing.indices_of(object_id))
            instancing.offset_instances(indices, dx, 0.0, dz)


    def set_edit_hooks(self, *, begin_drag=None, update_drag=None, end_drag=None) -> None:
        self._begin_drag = begin_drag
        self._update_drag = update_drag
        self._end_drag = end_drag

    @Slot(float, float, int, result=int)
    def beginDrag(self, pixel_x: float, pixel_y: float, modifiers: int) -> int:  # noqa: N802
        """按下左键时 QML 问一句：这一下归谁。

        返回 :data:`DRAG_CAMERA` / :data:`DRAG_OBJECT` / :data:`DRAG_BAND`。
        必须同步回答——QML 要当场决定这次拖拽归谁，事后用信号通知来不及。
        """
        if self._begin_drag is None:
            return DRAG_CAMERA
        return int(self._begin_drag(pixel_x, pixel_y, modifiers))

    @Slot(float, float)
    def updateDrag(self, pixel_x: float, pixel_y: float) -> None:  # noqa: N802
        if self._update_drag is not None:
            self._update_drag(pixel_x, pixel_y)

    @Slot(bool)
    def endDrag(self, commit: bool) -> None:  # noqa: N802
        if self._end_drag is not None:
            self._end_drag(bool(commit))

    def rebuild_category(self, category: str, boxes: list[BoxInstance]) -> None:
        """重灌某一个类别的实例缓冲。"""
        instancing = self._instancings.get(category)
        if instancing is None:
            # 放下本图第一个某类物件时会出现全新的类别——直接补一条，
            # QML 的 Repeater3D 会在 changed 之后把它建出来
            instancing = _instancing_for(category, list(boxes))
            self._instancings[category] = instancing
            self._visible.setdefault(category, True)
            self._categories_cache = None
            self._apply_highlight(category)
            self.changed.emit()
            return
        instancing.set_boxes(boxes)
        # 重灌后按当前选中重新点亮该类别
        self._apply_highlight(category)
        self._categories_cache = None
        self.changed.emit()


    @Slot(float, float, int)
    def requestPick(self, pixel_x: float, pixel_y: float, modifiers: int) -> None:
        """QML 点击回调：转发成 :attr:`pickRequested` 信号给窗口层处理。"""
        self.pickRequested.emit(pixel_x, pixel_y, modifiers)

    def _apply_highlight(self, category: str) -> None:
        instancing = self._instancings.get(category)
        if instancing is None:
            return
        indices: list[int] = []
        for object_id in self._selection:
            indices.extend(instancing.indices_of(object_id))
        instancing.set_highlight(indices)

    def set_selection(self, object_ids) -> None:
        """把选中集的物件在所有类别里染成高亮、其余复原。"""
        self._selection = frozenset(object_ids)
        for batches in self.scenery.values():
            batches.select(self._selection)
        for category in self._instancings:
            self._apply_highlight(category)
        self.changed.emit()

    @property
    def selection(self) -> frozenset[str]:
        return self._selection


class Scene3DWidget(QQuickWidget):
    """承载 View3D 的 widget，可以和 2D 的 QGraphicsView 并排放进同一个窗口。"""

    def __init__(self, bridge: Scene3DBridge, parent=None) -> None:
        from PySide6.QtCore import Qt

        super().__init__(parent)
        self._bridge = bridge
        self._key_hook = None
        self._drop_hook = None
        # 键盘要能落到 3D 视图上（Delete 删除、方向键微调、Esc 取消）
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAcceptDrops(True)
        self.setResizeMode(QQuickWidget.SizeRootObjectToView)
        context: QQmlContext = self.rootContext()
        context.setContextProperty("bridge", bridge)
        self.setSource(QUrl.fromLocalFile(str(QML_FILE)))
        self.apply_preset(CAMERA_PRESETS[0])

    @property
    def bridge(self) -> Scene3DBridge:
        return self._bridge


    def set_key_hook(self, hook) -> None:
        """``hook(key, modifiers) -> bool``，返回 True 表示这个键已被处理。"""
        self._key_hook = hook

    def set_drop_hook(self, hook) -> None:
        """``hook(mime, pixel_x, pixel_y) -> bool``，物件库拖到 3D 里时调用。"""
        self._drop_hook = hook

    def keyPressEvent(self, event) -> None:  # noqa: N802 —— Qt 命名
        if self._key_hook is not None:
            modifiers = int(event.modifiers().value)
            if self._key_hook(int(event.key()), modifiers):
                event.accept()
                return
        super().keyPressEvent(event)

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if self._drop_hook is not None and event.mimeData() is not None:
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        if self._drop_hook is not None and event.mimeData() is not None:
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        if self._drop_hook is not None:
            point = event.position()
            if self._drop_hook(event.mimeData(), point.x(), point.y()):
                event.acceptProposedAction()
                return
        super().dropEvent(event)

    def apply_preset(self, preset: CameraPreset) -> None:
        self._bridge.set_orthographic(preset.orthographic)
        root = self.rootObject()
        if root is None:
            return
        world = self._bridge.worldSize
        root.applyPreset(
            preset.pitch,
            preset.yaw,
            world * preset.distance_factor,
            world * preset.span_factor,
            preset.lock_pitch,
        )

    def errors(self) -> list[str]:
        return [error.toString() for error in super().errors()]
