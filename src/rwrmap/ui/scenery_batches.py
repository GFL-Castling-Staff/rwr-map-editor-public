"""按树种、建筑表面和图集切片合批。所有装饰仍归属原物件 ID。"""

from collections import defaultdict
from dataclasses import replace
import math
import re
import zlib

from PIL import Image

from rwrmap.core import scenery
from rwrmap.core.models import resolve_template
from rwrmap.ui.view3d import BoxInstancing, TerrainGeometry, TerrainTexture, CUBE_UNIT


def _number(text, default, low, high):
    try:
        value = float(str(text).rstrip("f").split()[0])
        if math.isfinite(value):
            return max(low, min(value, high))
    except (IndexError, ValueError):
        pass
    return default


def _color(style, key, default):
    value = style.get(key, key).strip()
    if re.fullmatch(r"#[\da-fA-F]{6}", value):
        return tuple(bytes.fromhex(value[1:]))
    return default


def _paint(obj):
    if obj is None:
        return {}
    style = {key: obj.element.get(key, "") for key in ("stroke", "fill")}
    for item in obj.element.get("style", "").split(";"):
        key, _, value = item.partition(":")
        if key.strip() in style:
            style[key.strip()] = value.strip()
    return style


class SceneryBatches:
    def __init__(self, library):
        self.library = library
        self.geometry = {}
        self.textures = {}
        self.tables = {}
        self.draws = []
        self.missing = set()
        self.fallback = BoxInstancing([])

    def _texture(self, name, cell="", *, opaque=False):
        if not name or name.casefold() == "none":
            return None
        key = name, cell, opaque
        if key not in self.textures:
            try:
                image = self.library.texture(name, cell)
            except (OSError, ValueError, OverflowError, SyntaxError, Image.DecompressionBombError):
                image = None
            if image is not None and opaque:
                # 屋面与墙面细节是在 SVG 颜色上叠加的透明图案。
                base = Image.new("RGB", image.size, "white")
                base.paste(image, mask=image.getchannel("A"))
                image = base
            self.textures[key] = TerrainTexture(image) if image else None
        if self.textures[key] is None:
            self.missing.add(key)
        return self.textures[key]

    def _add(self, box, geo, tex, center, size, tint, yaw=None):
        if geo not in self.geometry:
            self.geometry[geo] = TerrainGeometry(scenery.surface(*geo))
        self._groups[geo, tex].append(replace(
            box, center=center, category="mesh", size=tuple(s*CUBE_UNIT for s in size),
            yaw=box.yaw if yaw is None else yaw, tint=tint))

    def _tree(self, box, desc, info, seed):
        x, y, z = box.center
        base = y - box.size[1]/2
        lo = _number(info.get("min_height"), 5., 1, 80)
        hi = _number(info.get("max_height"), max(lo, 8.), lo, 80)
        height = _number(desc.get("height"), lo+(hi-lo)*(seed % 97)/96, .5, 80)
        radius = height*(.65 + .12*((seed >> 8) % 7)/6)
        branches = int(_number(info.get("number_of_branches"), 10, 3, 15))
        key = seed % 4, branches
        if ("bark", key) not in self.geometry:
            bark, leaves = scenery.tree(*key)
            self.geometry["bark", key] = TerrainGeometry(bark)
            self.geometry["leaves", key] = TerrainGeometry(leaves)
        size = (radius, height, radius)
        origin = (x, base, z)
        yaw = float(seed % 360)
        bark = self._texture(info.get("detail_texture"), info.get("detail_texture_atlas_cell", ""))
        self._add(box, ("bark", key), bark, origin, size, (235, 225, 209) if bark else (104, 78, 56), yaw)
        if "dead" in desc.get("material", "").casefold():
            return
        leaves = self._texture("leaf.png")
        light = (seed >> 4) % 90
        tint = (118+light, 125+light, 85+light) if leaves else (61, 103, 51)
        self._add(box, ("leaves", key), leaves, origin, size, tint, yaw)

    def _building(self, box, desc, info, seed, style, templates, groups):
        x, y, z = box.center
        width, height, depth = box.size
        base = y - height/2
        wall = _color(style, info.get("color", "stroke"), (204, 193, 162))
        roof = _color(style, info.get("roof_color", "fill"), (142, 101, 81))
        detail = self._texture(info.get("detail_texture"), info.get("detail_texture_atlas_cell", ""), opaque=True)
        scale = _number(info.get("detail_texture_scale"), 3, .25, 100)
        floors = max(1, min(10, round(height / 3.6)))
        for side, (length, span) in enumerate(((width,depth),(depth,width))*2):
            yaw = box.yaw + 90*side
            sn, cs = math.sin(math.radians(yaw)), math.cos(math.radians(yaw))
            def position(dx, dy, outset=0):
                return (x+cs*dx+sn*(span/2+outset), base+dy, z-sn*dx+cs*(span/2+outset))
            self._add(box, ("face", min(16,max(1,round(length/scale))), min(8,max(1,round(height/scale)))),
                      detail, position(0, 0), (length, height, 1), wall, yaw)
            columns = min(24, max(1, round(length/3.5)))
            for floor in range(floors):
                pattern = info.get(("1st" if floor == 0 else "other") + f"_floor_{side+1}")
                if not pattern:
                    continue
                atlas = info.get("atlas_texture", "building_atlas.png")
                sequence = templates.get(pattern, {}).get("sequence", pattern).split(",")
                for col in range(columns):
                    name = sequence[col % len(sequence)].strip()
                    tiles = groups.get(name, "").split()
                    if not tiles:
                        continue
                    tile = tiles[(seed+side+col+floor) % len(tiles)]
                    if not re.fullmatch(r"[0-7],[0-3]", tile):
                        continue
                    tex = self._texture(atlas, tile.replace(",", " ")+" 8 4")
                    if tex:
                        dx = length*((col+.5)/columns-.5)
                        self._add(box, ("face",), tex, position(dx, floor*height/floors, .025),
                                  (min(length/columns, 2.3), height/floors, 1), (255, 255, 255), yaw)
        raised = desc.get("roof_type") == "elevated"
        tex = self._texture(info.get("roof_texture"), info.get("roof_texture_atlas_cell", ""), opaque=True)
        scale = _number(info.get("roof_texture_scale", info.get("roof_scale")), 4, .25, 80)
        a, b = max(width, depth), min(width, depth)
        u, v = min(12, max(1, round(a/scale))), min(10, max(1, round(b/scale)))
        self._add(box, ("raised" if raised else "flat", u, v), tex, (x, base+height, z),
                  (a+.2, min(2.2, b*.18), b+.2), roof, box.yaw+(90 if depth>width else 0))

    def build(self, boxes, descs, templates, objects):
        self.missing.clear()
        self._groups = defaultdict(list)
        self.draws = []
        groups = {}
        if objects is not None and boxes and boxes[0].category == "building":
            for item in objects.objects:
                if item.label == "#texture_groups":
                    groups.update(item.desc.to_dict())
        for box in boxes:
            desc = descs.get(box.object_id, {})
            info = resolve_template(desc.get("material", ""), templates)
            seed = zlib.crc32((box.object_id or "").encode())
            if box.category == "tree":
                self._tree(box, desc, info, seed)
            else:
                obj = objects.object_by_id(box.object_id) if objects is not None else None
                self._building(box, desc, info, seed, _paint(obj), templates, groups)
        tables = {}
        for key, instances in self._groups.items():
            geo, tex = key
            table = self.tables.get(key)
            if table is None:
                table = BoxInstancing(instances)
            else:
                table.set_boxes(instances)
            tables[key] = table
            self.draws.append(dict(shape=self.geometry[geo], instances=table, texture=tex,
                                   foliage=geo[0] == "leaves",
                                   opaque=geo[0] != "leaves" and geo != ("face",)))
        self._groups.clear()
        for key in self.tables.keys() - tables.keys():
            self.tables[key].deleteLater()
        self.tables = tables

    def select(self, ids):
        for table in self.tables.values():
            table.set_highlight(i for oid in ids for i in table.indices_of(oid))

    def offset(self, ids, dx, dz):
        for table in self.tables.values():
            table.offset_instances((i for oid in ids for i in table.indices_of(oid)), dx, 0, dz)
