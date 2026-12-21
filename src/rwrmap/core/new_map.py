# -*- coding: utf-8 -*-


from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PIL import Image


PIXELS_PER_METER = 2.0

#: 每个阵营基地的填充色（仅装饰，引擎认 faction_index）。够 6 个阵营用。
_FACTION_FILLS = ["#4060c0", "#80ff00", "#c08040", "#c0c040", "#c040c0", "#40c0c0"]


@dataclass
class NewMapSpec:
    """新建地图的参数。默认 = 1024m 平地、2 阵营。"""

    name: str = "new_map"
    #: 世界边长（米，正方形）
    world_size_m: int = 1024
    #: heightmap 边长（px）；同时是 terrain.cfg PageSize。常见 513 / 1025
    page_size: int = 513
    #: 高度上限（米）
    max_height: int = 25
    #: 阵营数（≥2 才能对打出生）
    factions: int = 2
    #: 基底地表贴图（从 vanilla/textures 解析，不本地拷）
    ground_texture: str = "dirt.png"
    #: 平地灰度（0~255）；height = gray×MaxHeight/255，>0 即在水面之上
    flat_gray: int = 128

    def __post_init__(self) -> None:
        if self.factions < 2:
            raise ValueError("至少要 2 个阵营才能对打出生")
        if self.factions > len(_FACTION_FILLS):
            raise ValueError(f"最多支持 {len(_FACTION_FILLS)} 个阵营")
        if not (1 <= self.flat_gray <= 255):
            raise ValueError("flat_gray 要在 1~255（0 是水面，平地要 >0）")
        if self.page_size < 2:
            raise ValueError("page_size 太小")


# 各文件内容


def _terrain_cfg(spec: NewMapSpec) -> str:
    return (
        "DetailTile=1\n"
        "PageSource=Heightmap\n"
        "Heightmap.image=terrain5_heightmap.png\n"
        f"PageSize={spec.page_size}\n"
        "TileSize=33\n"
        "MaxPixelError=2\n"
        f"PageWorldX={spec.world_size_m}\n"
        f"PageWorldZ={spec.world_size_m}\n"
        f"MaxHeight={spec.max_height}\n"
        "MaxMipMapLevel=5\n"
        "VertexNormals=yes\n"
        "VertexColors=No\n"
        "CustomMaterialName=Terrain\n"
    )


def _map_config(spec: NewMapSpec) -> str:
    factions = "\n".join(
        f'\t<faction file="{f}.xml" />'
        for f in ("green", "grey", "brown", "blue", "violet", "aqua")[: spec.factions]
    )
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f'<map_config min_factions="{spec.factions}" max_factions="{spec.factions}">\n'
        f"{factions}\n\n"
        '\t<weapon file="all_weapons.xml" />\n'
        '\t<projectile file="all_throwables.xml" />\n'
        '\t<call file="all_calls.xml" />\n'
        '\t<carry_item file="all_carry_items.xml" />\n'
        '\t<vehicle file="all_vehicles.xml" />\n\n'
        '\t<include_layer name="bases.default" />\n'
        '\t<include_layer name="layer1.default" />\n'
        "</map_config>\n"
    )


def _init_match(spec: NewMapSpec) -> str:
    facs = "\n".join('    <faction ai_accuracy="0.9" />' for _ in range(spec.factions))
    return (
        "<commands>\n"
        '  <command class="start_game"\n'
        '      vehicles="1" max_soldiers="60" player_bot_compensation="0"\n'
        '      xp_multiplier="1.0" rp_multiplier="1.0" friendly_fire="0"\n'
        '      base_capture_system="any">\n'
        f"{facs}\n"
        "  </command>\n"
        "</commands>\n"
    )


def _base_positions(spec: NewMapSpec) -> list[tuple[float, float]]:
    """各阵营基地中心（世界米）。2 阵营对角，多阵营均布圆周。"""
    import math

    w = spec.world_size_m
    if spec.factions == 2:
        inset = w * 0.22
        return [(inset, inset), (w - inset, w - inset)]
    cx = cy = w / 2
    r = w * 0.32
    out = []
    for i in range(spec.factions):
        a = 2 * math.pi * i / spec.factions - math.pi / 2
        out.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return out


