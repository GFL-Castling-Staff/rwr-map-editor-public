from __future__ import annotations

from rwrmap.core.objects_svg import MapObject, ObjectsSvg


TERRAIN_LAYER_LABEL = "#terrain_layer"


def unique_terrain_id(objects: ObjectsSvg) -> str:
    """生成一个不冲突的新地形层 id。"""
    n = 1
    while objects.object_by_id(f"terrain_layer_new{n}") is not None:
        n += 1
    return f"terrain_layer_new{n}"


def build_terrain_layer_xml(
    new_id: str,
    index: int,
    texture: str,
    alpha: str | None,
    reference: MapObject,
) -> str:
    """造一条新地形层的最小 rect。

    rect 的几何对引擎无意义（它只读 desc），沿用参照层的尺寸、把 y 往下挪一格避免
    和参照完全重叠——纯粹让它在 Inkscape 里也不至于叠死。
    """
    el = reference.element

    def _f(name: str, default: str) -> str:
        return el.get(name) or default

    x = _f("x", "0")
    height = _f("height", "50")
    width = _f("width", "77")
    try:
        y = str(float(_f("y", "0")) + float(height) + 10.0)
    except ValueError:
        y = _f("y", "0")

    desc = f"index = {int(index)}; texture = {texture};"
    if alpha:
        desc += f" alpha = {alpha};"
    return (
        f'<rect inkscape:label="{TERRAIN_LAYER_LABEL}" '
        f'x="{x}" y="{y}" width="{width}" height="{height}" id="{new_id}">'
        f"<desc>{desc}</desc></rect>"
    )
