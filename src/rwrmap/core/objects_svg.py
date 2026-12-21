"""objects.svg 语义层：图层树、物件、世界坐标。"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from lxml import etree

from rwrmap.core.desc import Desc, parse_desc
from rwrmap.core.geometry import Geometry, parse_geometry
from rwrmap.core.svg_document import SvgDocument
from rwrmap.core.transform import (
    Matrix,
    heading_degrees,
    parse_transform,
    svg_to_world,
)

SVG_NS = "http://www.w3.org/2000/svg"
INKSCAPE_NS = "http://www.inkscape.org/namespaces/inkscape"
LABEL_ATTR = f"{{{INKSCAPE_NS}}}label"


#: 出生点 `#spawnrect*`、基地 `#*_base` 同样被丢，但扩范围要设计裁 + 加对应类别/校验
_LABEL_ONLY_MARKERS = frozenset({"#ladder"})
GROUPMODE_ATTR = f"{{{INKSCAPE_NS}}}groupmode"


@dataclass(frozen=True)
class ParseWarning:


    code: str
    message: str
    element_id: str | None = None
    layer_path: tuple[str, ...] = ()


@dataclass
class Layer:
    """一个 Inkscape 图层。"""

    label: str
    element: etree._Element
    parent: Layer | None = None
    children: list[Layer] = field(default_factory=list)
    objects: list[MapObject] = field(default_factory=list)
    #: 从根到本层的复合变换
    ctm: Matrix = field(default_factory=Matrix.identity)

    def refresh(self) -> None:
        """从 element 重新解析几何、变换与 desc。"""
        self.geometry = parse_geometry(self.tag, self.element.attrib)
        self.local_transform = parse_transform(self.element.get("transform"))
        parent_ctm = self.layer.ctm if self.layer is not None else Matrix.identity()
        self.ctm = parent_ctm @ self.local_transform
        desc_el = self.element.find(f"{{{SVG_NS}}}desc")
        self.desc = parse_desc(desc_el.text if desc_el is not None else None)
        title_el = self.element.find(f"{{{SVG_NS}}}title")
        self.title = title_el.text if title_el is not None else None

    @property
    def id(self) -> str | None:
        return self.element.get("id")

    @property
    def path(self) -> tuple[str, ...]:
        return (*(self.parent.path if self.parent else ()), self.label)

    @property
    def is_hidden(self) -> bool:
        """style 里是否 ``display:none``（烘焙时图层可见性会被临时改写）。"""
        return "display:none" in (self.element.get("style") or "").replace(" ", "")

    def walk(self):
        """深度优先遍历自身与全部子层。"""
        yield self
        for child in self.children:
            yield from child.walk()


@dataclass
class MapObject:
    """objects.svg 里的一个物件（带 ``<desc>`` 或 ``<title>`` 的元素）。"""

    element: etree._Element
    tag: str
    layer: Layer | None
    desc: Desc
    title: str | None
    geometry: Geometry
    #: 元素自身的 transform
    local_transform: Matrix
    #: 含祖先在内的复合变换
    ctm: Matrix

    @property
    def terrain_nodes_readonly(self) -> bool:
        """旧节点工具不能无损处理这些 SVG 曲线，地形源必须保留原算法。"""
        return bool(self.layer and
                    (self.layer.path[0] == "height" or self.layer.path[0].startswith("alpha_")) and
                    any(segment.command.upper() in "ASQT" for segment in self.geometry.segments))

    def refresh(self) -> None:
        """从 element 重新解析几何、变换与 desc。"""
        self.geometry = parse_geometry(self.tag, self.element.attrib)
        self.local_transform = parse_transform(self.element.get("transform"))
        parent_ctm = self.layer.ctm if self.layer is not None else Matrix.identity()
        self.ctm = parent_ctm @ self.local_transform
        desc_el = self.element.find(f"{{{SVG_NS}}}desc")
        self.desc = parse_desc(desc_el.text if desc_el is not None else None)
        title_el = self.element.find(f"{{{SVG_NS}}}title")
        self.title = title_el.text if title_el is not None else None

    @property
    def id(self) -> str | None:
        return self.element.get("id")

    @property
    def label(self) -> str | None:
        """``inkscape:label``；RWR 用 ``#mesh`` / ``#wall`` 之类做类型标记。"""
        return self.element.get(LABEL_ATTR)

    @property
    def template(self) -> str | None:
        return self.desc.get("template")

    @property
    def name(self) -> str | None:
        """模板定义的名字（``name = xxx;``）。"""
        return self.desc.get("name")

    @property
    def is_template_definition(self) -> bool:
        return "name" in self.desc

    @property
    def is_vehicle(self) -> bool:
        return self.desc.get("type") == "vehicle"

    # -- 坐标 -------------------------------------------------------------

    @property
    def svg_corner(self) -> tuple[float, float]:
        """**存储点**在 SVG 用户坐标系的位置（矩形即 x/y 属性那个左上角）。

        这是文件里写着的点，不是物件实际出现的位置——两者的区别见
        :attr:`svg_anchor`。
        """
        return self.ctm.apply(*self.geometry.anchor)

    @property
    def svg_center(self) -> tuple[float, float]:
        """形状中心在 SVG 用户坐标系的位置。"""
        return self.ctm.apply(*self.geometry.center)

    @property
    def svg_anchor(self) -> tuple[float, float]:
        """**引擎实际落点**在 SVG 用户坐标系的位置。"""
        return self.svg_center

    @property
    def world_corner(self) -> tuple[float, float]:
        """存储点的世界坐标（米）。"""
        return svg_to_world(*self.svg_corner)

    @property
    def world_center(self) -> tuple[float, float]:
        return svg_to_world(*self.svg_center)

    @property
    def world_anchor(self) -> tuple[float, float]:
        """引擎实际落点的世界坐标（米）。"""
        return svg_to_world(*self.svg_anchor)

    @property
    def heading(self) -> float:

        return heading_degrees(self.ctm)


