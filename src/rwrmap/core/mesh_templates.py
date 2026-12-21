from __future__ import annotations

import re
from dataclasses import dataclass
from xml.sax.saxutils import escape

from rwrmap.core.commands import ChangeSet, Command, InsertObject
from rwrmap.core.placement import PaletteItem


def is_mesh_template(obj) -> bool:
    """只收 materials 根层直接声明的规范 mesh 模板。"""
    return bool(
        obj.layer and obj.layer.path == ("materials",)
        and obj.layer.element.getparent() is obj.element.getroottree().getroot()
        and obj.element.getparent() is obj.layer.element
        and obj.label == "#mesh_template" and obj.name
        and obj.desc.get("mesh_name")
    )


def template_palette(objects) -> list[PaletteItem]:
    """定义也是可放置资源，不要求先有一个放置实例。"""
    return [PaletteItem(obj.name, "mesh", obj.id or "", (6.0, 6.0),
                        f"template = {obj.name};")
            for obj in objects.objects if is_mesh_template(obj)]


class TemplateInputError(ValueError):
    """创建失败原因；field 指出该修正的输入项（"name" / "mesh"），None 表示与输入无关。"""

    def __init__(self, message: str, field: str | None = None):
        super().__init__(message)
        self.field = field


def create_mesh_template(session, name: str, mesh_name: str) -> str:
    """创建单条规范定义；失败不改变文档，成功可用一次撤销恢复。"""
    name, mesh_name = name.strip(), mesh_name.strip()
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*", name):
        raise TemplateInputError("模板名须以英文字母或下划线开头，只含字母、数字、下划线、点或短横线", "name")
    if (not mesh_name.lower().endswith(".mesh") or
            any(c.isspace() or c in ';=#<>/\\\"\'' for c in mesh_name) or
            mesh_name.lower() == ".mesh"):
        raise TemplateInputError("模型须为 .mesh 文件名，不含路径、空白或 desc 分隔符", "mesh")
    objects = session.objects
    if any(obj.name and obj.name.casefold() == name.casefold() for obj in objects.objects):
        raise TemplateInputError(f"本图已有名为 {name} 的定义，请使用另一个模板名", "name")
    if any((obj.desc.get("template") or "").casefold() == name.casefold()
           or (obj.title or "").casefold() == name.casefold()
           for obj in objects.objects):
        raise TemplateInputError(f"本图已有物件引用 {name}，请换名以免改变已有物件", "name")
    reference = next((obj for obj in objects.objects
                      if obj.layer and obj.layer.path == ("materials",)
                      and obj.layer.element.getparent() is objects.document.root
                      and obj.element.getparent() is obj.layer.element
                      and obj.id and objects.document.has_span(obj.element)), None)
    if reference is None:
        raise TemplateInputError("materials 层没有可用的原有定义；请先用新建地图向导建立地图，或补齐材料层")
    number = 1
    existing = {el.get("id") for el in objects.document.tree.getroot().iter()}
    while f"mesh_template_new{number}" in existing:
        number += 1
    new_id = f"mesh_template_new{number}"
    xml = (f'<rect id="{new_id}" inkscape:label="#mesh_template" '
           f'x="-200" y="{-60 * number}" width="40" height="40">'
           f'<title>{escape(name)}</title>'
           f'<desc>name = {escape(name)}; mesh_name = {escape(mesh_name)};</desc></rect>')
    command = InsertObject(reference.id, xml, new_id)
    command.label = "新建模型模板"
    session.execute(command)
    return new_id


@dataclass
class _InsertTemplateInstance(Command):
    """允许以物件层原有的子组作锚点，兼容只有 spawnpoints 的新地图。"""

    reference: object
    layer: object
    xml: str
    object_id: str

    def __post_init__(self):
        self.structural = True
        self.label = "放置模板实例"

    def targets(self, objects):
        return [self.reference]

    def run(self, objects):
        doc = objects.document
        element = doc.insert_after(self.reference, doc.indent_like(self.reference) + self.xml)
        objects.adopt(element, self.layer)
        return ChangeSet(added=(self.object_id,))


def place_template(session, item, world_x, world_y, mode=None) -> str:
    """本图模板只放到定义之后、当前模式可加载的顶层物件层。"""
    from rwrmap.core.placement import placement_xml
    from rwrmap.core.render_model import split_mode
    from rwrmap.core.transform import world_to_svg

    objects = session.objects
    definition = objects.object_by_id(item.source_id)
    doc = objects.document
    roots = list(doc.root)
    definition_index = roots.index(definition.layer.element)
    candidates = [layer for layer in objects.root_layers
                  if layer.element.getparent() is doc.root
                  and layer.label.lower().startswith("layer")
                  and roots.index(layer.element) > definition_index
                  and (mode is None or split_mode(layer.label)[1] in (None, mode))]
    for layer in candidates:
        anchor = next((el for el in reversed(list(layer.element)) if doc.has_span(el)), None)
        if anchor is None:
            continue
        cx, cy = layer.ctm.inverse().apply(*world_to_svg(world_x, world_y))
        number = 1
        ids = {el.get("id") for el in doc.root.iter()}
        while f"mesh_new{number}" in ids:
            number += 1
        new_id = f"mesh_new{number}"
        w, h = item.size
        xml = placement_xml(item, new_id, cx - w / 2, cy - h / 2)
        session.execute(_InsertTemplateInstance(anchor, layer, xml, new_id))
        return new_id
    raise ValueError("模板定义之后没有当前模式可用的 layer 物件层插入位置；请补齐物件层或切换模式")
