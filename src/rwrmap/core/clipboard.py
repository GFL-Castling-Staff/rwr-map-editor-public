"""同图多选复制，粘贴按原图层换算世界位移，事务式撤销。"""

from copy import deepcopy
from dataclasses import dataclass
from lxml import etree

from rwrmap.core.commands import Command, ChangeSet
from rwrmap.core.transform import Matrix, parse_transform


def capture(objects, selection):
    result = []
    for obj in objects.objects:
        if not obj.id or obj.id not in selection:
            continue
        if (obj.layer is None or obj.layer.path[0] == "materials"
                or obj.element.getparent() is not obj.layer.element
                or obj.tag not in {"rect", "circle", "ellipse", "path", "polyline", "polygon"}
                or any(c.get("id") and etree.QName(c).localname not in ("title", "desc")
                       for c in obj.element.iterdescendants())):
            raise ValueError(f"{obj.id} 暂不支持安全复制，请用物件库放置")
        result.append((obj.layer.path, deepcopy(obj.element), obj.world_center))
    if not selection or len(result) != len(selection):
        raise ValueError("请选中可复制的图层物件")
    return result


@dataclass
class Paste(Command):
    items: list
    offset: float
    world: tuple

    def __post_init__(self):
        self.structural = True
        self.label = "粘贴物件"

    def targets(self, objects):
        result = []
        for path, _, _ in self.items:
            layer = objects.layer_by_path(path)
            if layer is None:
                raise ValueError("原图层不存在")
            if layer.element not in result:
                result.append(layer.element)
        return result

    def run(self, objects):
        taken = {e.get("id") for e in objects.document.root.iter()}
        added = []
        index = 1
        for path, source, center in self.items:
            if not all(0 <= c + self.offset <= bound for c, bound in zip(center, self.world)):
                raise ValueError("粘贴后物件中心超出地图")
            while f"copy_{index}" in taken:
                index += 1
            oid = f"copy_{index}"
            taken.add(oid)
            layer = objects.layer_by_path(path)
            dx, dy = layer.ctm.inverse().apply_vector(2*self.offset, 2*self.offset)
            elem = deepcopy(source)
            elem.set("id", oid)
            for child in elem.iterdescendants():
                if child.get("id"):
                    suffix = 1
                    while f"{oid}_meta{suffix}" in taken:
                        suffix += 1
                    child.set("id", f"{oid}_meta{suffix}")
                    taken.add(child.get("id"))
            transform = Matrix.translate(dx, dy) @ parse_transform(elem.get("transform"))
            elem.set("transform", "matrix(" + " ".join(map(str, transform.as_tuple())) + ")")
            fragment = etree.tostring(elem, encoding="unicode", with_tail=False)
            created = objects.document.append_child(layer.element, "\n" + fragment + "\n")
            objects.adopt(created, layer)
            added.append(oid)
        return ChangeSet(added=tuple(added))
