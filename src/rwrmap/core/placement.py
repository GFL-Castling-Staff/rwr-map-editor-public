from __future__ import annotations

from dataclasses import dataclass

from rwrmap.core.commands import InsertObject
from rwrmap.core.objects_svg import MapObject, ObjectsSvg
from rwrmap.core.transform import world_to_svg

#: 放置分类 → 新 id 的前缀
_ID_PREFIX = {
    "vehicle": "spawn_new",
    "mesh": "mesh_new",
    "wall": "wall_new",
    "ladder": "ladder_new",
    "other": "obj_new",
}


#: 放置只用这个尺寸、只旋转不缩放；偏离由校验规则警告
GOLDEN_LADDER_SIZE = (6.0, 2.25)


@dataclass(frozen=True)
class PaletteItem:
    """物件面板里的一项：一个可放置的样品。

    放置时克隆 ``source_id`` 那个元素的 ``<desc>``，套最小 rect 壳。
    """

    #: 面板显示名（模板名 / 载具名）
    name: str
    #: 分类：vehicle / mesh / wall / other
    kind: str
    #: 样品元素 id（放置时克隆它的 desc 与尺寸）
    source_id: str
    #: 样品尺寸（svg 用户单位，本地坐标），放置时沿用
    size: tuple[float, float]
    #: desc 原文（verbatim 复用）；None 表示样品无 desc
    desc_text: str | None

    @property
    def mode_dependent(self) -> bool:

        if self.kind != "vehicle" or not self.desc_text:
            return False
        return any(
            part.strip().startswith("key") and "=" in part
            for part in self.desc_text.split(";")
        )


def _desc_text(obj: MapObject) -> str | None:
    from lxml import etree

    desc = obj.element.find("{http://www.w3.org/2000/svg}desc")
    if desc is None:
        return None
    return (desc.text or "").strip() or None


def _rect_size(obj: MapObject) -> tuple[float, float]:
    el = obj.element
    try:
        return (float(el.get("width") or 0.0), float(el.get("height") or 0.0))
    except ValueError:
        return (0.0, 0.0)


def classify_object(obj: MapObject) -> str:
    """物件的放置分类：vehicle / mesh / wall / other。"""
    return _classify(obj)


def _classify(obj: MapObject) -> str:
    if obj.label == "#ladder":
        return "ladder"
    if obj.is_vehicle:
        return "vehicle"
    # #mesh 既可能标在元素自身（materials 样品），也可能标在所属图层
    if obj.label == "#mesh" or (obj.layer is not None and obj.layer.label == "#mesh"):
        return "mesh"
    if obj.tag == "path":
        return "wall"
    return "other"


def collect_palette(objects: ObjectsSvg) -> list[PaletteItem]:
    """从本图收集可放置样品：materials 样品 + #mesh 静态物 + 载具样品。

    只收**矩形/带 desc 的样品**（放置逻辑目前套 rect 壳）；按 (kind, desc) 去重，
    让面板不出现一堆同款。路径类墙（clone 需要复制 d，留给后续）暂不收。
    """
    seen: set[tuple[str, str]] = set()
    # 梯子是引擎内建物件（无 desc/模板），做成常驻内建项：金标尺寸、双标记生成
    items: list[PaletteItem] = [
        PaletteItem(
            name="梯子 ladder", kind="ladder", source_id="",
            size=GOLDEN_LADDER_SIZE, desc_text=None,
        )
    ]
    for obj in objects.objects:
        if obj.tag != "rect":
            continue
        if obj.is_template_definition:
            continue
        kind = _classify(obj)
        if kind == "ladder":
            continue  # 梯子用常驻内建项（金标），不逐个收样品
        desc = _desc_text(obj)
        if kind == "other" and not desc:
            continue  # 没语义的裸矩形不进面板
        key = (kind, desc or obj.title or obj.id or "")
        if key in seen:
            continue
        seen.add(key)
        name = _palette_name(obj, kind, desc)
        items.append(
            PaletteItem(
                name=name,
                kind=kind,
                source_id=obj.id or "",
                size=_rect_size(obj),
                desc_text=desc,
            )
        )
    from rwrmap.core.mesh_templates import template_palette
    from rwrmap.core.desc import parse_desc

    definitions = template_palette(objects)
    names = {item.name for item in definitions}
    # 按引用语义去重，并保留定义的 source_id，使后续每次放置都走安全物件层路径。
    items = [item for item in items if not (
        item.kind == "mesh" and
        (parse_desc(item.desc_text).get("template") or item.name) in names)]
    items.extend(definitions)
    return items


def _palette_name(obj: MapObject, kind: str, desc: str | None) -> str:
    if obj.title:
        return obj.title
    if desc:
        # 取有意义的那个 value 当名字：优先 key/template/name，跳过泛泛的 type=vehicle
        fields = {}
        for part in desc.split(";"):
            if "=" in part:
                k, v = part.split("=", 1)
                fields[k.strip()] = v.strip()
        for key in ("key", "template", "name", "wall_template", "material"):
            if fields.get(key):
                # cargo_truck.vehicle → cargo_truck
                return fields[key].split(".")[0]
        for value in fields.values():
            if value and value != "vehicle":
                return value
    return obj.id or kind


def unique_id(objects: ObjectsSvg, kind: str) -> str:
    """生成一个当前图里不冲突的新 id。"""
    prefix = _ID_PREFIX.get(kind, _ID_PREFIX["other"])
    n = 1
    while objects.object_by_id(f"{prefix}{n}") is not None:
        n += 1
    return f"{prefix}{n}"


def _escape(text: str) -> str:
    return (
        text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    )


def placement_xml(
    item: PaletteItem, new_id: str, corner_x: float, corner_y: float
) -> str:
    """生成放置用的最小 rect XML（本地坐标的左上角 corner_x/corner_y）。"""
    w, h = item.size
    if item.kind == "ladder":

        return (
            f'<rect inkscape:label="#ladder" x="{_num(corner_x)}" y="{_num(corner_y)}" '
            f'width="{_num(w)}" height="{_num(h)}" id="{new_id}">'
            f"<title>ladder</title></rect>"
        )
    attrs = [
        f'x="{_num(corner_x)}"',
        f'y="{_num(corner_y)}"',
        f'width="{_num(w)}"',
        f'height="{_num(h)}"',
        f'id="{new_id}"',
    ]
    if item.kind == "mesh":
        # #mesh 静态物：靠 inkscape:label 标记（root 已声明 xmlns:inkscape）
        attrs.insert(0, 'inkscape:label="#mesh"')
    inner = f"<desc>{_escape(item.desc_text)}</desc>" if item.desc_text else ""
    return f"<rect {' '.join(attrs)}>{inner}</rect>"


def _num(value: float) -> str:
    if value == int(value):
        return str(int(value))
    return f"{value:.4f}".rstrip("0").rstrip(".")
