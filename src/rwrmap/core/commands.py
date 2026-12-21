from __future__ import annotations

import math
from abc import ABC, abstractmethod
from dataclasses import dataclass, field, replace

from lxml import etree

from rwrmap.core.desc import DescEntry, parse_desc
from rwrmap.core.objects_svg import MapObject, ObjectsSvg
from rwrmap.core.transform import Matrix
from rwrmap.core.svg_document import Checkpoint


PIXELS_PER_METER = 2.0


class CommandError(ValueError):
    """命令无法执行（目标不存在、参数非法等）。"""


@dataclass
class Command(ABC):
    """一条可撤销的编辑命令。

    子类实现 :meth:`targets`（受影响的元素）与 :meth:`run`（真正的改动）。
    撤销由 :class:`~rwrmap.core.editing.EditSession` 用检查点统一处理，
    子类不需要自己写 undo——**这是刻意的**：手写 undo 是最容易和"最小 diff"
    互相打架的地方。
    """

    #: 给用户看的操作名（撤销菜单里显示）
    label: str = field(init=False, default="编辑")
    #: 会不会增删物件。为真时会话额外快照物件索引（见 ObjectsSvg.index_snapshot）
    structural: bool = field(init=False, default=False)

    @abstractmethod
    def targets(self, objects: ObjectsSvg) -> list[etree._Element]:
        """本命令会改到哪些元素——检查点要为它们记 lxml 状态。"""

    @abstractmethod
    def run(self, objects: ObjectsSvg) -> "ChangeSet":
        """执行改动，返回变更描述（用于派发事件）。"""


@dataclass(frozen=True)
class ChangeSet:
    """一次命令造成的变更，供视图订阅（※3D：2D 场景与 3D 实例缓冲各自订阅）。"""

    #: 几何或属性被改动的物件 id
    changed: tuple[str, ...] = ()
    #: 新增的物件 id
    added: tuple[str, ...] = ()
    #: 被删除的物件 id
    removed: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.changed or self.added or self.removed)

    @property
    def object_ids(self) -> tuple[str, ...]:
        return self.changed + self.added + self.removed


def _require(objects: ObjectsSvg, object_id: str) -> MapObject:
    obj = objects.object_by_id(object_id)
    if obj is None:
        raise CommandError(f"找不到物件 {object_id}")
    return obj


# 几何


@dataclass
class MoveObject(Command):
    """按世界坐标位移一个物件（米）。"""

    object_id: str
    dx_m: float
    dy_m: float

    def __post_init__(self) -> None:
        self.label = "移动物件"

    def targets(self, objects: ObjectsSvg) -> list[etree._Element]:
        return [_require(objects, self.object_id).element]

    def run(self, objects: ObjectsSvg) -> ChangeSet:
        obj = _require(objects, self.object_id)
        document = objects.document
        # 图层可能带缩放/旋转矩阵，位移要先换算回元素自己的坐标系
        dx_px, dy_px = _to_local_delta(obj, self.dx_m, self.dy_m)

        tag = obj.tag
        if tag in {"rect", "image"}:
            _shift_attr(document, obj.element, "x", dx_px)
            _shift_attr(document, obj.element, "y", dy_px)
        elif tag in {"circle", "ellipse"}:
            _shift_attr(document, obj.element, "cx", dx_px)
            _shift_attr(document, obj.element, "cy", dy_px)
        elif tag == "use":
            _shift_attr(document, obj.element, "x", dx_px)
            _shift_attr(document, obj.element, "y", dy_px)
        elif tag == "path":
            if obj.terrain_nodes_readonly:
                # 只移动矩阵，避免旧节点序列化器把原生圆弧/平滑曲线降级。
                moved = obj.local_transform @ Matrix.translate(dx_px, dy_px)
                matrix = " ".join(str(v) for v in (moved.a, moved.b, moved.c, moved.d, moved.e, moved.f))
                document.set_attr(obj.element, "transform", f"matrix({matrix})")
                obj.refresh()
                return ChangeSet(changed=(self.object_id,))
            # 整条墙/壕沟平移：在元素自己的坐标系里把每个节点挪 (dx_px, dy_px)
            from rwrmap.core.path_edit import (
                absolute_segments,
                subpaths_to_path_data,
                to_subpaths,
                translate_subpaths,
            )

            subpaths = to_subpaths(absolute_segments(obj.geometry.segments))
            subpaths = translate_subpaths(subpaths, dx_px, dy_px)
            document.set_attr(obj.element, "d", subpaths_to_path_data(subpaths))
        else:
            raise CommandError(f"暂不支持移动 <{tag}>")
        obj.refresh()
        return ChangeSet(changed=(self.object_id,))


