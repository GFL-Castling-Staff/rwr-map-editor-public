"""将道具实例按网格、子网格和材质组织成绘制批次。"""

from collections import Counter, defaultdict
from dataclasses import replace

from PIL import Image

from rwrmap.core.models import resolve_template
from rwrmap.ui.view3d import BoxInstancing, TerrainGeometry, TerrainTexture, CUBE_UNIT


class ModelBatches:
    def __init__(self, library):
        self.library = library
        self.geometry = {}
        self.textures = {}
        self.tables = {}
        self.fallback = BoxInstancing([])
        self.draws = []
        self.reasons = Counter()
        self.missing = {}
        self.count = 0
        self.non_mesh = 0

    def build(self, boxes, descs, templates):
        self.reasons.clear()
        self.missing.clear()
        self.count = 0
        self.non_mesh = 0
        fallback = []
        resolved = []
        for box in boxes:
            desc = descs.get(box.object_id, {})
            name = desc.get("template", "")
            info = resolve_template(name, templates)
            model = desc.get("mesh_name") or info.get("mesh_name") or name
            path = self.library.assets.mesh_file(model)
            if not path:
                if not model or (not info.get("mesh_name") and not desc.get("mesh_name")
                                 and info.get("texture0")):
                    self.non_mesh += 1
                else:
                    self.reasons["找不到模型"] += 1
                    self.missing[box.object_id] = f"找不到模型 {model}"
                fallback.append(box)
                continue
            resolved.append((box, path, info))

        self.library.prepare(path for _, path, _ in resolved)
        groups = defaultdict(list)
        for box, path, info in resolved:
            if path not in self.library.parts:
                fallback.append(box)
                self.reasons["转换失败"] += 1
                self.missing[box.object_id] = f"{path.name} · {self.library.errors[path]}"
                continue
            self.count += 1
            x, y, z = box.center
            # 模型以自身原点落在地图锚点上。保留原尺寸，不按碰撞框拉伸。
            instance = replace(box, center=(x, y - box.size[1] / 2, z),
                               size=(CUBE_UNIT,) * 3, category="mesh")
            for i, part in enumerate(self.library.parts[path]):
                geo = (path, i)
                if geo not in self.geometry:
                    self.geometry[geo] = TerrainGeometry(part)
                slot = f"texture{i}" if f"texture{i}" in info else "texture0"
                tex = (info.get(slot, ""), info.get(slot + "_atlas_cell", ""))
                if info.get(slot + "_rect"):
                    tex += (info[slot + "_rect"],)
                if tex not in self.textures:
                    try:
                        image = self.library.texture(*tex)
                    except (OSError, ValueError, OverflowError, SyntaxError, Image.DecompressionBombError):
                        image = None
                    self.textures[tex] = TerrainTexture(image) if image else None
                if tex[0] and not self.textures[tex]:
                    self.reasons["缺失或不支持的贴图"] += 1
                groups[geo, tex].append(instance)

        self.fallback.set_boxes(fallback)
        new_tables = {}
        self.draws = []
        for key, instances in groups.items():
            geo, tex = key
            table = self.tables.get(key)
            if table is None:
                table = BoxInstancing(instances)
            else:
                table.set_boxes(instances)
            new_tables[key] = table
            self.draws.append(dict(shape=self.geometry[geo], instances=table, texture=self.textures[tex],
                                   foliage=False, opaque=False))
        for key in self.tables.keys() - new_tables.keys():
            self.tables[key].deleteLater()
        self.tables = new_tables

    def select(self, ids):
        for table in (self.fallback, *self.tables.values()):
            table.set_highlight(i for oid in ids for i in table.indices_of(oid))

    def offset(self, ids, dx, dz):
        for table in (self.fallback, *self.tables.values()):
            table.offset_instances((i for oid in ids for i in table.indices_of(oid)), dx, 0, dz)
