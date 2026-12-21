"""预览用的无头场景模型（禁止 import Qt）。"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Iterable, Sequence

from rwrmap.core.geometry import ENGINE_SEGMENT_LENGTH_PX
from rwrmap.core.bake import is_bake_only_layer
from rwrmap.core.objects_svg import MapObject, ObjectsSvg
from rwrmap.core.transform import PIXELS_TO_METERS

RGBA = tuple[int, int, int, int]

POINT, POLYLINE, POLYGON = "point", "polyline", "polygon"


@dataclass(frozen=True)
class ShapeStyle:
    """一个类别的画法。z 越大越靠上。"""

    label: str
    fill: RGBA | None = None
    outline: RGBA | None = None
    width: float = 1.0
    #: 点状物件的半径（米）
    radius: float = 1.5
    z: int = 0


#: 样式表即数据，UI 可以整表替换做主题
STYLES: dict[str, ShapeStyle] = {
    "base": ShapeStyle("基地", fill=(255, 214, 102, 40), outline=(255, 196, 61, 200), width=2.0, z=10),
    "safezone": ShapeStyle("安全区", fill=(80, 220, 120, 45), outline=(60, 200, 100, 220), width=2.0, z=20),
    "danger": ShapeStyle("危险区", fill=(230, 80, 80, 45), outline=(220, 60, 60, 220), width=2.0, z=20),
    "building": ShapeStyle("建筑", fill=(210, 205, 195, 235), outline=(90, 85, 78, 255), width=1.0, z=40),

    "wall": ShapeStyle("墙/围栏", outline=(30, 26, 22, 255), width=2.8, z=50),

    # 编辑器要画出来（不然作图时不知道此处有墙），但必须半透明以示区分。
    "wall_invisible": ShapeStyle(
        "隐形墙（游戏内不可见）", fill=(120, 200, 230, 70),
        outline=(90, 170, 210, 200), width=1.4, z=49
    ),
    "deck": ShapeStyle("平台/桥", outline=(70, 95, 150, 255), width=3.0, z=45),

    "ladder": ShapeStyle(
        "梯子", fill=(44, 255, 231, 210), outline=(0, 150, 135, 255), width=2.0,
        radius=1.8, z=53,
    ),
    # 隐形阻挡体（②，furrow_height 类）：游戏里看不见，编辑器用橙红半透明标出碰撞占地
    "invisible_barrier": ShapeStyle(
        "隐形阻挡体（游戏内不可见）", fill=(230, 90, 40, 80),
        outline=(220, 80, 30, 220), width=1.6, z=48,
    ),
    # post_template（无 template）：电线杆 + 导线。游戏里是一排立柱拉着细线，不是实墙。
    # 折线画细导线（outline+width），顶点画电线杆（fill+radius）。
    "powerline": ShapeStyle(
        "电线（杆+导线）", fill=(60, 45, 32, 255),
        outline=(110, 105, 100, 200), width=1.0, radius=1.5, z=47
    ),
    "vehicle": ShapeStyle("载具刷新点", fill=(215, 70, 60, 255), outline=(255, 255, 255, 220), radius=3.0, z=70),
    "spawnpoint": ShapeStyle("出生点", fill=(90, 150, 235, 255), outline=(255, 255, 255, 200), radius=2.5, z=68),
    "stash": ShapeStyle("补给箱", fill=(235, 175, 60, 255), radius=2.0, z=66),
    "weapon_rack": ShapeStyle("武器架", fill=(190, 120, 220, 255), radius=2.0, z=66),
    "prop": ShapeStyle("道具/岩石", fill=(140, 132, 120, 200), radius=1.2, z=30),
    "tree": ShapeStyle("树木", fill=(74, 104, 66, 205), radius=2.2, z=32),
    "crate": ShapeStyle("补给箱", fill=(200, 160, 90, 230), radius=1.6, z=64),
    "bake_only": ShapeStyle(
        "烘焙专用图层（引擎不加载）",
        outline=(150, 120, 200, 160),
        width=1.0,
        z=5,
    ),
    "other": ShapeStyle("其它", fill=(150, 150, 150, 140), radius=1.0, z=25),
}

#: 不进场景的类别（模板定义只是数据，不是地图上的东西）
HIDDEN_CATEGORIES = frozenset({"template_def"})


@dataclass(frozen=True)
class Shape:
    """一个可绘制的图元，坐标一律是**世界米**（+x 东，+y 南）。"""

    category: str
    kind: str
    points: tuple[tuple[float, float], ...]
    object_id: str | None = None
    title: str | None = None
    #: 朝向（度，0=南，顺时针），仅点状物件有意义
    heading: float | None = None
    layer_path: tuple[str, ...] = ()

    @property
    def mode(self) -> str | None:
        """所属游戏模式（来自根图层名的 ``.后缀``），无后缀表示所有模式通用。"""
        return split_mode(self.layer_path[0])[1] if self.layer_path else None

    @property
    def style(self) -> ShapeStyle:
        return STYLES.get(self.category, STYLES["other"])

    def bounds(self) -> tuple[float, float, float, float]:
        xs = [p[0] for p in self.points]
        ys = [p[1] for p in self.points]
        return (min(xs), min(ys), max(xs), max(ys))


@dataclass
class SceneModel:
    """一张地图的可绘制内容。"""

    world_size: tuple[float, float]
    shapes: list[Shape] = field(default_factory=list)

    def category_counts(self) -> Counter:
        return Counter(s.category for s in self.shapes)

    def layer_counts(self) -> Counter:
        return Counter("/".join(s.layer_path) for s in self.shapes)

    @property
    def layers(self) -> list[tuple[str, ...]]:
        seen: list[tuple[str, ...]] = []
        for shape in self.shapes:
            if shape.layer_path not in seen:
                seen.append(shape.layer_path)
        return seen

    @property
    def modes(self) -> list[str]:
        """本图出现过的模式后缀（default / invasion / tdm1 …），按名字排序。"""
        found = set()
        for shape in self.shapes:
            if shape.mode:
                found.add(shape.mode)
        return sorted(found)

    def filtered(
        self,
        *,
        categories: Iterable[str] | None = None,
        layer_prefix: Sequence[str] | None = None,
        mode: str | None = None,
    ) -> list[Shape]:

        wanted = set(categories) if categories is not None else None
        prefix = tuple(layer_prefix) if layer_prefix else None
        result = []
        for shape in self.shapes:
            if wanted is not None and shape.category not in wanted:
                continue
            if prefix is not None and shape.layer_path[: len(prefix)] != prefix:
                continue
            if mode is not None and shape.mode is not None and shape.mode != mode:
                continue
            result.append(shape)
        return result

    def draw_order(self, shapes: Iterable[Shape] | None = None) -> list[Shape]:
        """按样式 z 排序，保证墙压在植被上、载具压在最上。"""
        return sorted(shapes if shapes is not None else self.shapes, key=lambda s: s.style.z)


# 类别判定


#: 建筑模板定义的特征键（程序化建筑用逐层立面描述）
BUILDING_KEYS = ("1st_floor_", "other_floor_", "roof_")


def is_invisible_wall(
    desc, templates: dict[str, dict[str, str]] | None
) -> bool:

    for key in ("template", "wall_template"):
        definition = (templates or {}).get(desc.get(key) or "")
        if definition and definition.get("side_texture") == "none":
            return True
    return False


def is_invisible_barrier(
    desc, templates: dict[str, dict[str, str]] | None
) -> bool:

    for key in ("template", "material", "wall_template"):
        definition = (templates or {}).get(desc.get(key) or "")
        if not definition:
            continue
        if str(definition.get("walkable", "")).strip() not in ("0", "0.0"):
            continue
        texture = (definition.get("texture0") or "").strip().lower()
        if texture in ("", "none", "alpha.png") or "alpha" in texture:
            return True
    return False


#: name / faction_index / capturable / key / simulation_defense_modifier。
#: 模板定义永远带别的键（mesh_name、side_texture、1st_floor_* 之类）。
BASE_KEYS = frozenset(
    {"name", "faction_index", "capturable", "key", "simulation_defense_modifier"}
)


def categorize(obj: MapObject, templates: dict[str, dict[str, str]] | None = None) -> str:
    """判定物件类别。只看 desc / title / 形状，**不看图层名**。

    ``templates`` 是本图的模板定义表（``name`` → desc）。给了它才能区分
    ``material = TreeBirch``（树）和 ``material = BuildingDefault``（建筑）——
    前者的定义里写着 ``type = tree``，后者带 ``1st_floor_*`` / ``roof_*``。
    """

    # 外观/碰撞/攀爬全由引擎程序化生成。判据放最前，纯标记触发
    if obj.label == "#ladder":
        return "ladder"

    desc = obj.desc
    kind = desc.get("type")

    if kind == "vehicle":
        return "vehicle"
    if kind in ("deck_start", "deck_end"):
        return "deck"
    if kind in ("stash", "weapon_rack"):
        return kind
    if kind == "tree":
        return "tree"

    tag = desc.get("tag")
    if tag == "safezone":
        return "safezone"
    if tag == "danger":
        return "danger"
    if tag and "crate" in tag:
        return "crate"

    if "mesh_name" in desc:
        return "template_def"

    material = desc.get("material")
    if material is not None:
        resolved = _material_category(material, templates)
        if resolved is not None:
            return resolved

    if "height" in desc and material is not None:
        return "building"
    if "mode" in desc and len(desc) == 1:
        # layer1/fallen 里的 `mode = fallen;`——倒木
        return "tree"

    if "template" in desc or "material" in desc:

        # 看不见但挡路，编辑器必须显式画出来——"这里有一道看不见的坎"正是作图要知道的
        if is_invisible_barrier(desc, templates):
            return "invisible_barrier"
    if "template" in desc:
        if obj.tag != "path":
            return "prop"
        return "wall_invisible" if is_invisible_wall(desc, templates) else "wall"

    if "post_template" in desc:
        # 只有 post_template、没有 template：电线杆 + 导线（顶点摆杆、杆间拉线），

        return "powerline"

    if "name" in desc:
        # 模板定义都带 mesh_name / 结构字段（前面已拦掉一部分）；基地矩形的键
        # 只会落在 BASE_KEYS 这个小集合里。
        #
        # **只按 len(desc) > 1 判会错**：带阵营的基地（`name` + `faction_index`）


        if all(key in BASE_KEYS for key in desc.keys()):
            return "base"
        return "template_def"

    if obj.title:

        # map1 的 706 块石头就是这样（空 desc + <title>rock</title>）。
        return "prop"

    return "other"


def _material_category(
    material: str, templates: dict[str, dict[str, str]] | None
) -> str | None:
    definition = (templates or {}).get(material)
    if definition is None:
        return None
    if definition.get("type") == "tree":
        return "tree"
    if any(key.startswith(BUILDING_KEYS) for key in definition):
        return "building"
    return None


def template_index(objects: ObjectsSvg) -> dict[str, dict[str, str]]:
    """本图定义的模板表：``name`` → desc 字典。"""
    return {o.name: o.desc.to_dict() for o in objects.template_definitions if o.name}


# 图层与模式


def split_mode(root_label: str) -> tuple[str, str | None]:
    """把根图层名拆成 (基名, 模式)。``layer1.default`` → ``("layer1", "default")``。

    map1 有 29 个带模式后缀的根图层（default / invasion / dominance / manvsworld /
    tdm1–7 / koth1–4 / th1–6 / playlist1–3）。不带后缀的图层属于所有模式。
    """
    base, dot, mode = root_label.partition(".")
    return (base, mode) if dot else (root_label, None)


# 构建


def build_scene(
    objects: ObjectsSvg,
    *,
    world_size: tuple[float, float] = (1024.0, 1024.0),
    flatten_curves: bool = True,
) -> SceneModel:
    """把解析结果翻译成场景模型。"""
    templates = template_index(objects)
    scene = SceneModel(world_size=world_size)
    for obj in objects.objects:
        # materials 的样品仍由物件库读取，不参与场景、拾取或堆叠。
        if obj.layer and obj.layer.path and obj.layer.path[0].strip().casefold() == "materials":
            continue
        if obj.layer is not None and is_bake_only_layer(obj.layer.path[0]):
            # 烘焙专用图层：引擎不加载，只是用来栅格化。单独归一类、默认不显示，
            # 想看的时候还能在侧栏勾出来（比直接丢掉诚实）
            category = "bake_only"
        else:
            category = categorize(obj, templates)
        if category in HIDDEN_CATEGORIES:
            continue
        scene.shapes.extend(_shape_for(obj, category, flatten_curves))
    return scene


def rebuild_shapes(
    scene: SceneModel,
    objects: ObjectsSvg,
    object_ids: Iterable[str],
    *,
    flatten_curves: bool = True,
) -> set[str]:
    """就地更新若干物件的 Shape，返回受影响的类别名。"""
    templates = template_index(objects)
    wanted = set(object_ids)

    touched: set[str] = set()

    remaining: list[Shape] = []
    for shape in scene.shapes:
        if shape.object_id in wanted:
            touched.add(shape.category)
            continue
        remaining.append(shape)

    for object_id in wanted:
        obj = objects.object_by_id(object_id)
        if obj is None:
            continue
        # materials 的样品仍由物件库读取，不参与场景、拾取或堆叠。
        if obj.layer and obj.layer.path and obj.layer.path[0].strip().casefold() == "materials":
            continue
        if obj.layer is not None and is_bake_only_layer(obj.layer.path[0]):
            category = "bake_only"
        else:
            category = categorize(obj, templates)
        if category in HIDDEN_CATEGORIES:
            continue
        shapes = _shape_for(obj, category, flatten_curves)
        if shapes:
            remaining.extend(shapes)
            touched.add(category)

    scene.shapes[:] = remaining
    return touched


def default_mode(include_layers: Iterable[str], scene: SceneModel | None = None) -> str | None:
    """从 map_config 的 ``include_layer`` 推断默认显示哪个模式。

    map1 的 ``layer1.default`` / ``bases.default`` ⇒ ``"default"``。
    map7 没有任何 include_layer，就退回场景里出现的第一个模式。
    """
    for label in include_layers:
        _, mode = split_mode(label)
        if mode:
            return mode
    modes = scene.modes if scene is not None else []
    return modes[0] if modes else None


def _shape_for(obj: MapObject, category: str, flatten_curves: bool) -> list[Shape]:
    geometry = obj.geometry
    common = dict(
        category=category,
        object_id=obj.id,
        title=obj.title or obj.template or obj.name,
        layer_path=obj.layer.path if obj.layer else (),
    )

    if geometry.kind == "path":

        from rwrmap.core.geometry import flatten_subpaths

        shapes: list[Shape] = []
        for local, closed in flatten_subpaths(
            geometry.segments, sample_curves=flatten_curves
        ):
            if len(local) < 2:
                continue
            points = tuple(_to_world(obj, p) for p in local)
            kind = (
                POLYGON if (closed and category in ("safezone", "danger")) else POLYLINE
            )
            shapes.append(Shape(kind=kind, points=points, **common))
        if category == "powerline":
            # 折线是导线；每个顶点再摆一根电线杆（点）
            for seg in geometry.segments:
                if seg.command.upper() in ("M", "L", "H", "V"):
                    shapes.append(
                        Shape(kind=POINT, points=(_to_world(obj, seg.end),), **common)
                    )
        return shapes

    if geometry.kind in ("rect", "circle", "ellipse"):
        style = STYLES.get(category, STYLES["other"])
        # 大件按真实轮廓画（能看出旋转），小件退化成点，省掉几万个多边形。
        # 梯子/隐形阻挡体虽小，但**朝向和占地就是它的意义**，必须画成有向矩形
        big = category in (
            "base", "building", "safezone", "danger", "ladder", "invisible_barrier"
        )
        if big and geometry.width and geometry.height:
            x, y = geometry.anchor
            corners = (
                (x, y),
                (x + geometry.width, y),
                (x + geometry.width, y + geometry.height),
                (x, y + geometry.height),
            )
            return [
                Shape(
                    kind=POLYGON,
                    points=tuple(_to_world(obj, p) for p in corners),
                    heading=obj.heading,
                    **common,
                )
            ]
        return [
            Shape(
                kind=POINT,
                points=(obj.world_anchor,),
                heading=obj.heading,
                **common,
            )
        ]

    return [Shape(kind=POINT, points=(obj.world_anchor,), heading=obj.heading, **common)]


def _to_world(obj: MapObject, local: tuple[float, float]) -> tuple[float, float]:
    x, y = obj.ctm.apply(*local)
    return (x * PIXELS_TO_METERS, y * PIXELS_TO_METERS)


#: 引擎折线段长换算成米，供 UI 显示
ENGINE_SEGMENT_LENGTH_M = ENGINE_SEGMENT_LENGTH_PX * PIXELS_TO_METERS
