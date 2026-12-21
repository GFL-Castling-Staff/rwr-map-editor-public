"""地形材质层（splat）的声明表。"""

from __future__ import annotations

from dataclasses import dataclass

from rwrmap.core.objects_svg import ObjectsSvg


MATERIALS_LAYER = "materials"

#: ``terrain5_combined_alpha.png`` 只有 RGBA 四个通道，装得下 4 个 alpha 层
COMBINED_ALPHA_CHANNELS = 4


@dataclass(frozen=True)
class TerrainLayer:
    """一层地表材质。``alpha`` 为 None 的是基底层（通常是 index 0 的 dirt）。"""

    index: int
    texture: str
    alpha: str | None = None

    object_id: str | None = None

    @property
    def material(self) -> str:
        """材质名，即去掉后缀的贴图名（``grass.png`` → ``grass``）。"""
        return self.texture.rsplit(".", 1)[0]

    @property
    def alpha_material(self) -> str | None:
        """alpha 文件对应的材质名（``terrain5_alpha_grass.png`` → ``grass``）。"""
        if not self.alpha:
            return None
        name = self.alpha.rsplit("/", 1)[-1]
        prefix = "terrain5_alpha_"
        if name.startswith(prefix):
            name = name[len(prefix):]
        return name.rsplit(".", 1)[0]


@dataclass(frozen=True)
class MaterialEntry:
    """materials 层里一条**非地形层**的定义，供只读浏览器展示（问题 A：v1 只读）。"""

    label: str  # inkscape:label，用作分组（#material / #building_style / …）
    object_id: str
    name: str  # desc 里的 name=，没有就用 id
    desc_text: str


def materials_entries(objects: ObjectsSvg) -> list[MaterialEntry]:
    """materials 层里除 ``#terrain_layer`` 外的全部定义，按文档顺序。"""
    entries: list[MaterialEntry] = []
    for obj in objects.objects:
        if not obj.layer or obj.layer.path[0] != MATERIALS_LAYER:
            continue
        if obj.label == "#terrain_layer":
            continue  # 地形层归可编辑面板
        desc_el = obj.element.find("{http://www.w3.org/2000/svg}desc")
        text = (desc_el.text or "").strip() if desc_el is not None else ""
        entries.append(MaterialEntry(
            label=obj.label or "(无 label)",
            object_id=obj.id or "",
            name=obj.desc.get("name") or obj.id or "",
            desc_text=text,
        ))
    return entries


def terrain_layers(objects: ObjectsSvg) -> list[TerrainLayer]:
    """从 materials 层读出地形材质声明，**按 index 升序**。

    判据是"同时有 index 和 texture 两个键"——materials 层里还混着建筑样式、树、
    窗格序列等别的定义，不能按图层名一把抓。index 不是数字的条目直接跳过。
    """
    layers: list[TerrainLayer] = []
    for obj in objects.objects:
        if not obj.layer or obj.layer.path[0] != MATERIALS_LAYER:
            continue
        desc = obj.desc
        raw_index = desc.get("index")
        texture = desc.get("texture")
        if raw_index is None or not texture:
            continue
        try:
            index = int(raw_index.strip())
        except ValueError:
            continue
        alpha = desc.get("alpha")
        layers.append(TerrainLayer(
            index=index, texture=texture.strip(),
            alpha=alpha.strip() if alpha else None, object_id=obj.id,
        ))
    layers.sort(key=lambda layer: layer.index)
    return layers


def alpha_layers(layers: list[TerrainLayer]) -> list[TerrainLayer]:
    """只要带 alpha 的那些（基底层不占 combined_alpha 的通道）。"""
    return [layer for layer in layers if layer.alpha]


def unused_alpha_files(
    layers: list[TerrainLayer], on_disk: list[str] | set[str]
) -> list[str]:
    """磁盘上有、但没有任何一层声明引用的 alpha 材质名。

    map11 的 asphalt / sand、map7 的 asphalt 就是这种：文件在，引擎根本不读。
    """
    declared = {layer.alpha_material for layer in layers if layer.alpha}
    return sorted(set(on_disk) - declared)