def _to_local_delta(obj: MapObject, dx_m: float, dy_m: float) -> tuple[float, float]:
    """世界位移（米）→ 元素自身坐标系里的位移（SVG 用户单位）。

    物件的 ctm 把元素坐标映射到画布坐标，画布再按 0.5 米/像素映射到世界。
    有旋转/缩放的图层矩阵时要走逆变换，否则拖拽方向会在这些图层里偏掉。
    """
    dx_px = dx_m * PIXELS_PER_METER
    dy_px = dy_m * PIXELS_PER_METER
    matrix = obj.ctm
    determinant = matrix.a * matrix.d - matrix.b * matrix.c
    if abs(determinant) < 1e-12:
        raise CommandError("物件的变换矩阵不可逆，无法换算位移")
    # 只取线性部分的逆（平移分量对增量没有影响）
    local_x = (matrix.d * dx_px - matrix.c * dy_px) / determinant
    local_y = (-matrix.b * dx_px + matrix.a * dy_px) / determinant
    return local_x, local_y


def _shift_attr(document, element, name: str, delta: float) -> None:
    current = float(element.get(name) or 0.0)
    document.set_attr(element, name, _format_number(current + delta))


def _format_number(value: float) -> str:
    """数值格式化：尽量短，且不出现 ``1e-05`` 这种科学计数法。"""
    if value == int(value) and abs(value) < 1e15:
        return str(int(value))
    return f"{value:.6f}".rstrip("0").rstrip(".")


@dataclass
class RotateObject(Command):


    object_id: str
    heading_deg: float

    def __post_init__(self) -> None:
        self.label = "旋转物件"

    def targets(self, objects: ObjectsSvg) -> list[etree._Element]:
        return [_require(objects, self.object_id).element]

    def run(self, objects: ObjectsSvg) -> ChangeSet:
        obj = _require(objects, self.object_id)
        # 两件事必须同时做对，缺一个物件就跑位：
        #
        # 1. **在元素自己的坐标系里算**。transform 作用于父图层坐标系，而


        #    渲染位置 = M×(x,y)——vanilla 的负坐标就是这么来的。直接写一个

        #    mesh_template4 存的是 (377, -2628)、实际渲染在 (2621, 423)，

        #
        # 所以要构造 L = T(渲染点) · R · T(-存储中心)：旋转分量是目标角度，
        # 而存储中心仍被映射到它原本渲染的位置。
        local_center = obj.geometry.center
        anchor = obj.local_transform.apply(*local_center)

        parent = obj.layer.ctm if obj.layer is not None else Matrix.identity()
        local_deg = self.heading_deg - parent.rotation_degrees()
        radians = math.radians(local_deg)
        cos, sin = math.cos(radians), math.sin(radians)
        cx, cy = local_center
        tx = anchor[0] - (cos * cx - sin * cy)
        ty = anchor[1] - (sin * cx + cos * cy)
        matrix = ",".join(
            _format_number(v) for v in (cos, sin, -sin, cos, tx, ty)
        )
        objects.document.set_attr(obj.element, "transform", f"matrix({matrix})")
        obj.refresh()
        return ChangeSet(changed=(self.object_id,))