def _objects_svg(spec: NewMapSpec) -> str:
    px = spec.world_size_m * PIXELS_PER_METER  # svg 边长
    base_w, base_h = 90.0, 90.0  # 基地占地（米）
    spawn = 2.375  # spawnrect 半边（≈4.75px）

    # materials：一个基底地表层（off-canvas 调色板，负 x）
    materials = (
        '    <rect\n'
        '       inkscape:label="#terrain_layer"\n'
        '       x="-200" y="0" width="40" height="40"\n'
        '       id="terrain_layer_0"\n'
        '       style="display:inline;fill:#b0a080">'
        f"<desc id=\"desc_tl0\">index = 0; \ntexture = {spec.ground_texture}; "
        "\nscale = 0.01 0.01; \ntag = ground;</desc></rect>\n"
    )

    bases_xml = []
    spawns_xml = []
    for i, (wx, wy) in enumerate(_base_positions(spec)):
        fill = _FACTION_FILLS[i]
        bx = (wx - base_w / 2) * PIXELS_PER_METER
        by = (wy - base_h / 2) * PIXELS_PER_METER
        bw = base_w * PIXELS_PER_METER
        bh = base_h * PIXELS_PER_METER
        bases_xml.append(
            f'      <rect\n'
            f'         inkscape:label="#rect{6541 + i}_base"\n'
            f'         x="{bx:g}" y="{by:g}" width="{bw:g}" height="{bh:g}"\n'
            f'         id="base_faction_{i}"\n'
            f'         style="opacity:0.5;fill:{fill};fill-opacity:1;stroke:none;display:inline">'
            f"<desc id=\"desc_base_{i}\">name=Base {i};\nfaction_index={i};\n</desc></rect>\n"
        )
        # 每个基地旁 4 个 spawnrect（小蓝方块，id 含 spawnrect）
        for j, (ox, oy) in enumerate(((-8, -8), (8, -8), (-8, 8), (8, 8))):
            sx = (wx + ox - spawn) * PIXELS_PER_METER
            sy = (wy + oy - spawn) * PIXELS_PER_METER
            ss = spawn * 2 * PIXELS_PER_METER
            spawns_xml.append(
                f'        <rect inkscape:label="#spawnrect" '
                f'x="{sx:g}" y="{sy:g}" width="{ss:g}" height="{ss:g}" '
                f'id="spawnrect_{i}_{j}" '
                f'style="fill:#0000ff;fill-opacity:1;display:inline" />\n'
            )

    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="no"?>\n'
        '<svg\n'
        '   xmlns:svg="http://www.w3.org/2000/svg"\n'
        '   xmlns="http://www.w3.org/2000/svg"\n'
        '   xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"\n'
        '   xmlns:sodipodi="http://sodipodi.sourceforge.net/DTD/sodipodi-0.0.dtd"\n'
        f'   width="{px:g}"\n'
        f'   height="{px:g}"\n'
        f'   id="svg_{spec.name}"\n'
        '   version="1.1">\n'
        # materials 层
        '  <g inkscape:groupmode="layer" inkscape:label="materials" id="layer_materials">\n'
        f"{materials}"
        '  </g>\n'
        # bases.default 层
        '  <g inkscape:groupmode="layer" inkscape:label="bases.default" id="layer_bases">\n'
        f"{''.join(bases_xml)}"
        '  </g>\n'
        # layer1.default 层 + spawnpoints 子层
        '  <g inkscape:groupmode="layer" inkscape:label="layer1.default" id="layer_objects">\n'
        '    <g inkscape:groupmode="layer" inkscape:label="spawnpoints" id="layer_spawnpoints">\n'
        f"{''.join(spawns_xml)}"
        '    </g>\n'
        '  </g>\n'
        '</svg>\n'
    )


#: 微起伏噪声标准差（灰阶）。sigma=3 时逐像素偏移典型 ±0.3m（MaxHeight=25），

_HEIGHTMAP_NOISE_SIGMA = 3.0


def _write_heightmap(path: Path, spec: NewMapSpec) -> None:
    """8bit 灰度方图，边长 = PageSize，**近平但带逐像素极微噪声**；Pillow 默认不写 gAMA。"""
    size = spec.page_size
    base = spec.flat_gray
    # effect_noise：均值≈128 的高斯噪声（C 实现，快）。平移到 base 上、夹到合法区间。
    noise = Image.effect_noise((size, size), _HEIGHTMAP_NOISE_SIGMA)
    img = noise.point(lambda v: max(1, min(255, base + v - 128)))
    img.save(path)


def _write_combined_alpha(path: Path, spec: NewMapSpec) -> None:
    """引擎读的打包 splat（terrain5_combined_alpha.png）。

    通道 R=grass / G=sand / B=asphalt / A=255−road（bake.py）。单基底贴图地图无任何
    overlay：RGB=0（各 overlay 覆盖为 0）、A=255（无 road）——基底 dirt 铺满全图。
    尺寸 = 世界米 × 2（与官方图一致：world 1024 → 2048×2048 RGBA）。
    """
    side = int(spec.world_size_m * PIXELS_PER_METER)
    Image.new("RGBA", (side, side), (0, 0, 0, 255)).save(path)


# 入口


def create_new_map(dest_dir: Path | str, spec: NewMapSpec | None = None) -> list[Path]:
    """在 ``dest_dir`` 下生成最小可加载地图，返回写出的文件路径列表。

    ``dest_dir`` 应是地图目录本身（如 ``…/vanilla/maps/my_map``）。不存在则创建；
    非空则拒绝（避免覆盖既有地图）。
    """
    spec = spec or NewMapSpec()
    dest = Path(dest_dir)
    if dest.exists() and any(dest.iterdir()):
        raise FileExistsError(f"目标目录非空，拒绝覆盖：{dest}")
    dest.mkdir(parents=True, exist_ok=True)

    written: list[Path] = []

    def write_text(name: str, text: str) -> None:
        p = dest / name
        p.write_text(text, encoding="utf-8")
        written.append(p)

    write_text("objects.svg", _objects_svg(spec))
    write_text("map_config.xml", _map_config(spec))
    write_text("init_match.xml", _init_match(spec))
    write_text("terrain.cfg", _terrain_cfg(spec))

    hm = dest / "terrain5_heightmap.png"
    _write_heightmap(hm, spec)
    written.append(hm)

    ca = dest / "terrain5_combined_alpha.png"
    _write_combined_alpha(ca, spec)
    written.append(ca)

    return written