@dataclass(frozen=True)
class Stats:


    element_count: int
    layer_count: int
    object_count: int
    desc_count: int
    title_count: int
    template_ref_count: int
    template_def_count: int
    vehicle_count: int


class ObjectsSvg:
    """一份 objects.svg 的语义视图，底层文档可原样回写。"""

    def __init__(self, document: SvgDocument) -> None:
        self.document = document
        self.warnings: list[ParseWarning] = []
        self.root_layers: list[Layer] = []
        self.objects: list[MapObject] = []
        self._by_id: dict[str, MapObject] = {}
        self._layer_by_path: dict[tuple[str, ...], Layer] = {}
        self._build()

    # -- 构造 -------------------------------------------------------------

    @classmethod
    def load(cls, path: str | os.PathLike[str]) -> ObjectsSvg:
        return cls(SvgDocument.load(Path(path)))

    @classmethod
    def from_bytes(cls, raw: bytes) -> ObjectsSvg:
        return cls(SvgDocument.from_bytes(raw))

    def _build(self) -> None:
        root = self.document.root
        self._visit(root, parent_layer=None, ctm=parse_transform(root.get("transform")))
        for obj in self.objects:
            if obj.layer and (obj.layer.path[0] == "height" or obj.layer.path[0].startswith("alpha_")):
                continue  # 地形路径交给 SVG 栅格器，不受引擎墙体路径语法限制。
            if any(seg.command in "Aa" for seg in obj.geometry.segments):

                # 遇到 A 会把 7 个弧参数当坐标读进去，生成跨图巨墙。
                self.warnings.append(
                    ParseWarning(
                        code="path_has_arc_command",
                        message=(
                            f"路径 {obj.id} 含 SVG 圆弧命令 A；引擎不支持该命令，"
                            "会把弧参数误当坐标，生成跨越整张地图的错误墙体。"
                            "请在 Inkscape 里把弧转成贝塞尔曲线（路径→对象转为路径）"
                        ),
                        element_id=obj.id,
                        layer_path=obj.layer.path if obj.layer else (),
                    )
                )
            if obj.geometry.has_curves:
                count = obj.geometry.engine_segment_count
                self.warnings.append(
                    ParseWarning(
                        code="path_has_curves",
                        message=(
                            f"路径 {obj.id} 含曲线段；引擎会按约 1m 的段长把它切成"
                            f"约 {count} 段折线、生成约 {count + 1} 根分隔柱"
                            ""
                        ),
                        element_id=obj.id,
                        layer_path=obj.layer.path if obj.layer else (),
                    )
                )

    def _visit(
        self, element: etree._Element, parent_layer: Layer | None, ctm: Matrix
    ) -> None:
        for child in element:
            if not isinstance(child.tag, str):  # 注释 / PI
                continue
            child_ctm = ctm @ parse_transform(child.get("transform"))

            if _is_layer(child):
                layer = Layer(
                    label=child.get(LABEL_ATTR) or "",
                    element=child,
                    parent=parent_layer,
                    ctm=child_ctm,
                )
                if parent_layer is None:
                    self.root_layers.append(layer)
                else:
                    parent_layer.children.append(layer)
                self._register_layer(layer)
                self._visit(child, parent_layer=layer, ctm=child_ctm)
                continue

            obj = self._make_object(child, parent_layer, child_ctm)
            if obj is not None:
                self.objects.append(obj)
                if parent_layer is not None:
                    parent_layer.objects.append(obj)
                if obj.id:
                    self._by_id.setdefault(obj.id, obj)

            # 普通 <g> 仍要下钻——物件常常裹在组里
            self._visit(child, parent_layer=parent_layer, ctm=child_ctm)

    def _register_layer(self, layer: Layer) -> None:
        path = layer.path
        if path in self._layer_by_path:
            self.warnings.append(
                ParseWarning(
                    code="duplicate_layer_path",
                    message=f"图层路径重复：{'/'.join(path)}，按第一个出现的处理",
                    element_id=layer.id,
                    layer_path=path,
                )
            )
            return
        self._layer_by_path[path] = layer

    def _make_object(
        self, element: etree._Element, layer: Layer | None, ctm: Matrix
    ) -> MapObject | None:
        desc_el = element.find(f"{{{SVG_NS}}}desc")
        title_el = element.find(f"{{{SVG_NS}}}title")
        tag = etree.QName(element).localname
        terrain_shape = (layer is not None and layer.path and
                         (layer.path[0] == "height" or layer.path[0].startswith("alpha_")) and
                         tag in {"path", "rect", "circle", "ellipse", "polygon", "polyline"} and
                         bool(element.get("id")))
        if terrain_shape and tag == "path":

            terrain_shape = not any(segment.command.upper() in "ASQT"
                                    for segment in parse_geometry(tag, element.attrib).segments)
        # 没有 desc 也没有 title 的元素通常是 Inkscape 装饰/结构噪声，丢掉。

        # 模板、title 可选，label 是引擎唯一恒定标记）。之前一律丢，导致 map1 的 59 个


        if desc_el is None and title_el is None:
            if element.get(LABEL_ATTR) not in _LABEL_ONLY_MARKERS and not terrain_shape:
                return None
        return MapObject(
            element=element,
            tag=tag,
            layer=layer,
            desc=parse_desc(desc_el.text if desc_el is not None else None),
            title=title_el.text if title_el is not None else None,
            geometry=parse_geometry(tag, element.attrib),
            local_transform=parse_transform(element.get("transform")),
            ctm=ctm,
        )


    def index_snapshot(self) -> tuple:
        """物件索引的浅快照，供增删类命令的撤销还原。"""
        return (
            list(self.objects),
            {id(layer): list(layer.objects) for layer in self.all_layers},
            dict(self._by_id),
            list(self.root_layers), dict(self._layer_by_path),
        )

    def restore_index(self, snapshot: tuple) -> None:
        objects, per_layer, by_id, roots, layer_by_path = snapshot
        self.root_layers[:] = roots
        self._layer_by_path = dict(layer_by_path)
        self.objects[:] = objects
        for layer in self.all_layers:
            saved = per_layer.get(id(layer))
            if saved is not None:
                layer.objects[:] = saved
        self._by_id.clear()
        self._by_id.update(by_id)

    def forget(self, obj: MapObject) -> None:
        """把物件从索引里摘掉（元素已被 SvgDocument 删除）。"""
        if obj in self.objects:
            self.objects.remove(obj)
        if obj.layer is not None and obj in obj.layer.objects:
            obj.layer.objects.remove(obj)
        if obj.id and self._by_id.get(obj.id) is obj:
            del self._by_id[obj.id]

    def adopt_root_layer(self, element: etree._Element) -> Layer:
        """把新建顶层图层及其子物件注册进编辑索引。"""
        layer = Layer(label=element.get(LABEL_ATTR) or "", element=element,
                      ctm=parse_transform(self.document.root.get("transform")) @
                      parse_transform(element.get("transform")))
        self.root_layers.append(layer)
        self._register_layer(layer)
        self._visit(element, parent_layer=layer, ctm=layer.ctm)
        return layer

    def adopt(self, element: etree._Element, layer: "Layer | None") -> MapObject:
        """把新插入的元素接进索引，返回对应的 :class:`MapObject`。

        ctm 沿用所在图层的矩阵——新元素是插在同一个图层里的兄弟节点。
        """
        ctm = layer.ctm if layer is not None else Matrix.identity()
        ctm = ctm @ parse_transform(element.get("transform"))
        obj = self._make_object(element, layer, ctm)
        if obj is None:
            raise ValueError("插入的元素既没有 desc 也没有 title，不构成物件")
        self.objects.append(obj)
        if layer is not None:
            layer.objects.append(obj)
        if obj.id:
            self._by_id.setdefault(obj.id, obj)
        return obj

    # -- 查询 -------------------------------------------------------------

    @property
    def all_layers(self) -> list[Layer]:
        return [layer for root in self.root_layers for layer in root.walk()]

    def layer_by_path(self, path: tuple[str, ...]) -> Layer | None:
        return self._layer_by_path.get(tuple(path))

    def object_by_id(self, element_id: str) -> MapObject | None:
        return self._by_id.get(element_id)

    @property
    def vehicles(self) -> list[MapObject]:
        return [o for o in self.objects if o.is_vehicle]

    @property
    def instances(self) -> list[MapObject]:
        """引用模板的物件实例。"""
        return [o for o in self.objects if o.template is not None]

    @property
    def template_definitions(self) -> list[MapObject]:
        return [o for o in self.objects if o.is_template_definition]

    @property
    def stats(self) -> Stats:
        descs = self.document.root.iter(f"{{{SVG_NS}}}desc")
        desc_count = 0
        template_refs = 0
        template_defs = 0
        vehicles = 0
        for el in descs:
            desc_count += 1
            parsed = parse_desc(el.text)
            template_refs += len(parsed.get_all("template"))
            template_defs += len(parsed.get_all("name"))
            vehicles += sum(1 for v in parsed.get_all("type") if v == "vehicle")
        return Stats(
            element_count=len(self.document.elements()),
            layer_count=len(self.all_layers),
            object_count=len(self.objects),
            desc_count=desc_count,
            title_count=sum(1 for _ in self.document.root.iter(f"{{{SVG_NS}}}title")),
            template_ref_count=template_refs,
            template_def_count=template_defs,
            vehicle_count=vehicles,
        )

    # -- 编辑 -------------------------------------------------------------

    def set_object_svg_corner(self, obj: MapObject, x: float, y: float) -> None:
        """按 SVG 局部坐标改写矩形锚点（最小 diff 回写）。"""
        if obj.geometry.kind != "rect":
            raise ValueError(f"{obj.tag} 不是矩形，改坐标请直接改 d/transform")
        self.document.set_attr(obj.element, "x", _fmt(x))
        self.document.set_attr(obj.element, "y", _fmt(y))
        obj.geometry.anchor = (x, y)

    def save(self, path: str | os.PathLike[str] | None = None) -> Path:
        return self.document.save(path)


def _is_layer(element: etree._Element) -> bool:
    return element.get(GROUPMODE_ATTR) == "layer"


def _fmt(value: float) -> str:
    """数值转字符串，整数不带小数尾巴（贴近 Inkscape 的写法）。"""
    if value == int(value):
        return str(int(value))
    return repr(value)