# desc 条目


@dataclass
class SetDescEntry(Command):
    """新增或修改一个 desc 键值条目。"""

    object_id: str
    key: str
    value: str | None = None

    def __post_init__(self) -> None:
        self.label = f"设置 {self.key}"

    def targets(self, objects: ObjectsSvg) -> list[etree._Element]:
        return [_desc_element(_require(objects, self.object_id))]

    def run(self, objects: ObjectsSvg) -> ChangeSet:
        obj = _require(objects, self.object_id)
        desc_el = _desc_element(obj)
        desc = parse_desc(desc_el.text)

        raw = self.key if self.value is None else f"{self.key} = {self.value}"
        for index, entry in enumerate(desc.entries):
            if entry.is_comment or not _matches(entry, self.key):
                continue
            # DescEntry 是 frozen（保证解析结果不被顺手改坏），改用 replace 造新的
            desc.entries[index] = replace(entry, raw=raw, value=self.value)
            break
        else:
            desc.entries.append(
                DescEntry(
                    raw=raw,
                    key=self.key,
                    value=self.value,
                    is_comment=False,
                    prefix=_entry_prefix(desc),
                    terminated=True,
                )
            )
            _terminate_previous(desc)

        objects.document.set_text(desc_el, desc.to_text())
        obj.refresh()
        return ChangeSet(changed=(self.object_id,))


@dataclass
class RemoveDescEntry(Command):
    """删除一个 desc 键值条目（按键名，删第一处）。"""

    object_id: str
    key: str

    def __post_init__(self) -> None:
        self.label = f"删除 {self.key}"

    def targets(self, objects: ObjectsSvg) -> list[etree._Element]:
        return [_desc_element(_require(objects, self.object_id))]

    def run(self, objects: ObjectsSvg) -> ChangeSet:
        obj = _require(objects, self.object_id)
        desc_el = _desc_element(obj)
        desc = parse_desc(desc_el.text)
        for index, entry in enumerate(desc.entries):
            if not entry.is_comment and _matches(entry, self.key):
                del desc.entries[index]
                break
        else:
            raise CommandError(f"物件 {self.object_id} 的 desc 里没有 {self.key}")
        objects.document.set_text(desc_el, desc.to_text())
        obj.refresh()
        return ChangeSet(changed=(self.object_id,))


def _matches(entry: DescEntry, key: str) -> bool:
    """条目是不是这个键。"""
    if entry.key is not None:
        return entry.key == key
    return entry.raw.strip() == key


def _desc_element(obj: MapObject) -> etree._Element:
    from rwrmap.core.objects_svg import SVG_NS

    element = obj.element.find(f"{{{SVG_NS}}}desc")
    if element is None:
        raise CommandError(f"物件 {obj.id} 没有 <desc>")
    return element


def _entry_prefix(desc) -> str:
    """新条目沿用文件里已有的分隔风格（多为换行或空格）。"""
    for entry in reversed(desc.entries):
        if entry.prefix:
            return entry.prefix
    return "\n" if len(desc.entries) > 1 else " "


def _terminate_previous(desc) -> None:
    """确保新条目之前的那条带 ``;``（原文最后一条可能没有）。"""
    if len(desc.entries) >= 2:
        desc.entries[-2] = replace(desc.entries[-2], terminated=True)


@dataclass
class MacroCommand(Command):
    """把多条命令打包成一步撤销。

    多选拖拽是典型场景：选 20 个物件拖一下，用户预期按一次 Ctrl+Z 全回去，
    而不是按 20 次。
    """

    commands: list[Command]
    title: str = "批量编辑"

    def __post_init__(self) -> None:
        self.label = self.title
        self.structural = any(c.structural for c in self.commands)

    def targets(self, objects: ObjectsSvg) -> list[etree._Element]:
        seen: list[etree._Element] = []
        for command in self.commands:
            for element in command.targets(objects):
                if all(element is not e for e in seen):
                    seen.append(element)
        return seen

    def run(self, objects: ObjectsSvg) -> ChangeSet:
        changed: list[str] = []
        added: list[str] = []
        removed: list[str] = []
        for command in self.commands:
            result = command.run(objects)
            changed.extend(result.changed)
            added.extend(result.added)
            removed.extend(result.removed)
        return ChangeSet(tuple(changed), tuple(added), tuple(removed))


@dataclass
class EditPathNodes(Command):
    """改一条路径的节点。

    所有路径编辑（移动/插入/删除/拉直节点）都收敛到这一条命令上——它们的写回
    动作完全相同（重写 ``d`` 属性），差别只在"怎么算出新的段列表"。
    分成四条命令的话，撤销、最小 diff、round-trip 就要各测四遍。
    """

    object_id: str
    #: 新的节点模型（list[SubPath]）
    subpaths: list
    title: str = "编辑路径"

    def __post_init__(self) -> None:
        self.label = self.title

    def targets(self, objects: ObjectsSvg) -> list[etree._Element]:
        return [_require(objects, self.object_id).element]

    def run(self, objects: ObjectsSvg) -> ChangeSet:
        from rwrmap.core.path_edit import subpaths_to_path_data

        obj = _require(objects, self.object_id)
        if obj.tag != "path":
            raise CommandError(f"{self.object_id} 不是路径")
        if obj.terrain_nodes_readonly:
            raise CommandError("此地形路径含 A/S/Q/T，当前不能无损编辑节点；请先在 Inkscape 转为普通贝塞尔路径")
        objects.document.set_attr(obj.element, "d", subpaths_to_path_data(self.subpaths))
        obj.refresh()
        return ChangeSet(changed=(self.object_id,))


# 元素增删


@dataclass
class RemoveObject(Command):
    """删除一个物件。"""

    object_id: str

    def __post_init__(self) -> None:
        self.label = "删除物件"
        self.structural = True

    def targets(self, objects: ObjectsSvg) -> list[etree._Element]:
        return [_require(objects, self.object_id).element]

    def run(self, objects: ObjectsSvg) -> ChangeSet:
        obj = _require(objects, self.object_id)
        objects.document.remove_element(obj.element)
        objects.forget(obj)
        return ChangeSet(removed=(self.object_id,))


@dataclass
class InsertObject(Command):
    """在某个物件之后插入一段 XML。"""

    after_object_id: str
    xml_text: str
    new_object_id: str

    def __post_init__(self) -> None:
        self.label = "新建物件"
        self.structural = True

    def targets(self, objects: ObjectsSvg) -> list[etree._Element]:
        return [_require(objects, self.after_object_id).element]

    def run(self, objects: ObjectsSvg) -> ChangeSet:
        reference = _require(objects, self.after_object_id)
        if not objects.document.has_span(reference.element):
            raise CommandError(
                f"不能插在 {self.after_object_id} 之后：它本身是刚插入的元素，"
                "在原始字节里没有位置。请挂到一个原有元素之后"
                "请逐个放置。"
            )
        # 自动补上换行与参照元素同款缩进：不补的话新文本会接在 </rect> 后面，
        # 变成"改了一行"而不是"加了一行"，diff 就不干净了
        text = objects.document.indent_like(reference.element) + self.xml_text
        element = objects.document.insert_after(reference.element, text)
        obj = objects.adopt(element, reference.layer)
        if obj.id != self.new_object_id:
            raise CommandError(
                f"插入的元素 id 是 {obj.id}，与声明的 {self.new_object_id} 不符"
            )
        return ChangeSet(added=(self.new_object_id,))


__all__ = [
    "ChangeSet",
    "EditPathNodes",
    "MacroCommand",
    "Command",
    "CommandError",
    "InsertObject",
    "MoveObject",
    "RemoveDescEntry",
    "RemoveObject",
    "RotateObject",
    "SetDescEntry",
    "Checkpoint",
]
