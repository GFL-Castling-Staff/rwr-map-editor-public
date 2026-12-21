"""3D 场景模型（无头，禁止 import Qt）。"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace

#: 烘焙专用图层的类别名（见 render_model）
BAKE_ONLY_CATEGORY = "bake_only"

from rwrmap.core.render_model import POINT, POLYGON, POLYLINE, SceneModel, Shape


DEFAULT_HEIGHTS: dict[str, float] = {
    "tree": 6.0,
    "vehicle": 2.5,
    "crate": 1.2,
    "stash": 1.2,
    "weapon_rack": 1.2,
    "prop": 1.5,
    "building": 4.0,
    "wall": 1.5,
    "deck": 1.0,
    # 电线杆兜底高度（米）。post1_4 能从 collision_model_size 拿到 10m；
    # post1_3 没写 collision，就用这个（电线杆量级）
    "powerline": 7.0,
    "other": 1.0,
}

#: 贴地不给体积的类别——基地/安全区是决策贴片，拉起来会挡视线
FLAT_CATEGORIES = frozenset({"base", "safezone", "danger"})

#: 体块的最小高度（米），免得 height=0 的墙退化成一张纸
MIN_SOLID_HEIGHT = 0.05

BOX, EXTRUSION, PLANE, WIRE = "box", "extrusion", "plane", "wire"


SUPPORT_CATEGORIES = frozenset({"building", "deck"})

#: 堆叠查询用的网格边长（米）。与 edit_controller 的拾取索引同一个数量级
STACK_CELL_M = 64.0


LADDER_CATEGORY = "ladder"

#: 梯子"够得着"的距离（米）：中心到建筑/平台轮廓边 ≤ 这个数就算靠着它
LADDER_REACH_M = 1.5


#: map1 高度图 1m/像素；2m 足够贴住起伏，盒子数约翻 2~3 倍（墙只占实例总数的一小部分）
WALL_PIECE_M = 2.0

#: 电线杆宽度（米，post1_4 的 collision x/z = 0.4）与导线粗细
POLE_WIDTH_M = 0.4
WIRE_THICKNESS_M = 0.12


@dataclass(frozen=True)
class Solid:
    """一个立体（或贴地）图元。坐标是世界米，z 向上。"""

    category: str
    kind: str
    #: 底面轮廓（世界米）。box 给 4 角，extrusion 给折线，plane 给多边形
    footprint: tuple[tuple[float, float], ...]
    #: 体块高度（米）
    height: float
    #: 底面海拔（米），取自地形采样
    base_z: float = 0.0
    heading: float = 0.0
    object_id: str | None = None
    title: str | None = None
    layer_path: tuple[str, ...] = ()
    #: 高度是怎么来的：``desc`` / ``template`` / ``collision`` / ``default``
    height_source: str = "default"
    #: 墙体厚度（米）。负值表示模板声明了"无厚度"（铁丝网那类片状围栏）
    depth: float | None = None
    #: 电线导线的 3D 折线（世界米，含逐顶点地形高度 + 杆顶挂点 + 下垂）。仅 kind=wire
    wire3d: tuple[tuple[float, float, float], ...] | None = None
    #: 墙的逐小段贴地数据 ``(ax, ay, bx, by, 底, 地面最高)``（世界米）。仅 kind=extrusion。
    #: 底 = 这一小段脚下最低的地面（或托住它的楼顶），盒子从底拉到"地面最高 + 墙高"，
    #: 上坡一侧埋进地里一点、下坡一侧不悬空。``None`` 时退回整面墙一个 ``base_z``
    pieces: tuple[tuple[float, float, float, float, float, float], ...] | None = None

    @property
    def top_z(self) -> float:
        return self.base_z + self.height


@dataclass
class Scene3D:
    """一张地图的 3D 场景。"""

    world_size: tuple[float, float]
    solids: list[Solid] = field(default_factory=list)
    #: 各类别的体块数，UI 建实例化缓冲时按这个分组
    def counts(self) -> dict[str, int]:
        result: dict[str, int] = {}
        for solid in self.solids:
            result[solid.category] = result.get(solid.category, 0) + 1
        return result

    def of_category(self, category: str) -> list[Solid]:
        return [s for s in self.solids if s.category == category]

    @property
    def max_top(self) -> float:
        return max((s.top_z for s in self.solids), default=0.0)


# 高度解析


def _first_float(text: str | None, index: int = 0) -> float | None:
    if not text:
        return None
    parts = text.split()
    if len(parts) <= index:
        return None
    try:
        return float(parts[index])
    except ValueError:
        return None


def resolve_height(
    shape: Shape,
    desc: dict[str, str] | None,
    templates: dict[str, dict[str, str]] | None,
    mesh_height=None,
) -> tuple[float, str]:
    """按回退链解析物件高度，返回 ``(米, 来源)``。"""
    desc = desc or {}
    templates = templates or {}

    direct = _first_float(desc.get("height"))
    if direct is not None:
        return max(direct, MIN_SOLID_HEIGHT), "desc"


    # post_template：电线杆路径（post1_4 的 collision_model_size = 0.4 10 0.4 → 高 10m）
    candidates = [
        desc.get(k) for k in ("template", "material", "wall_template", "post_template")
    ]
    candidates.append(shape.title)
    for name in candidates:
        definition = templates.get(name or "")
        if not definition:
            continue
        from_template = _first_float(definition.get("height"))
        if from_template is not None:
            return max(from_template, MIN_SOLID_HEIGHT), "template"
        # collision_model_size 是 "x y z"，y 才是高
        collision = _first_float(definition.get("collision_model_size"), 1)
        if collision is not None:
            return max(collision, MIN_SOLID_HEIGHT), "collision"


    if mesh_height is not None:
        for name in candidates:
            if not name:
                continue
            definition = templates.get(name)
            mesh_name = definition.get("mesh_name") if definition else name
            height = mesh_height(mesh_name)
            if height is not None:
                return max(height, MIN_SOLID_HEIGHT), "mesh"

    fallback = DEFAULT_HEIGHTS.get(shape.category, DEFAULT_HEIGHTS["other"])
    return fallback, "default"


def resolve_depth(
    shape: Shape,
    desc: dict[str, str] | None,
    templates: dict[str, dict[str, str]] | None,
) -> float | None:
    """取墙模板声明的 ``depth``。负值原样返回，交给上层判成"片状围栏"。"""
    desc = desc or {}
    templates = templates or {}
    for key in ("template", "wall_template", "material"):
        definition = templates.get(desc.get(key) or "")
        if definition:
            value = _first_float(definition.get("depth"))
            if value is not None:
                return value
    return None


# 构建


def build_scene3d(
    scene: SceneModel,
    *,
    descs: dict[str, dict[str, str]] | None = None,
    templates: dict[str, dict[str, str]] | None = None,
    sample_height=None,
    mode: str | None = None,
    mesh_height=None,
    categories: set[str] | None = None,
    stacking: bool = True,
) -> Scene3D:
    """把 2D 场景抬成 3D。"""
    descs = descs or {}
    result = Scene3D(world_size=scene.world_size)

    # 只建某几类时**楼板类照样要建**：上层物件的底面取决于脚下那栋楼，
    # 缺了楼板就会算回地形高度，增量重建一次物件就整层掉回地面
    wanted = categories
    building = None if wanted is None else set(wanted) | SUPPORT_CATEGORIES

    for shape in scene.filtered(mode=mode):
        if shape.category == BAKE_ONLY_CATEGORY:
            continue  # 烘焙专用图层引擎不加载，3D 里也不该有体块
        # 保留 2D 中的地图边界标记，3D 不在地形外生成没有模型的辅助柱。
        if shape.category == "other" and shape.kind == POINT and shape.points:
            x, y = shape.points[0]
            if not (0 <= x <= scene.world_size[0] and 0 <= y <= scene.world_size[1]):
                continue
        if building is not None and shape.category not in building:
            continue
        solid = _solid_for(
            shape, descs.get(shape.object_id or ""), templates, sample_height, mesh_height
        )
        if solid is not None:
            result.solids.append(solid)

    if stacking:
        result.solids[:] = apply_layer_stacking(result.solids)
        result.solids[:] = apply_ladder_heights(result.solids)
    if wanted is not None:
        result.solids[:] = [s for s in result.solids if s.category in wanted]
    return result


def layer_index(layer_path: tuple[str, ...]) -> int:
    """顶层图层名里的楼层序号：``layer1`` → 1、``layer2.tdm1`` → 2。"""
    if not layer_path:
        return 0
    name = layer_path[0].strip().lower()
    if not name.startswith("layer"):
        return 0
    digits = ""
    for char in name[len("layer"):]:
        if not char.isdigit():
            break
        digits += char
    return int(digits) if digits else 0


def _polygon_contains(polygon, x: float, y: float) -> bool:
    """射线法判点在多边形内（轮廓是旋转过的矩形，不能用包围盒代替）。"""
    inside = False
    count = len(polygon)
    for index in range(count):
        x0, y0 = polygon[index]
        x1, y1 = polygon[(index + 1) % count]
        if (y0 > y) != (y1 > y):
            span = y1 - y0
            if span and x < x0 + (y - y0) / span * (x1 - x0):
                inside = not inside
    return inside


def _boundary_distance(polygon, x: float, y: float) -> float:
    """点到多边形**边界**的最短距离（在里面也照样算到边的距离）。"""
    best = math.inf
    count = len(polygon)
    for index in range(count):
        ax, ay = polygon[index]
        bx, by = polygon[(index + 1) % count]
        dx, dy = bx - ax, by - ay
        length = dx * dx + dy * dy
        if length <= 1e-12:
            best = min(best, math.hypot(x - ax, y - ay))
            continue
        t = max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / length))
        best = min(best, math.hypot(x - (ax + t * dx), y - (ay + t * dy)))
    return best


class _SupportIndex:
    """按网格分块的「楼板」索引：给一个点，问它站在哪些楼顶上。"""

    def __init__(self) -> None:
        self._cells: dict[tuple[int, int], list[tuple[tuple, float]]] = {}

    def add(self, footprint, top_z: float) -> None:
        if len(footprint) < 3:
            return
        xs = [p[0] for p in footprint]
        ys = [p[1] for p in footprint]
        entry = (tuple(footprint), top_z)
        for cx in range(int(min(xs) // STACK_CELL_M), int(max(xs) // STACK_CELL_M) + 1):
            for cy in range(int(min(ys) // STACK_CELL_M), int(max(ys) // STACK_CELL_M) + 1):
                self._cells.setdefault((cx, cy), []).append(entry)

    def nearest_top(self, x: float, y: float, reach: float) -> float | None:
        """离 (x, y) 最近的那块楼板的顶面高度，要求点到轮廓边的距离 ≤ ``reach``。

        查 3×3 格：点可能贴着格子边，只看自己那一格会漏掉隔壁格里贴着的楼。
        """
        best: tuple[float, float] | None = None  # (距离, 顶面高度)
        cx, cy = int(x // STACK_CELL_M), int(y // STACK_CELL_M)
        seen: set[int] = set()
        for ox in (-1, 0, 1):
            for oy in (-1, 0, 1):
                for entry in self._cells.get((cx + ox, cy + oy), ()):
                    if id(entry) in seen:
                        continue
                    seen.add(id(entry))
                    footprint, top_z = entry
                    distance = _boundary_distance(footprint, x, y)
                    if distance <= reach and (best is None or distance < best[0]):
                        best = (distance, top_z)
        return None if best is None else best[1]

    def top_at(self, x: float, y: float) -> float | None:
        """点上方最高的那块楼板的顶面高度；不在任何楼板上返回 ``None``。"""
        cell = self._cells.get((int(x // STACK_CELL_M), int(y // STACK_CELL_M)))
        if not cell:
            return None
        best: float | None = None
        for footprint, top_z in cell:
            if (best is None or top_z > best) and _polygon_contains(footprint, x, y):
                best = top_z
        return best


def _anchor_of(solid: Solid) -> tuple[float, float]:
    """判"站在谁头上"用的代表点：轮廓的几何中心。"""
    points = solid.footprint
    return (
        sum(p[0] for p in points) / len(points),
        sum(p[1] for p in points) / len(points),
    )


def apply_layer_stacking(solids: list[Solid]) -> list[Solid]:
    """把上层物件抬到它脚下那块楼板的顶面（**只影响显示，不写数据**）。"""
    if not solids:
        return solids

    by_layer: dict[int, list[int]] = {}
    for index, solid in enumerate(solids):
        by_layer.setdefault(layer_index(solid.layer_path), []).append(index)

    result = list(solids)
    lower = _SupportIndex()  # 已处理完的低层楼板
    for level in sorted(by_layer):
        same_level = _SupportIndex()
        # 同层内先定结构（它们可能被更低层抬高），再让非结构物件去找楼板
        indices = sorted(
            by_layer[level],
            key=lambda i: solids[i].category not in SUPPORT_CATEGORIES,
        )
        for index in indices:
            solid = result[index]
            if solid.pieces is not None:
                # 墙不能拿几何中心判"站在谁头上"：围着楼的院墙、穿过楼群的长铁丝网，

                # 256m 抬高 4.2m）。逐小段按中点判，只有真搭在楼顶上的那几段上去
                result[index] = _stack_pieces(solid, lower, same_level)
                continue
            is_support = solid.category in SUPPORT_CATEGORIES
            x, y = _anchor_of(solid)
            top = lower.top_at(x, y)
            if not is_support:

                same = same_level.top_at(x, y)
                if same is not None and (top is None or same > top):
                    top = same
            if top is not None and top > solid.base_z:
                solid = replace(solid, base_z=top)
                result[index] = solid
            if is_support:
                same_level.add(solid.footprint, solid.top_z)
        for index in by_layer[level]:
            solid = result[index]
            if solid.category in SUPPORT_CATEGORIES:
                lower.add(solid.footprint, solid.top_z)
    return result


def _stack_pieces(solid: Solid, lower: _SupportIndex, same_level: _SupportIndex) -> Solid:

    pieces = []
    changed = False
    for ax, ay, bx, by, low, high in solid.pieces:
        mx, my = (ax + bx) / 2, (ay + by) / 2
        top = lower.top_at(mx, my)
        same = same_level.top_at(mx, my)
        if same is not None and (top is None or same > top):
            top = same
        if top is not None and top > low:
            # 楼顶是平的：底和"地面最高"都取板顶
            low = high = top
            changed = True
        pieces.append((ax, ay, bx, by, low, high))
    if not changed:
        return solid
    return replace(solid, pieces=tuple(pieces), base_z=min(p[4] for p in pieces))


def _wall_pieces(points, sample_height):
    """把墙折线按 :data:`WALL_PIECE_M` 细分，逐小段取地形的最低/最高（两端 + 中点）。"""
    sample = sample_height or (lambda _x, _y: 0.0)
    pieces = []
    for (ax, ay), (bx, by) in zip(points, points[1:]):
        length = math.hypot(bx - ax, by - ay)
        if length < 1e-6:
            continue
        steps = max(1, math.ceil(length / WALL_PIECE_M))
        for k in range(steps):
            t0, t1 = k / steps, (k + 1) / steps
            x0, y0 = ax + (bx - ax) * t0, ay + (by - ay) * t0
            x1, y1 = ax + (bx - ax) * t1, ay + (by - ay) * t1
            ground = [float(sample(x, y)) for x, y in
                      ((x0, y0), ((x0 + x1) / 2, (y0 + y1) / 2), (x1, y1))]
            pieces.append((x0, y0, x1, y1, min(ground), max(ground)))
    return tuple(pieces)


def apply_ladder_heights(solids: list[Solid]) -> list[Solid]:

    ladders = [index for index, solid in enumerate(solids) if solid.category == LADDER_CATEGORY]
    if not ladders:
        return solids
    index_of_supports = _SupportIndex()
    for solid in solids:
        if solid.category in SUPPORT_CATEGORIES:
            index_of_supports.add(solid.footprint, solid.top_z)

    result = list(solids)
    for index in ladders:
        ladder = result[index]
        x, y = _anchor_of(ladder)
        top = index_of_supports.nearest_top(x, y, LADDER_REACH_M)
        if top is None:
            continue
        height = top - ladder.base_z
        if height >= MIN_SOLID_HEIGHT and height > ladder.height:
            result[index] = replace(ladder, height=height, height_source="attached")
    return result


def _solid_for(shape: Shape, desc, templates, sample_height, mesh_height=None) -> Solid | None:
    if not shape.points:
        return None

    anchor = shape.points[0]
    base_z = float(sample_height(*anchor)) if sample_height else 0.0
    # 隐形墙的判定已经在 render_model.categorize 里做掉了，2D/3D 共用
    category = shape.category

    if category in FLAT_CATEGORIES:
        return Solid(
            category=category,
            kind=PLANE,
            footprint=shape.points,
            height=0.0,
            base_z=base_z,
            object_id=shape.object_id,
            title=shape.title,
            layer_path=shape.layer_path,
            height_source="flat",
        )

    height, source = resolve_height(shape, desc, templates, mesh_height)
    depth = resolve_depth(shape, desc, templates)

    if category == "powerline":
        return _powerline_solid(shape, height, source, base_z, sample_height)

    if shape.kind == POLYLINE:


        pieces = _wall_pieces(shape.points, sample_height)
        return Solid(
            category=category,
            kind=EXTRUSION,
            footprint=shape.points,
            height=height,
            base_z=min((p[4] for p in pieces), default=base_z),
            pieces=pieces,
            object_id=shape.object_id,
            title=shape.title,
            layer_path=shape.layer_path,
            height_source=source,
            depth=depth,
        )

    if shape.kind == POLYGON:
        return Solid(
            category=category,
            kind=BOX,
            footprint=shape.points,
            height=height,
            base_z=base_z,
            heading=shape.heading or 0.0,
            object_id=shape.object_id,
            title=shape.title,
            layer_path=shape.layer_path,
            height_source=source,
        )

    # 点状：给一个按高度等比的小方块，宽度取高度的一半，示意即可
    half = max(height * 0.25, 0.4)
    x, y = anchor
    footprint = (
        (x - half, y - half),
        (x + half, y - half),
        (x + half, y + half),
        (x - half, y + half),
    )
    return Solid(
        category=category,
        kind=BOX,
        footprint=footprint,
        height=height,
        base_z=base_z,
        heading=shape.heading or 0.0,
        object_id=shape.object_id,
        title=shape.title,
        layer_path=shape.layer_path,
        height_source=source,
    )


def _powerline_solid(shape, pole_height, source, base_z, sample_height) -> Solid | None:
    """电线：杆(POINT)做细高盒子立在地形上；导线(POLYLINE)做杆顶挂点 + 下垂的 3D 折线。"""
    common = dict(
        category=shape.category,
        object_id=shape.object_id,
        title=shape.title,
        layer_path=shape.layer_path,
        height_source=source,
    )
    if shape.kind == POINT:
        # 电线杆：细（~0.4m 见方）而高（10m），底面贴在各自脚下的地形上
        x, y = shape.points[0]
        half = POLE_WIDTH_M / 2
        return Solid(
            kind=BOX,
            footprint=(
                (x - half, y - half), (x + half, y - half),
                (x + half, y + half), (x - half, y + half),
            ),
            height=pole_height,
            base_z=base_z,
            **common,
        )
    if shape.kind == POLYLINE:
        # 导线挂在杆顶（略低一点，示意挂线），逐顶点采地形高度，杆间抛物线下垂
        attach = pole_height * 0.92
        wire3d = _wire_polyline(shape.points, sample_height, attach)
        if len(wire3d) < 2:
            return None
        return Solid(kind=WIRE, footprint=shape.points, height=0.0,
                     base_z=base_z, wire3d=wire3d, **common)
    return None


def _wire_polyline(points, sample_height, attach_z):
    """把电线杆顶点串成带下垂的 3D 折线：逐顶点取地形高度 + 挂点，杆间抛物线微垂。"""
    sample = sample_height or (lambda _x, _y: 0.0)
    out: list[tuple[float, float, float]] = []
    for (ax, ay), (bx, by) in zip(points, points[1:]):
        za = float(sample(ax, ay)) + attach_z
        zb = float(sample(bx, by)) + attach_z
        span = math.hypot(bx - ax, by - ay)
        sag = min(span * 0.045, 1.2)  # 有一点下垂就行
        steps = max(2, int(span // 8))
        for k in range(steps):  # 含起点、不含终点（终点是下一段起点/最后补）
            t = k / steps
            out.append((
                ax + (bx - ax) * t,
                ay + (by - ay) * t,
                za + (zb - za) * t - sag * 4 * t * (1 - t),  # 中点最垂
            ))
    lx, ly = points[-1]
    out.append((lx, ly, float(sample(lx, ly)) + attach_z))
    return tuple(out)


def height_stats(scene: Scene3D) -> dict[str, int]:
    """各高度来源的体块数，用来检查"有多少是猜的"。"""
    result: dict[str, int] = {}
    for solid in scene.solids:
        result[solid.height_source] = result.get(solid.height_source, 0) + 1
    return result


# 体块 → 盒子实例


@dataclass(frozen=True)
class BoxInstance:
    """一个待实例化的盒子（场景坐标，Y 向上，米）。

    QtQuick3D 的内置 ``#Cube`` 边长 100 单位，所以 UI 那边缩放要除以 100。
    墙不做挤出几何——**按折线逐段放一个细长盒子**，和建筑/道具共用同一套实例化，
    省掉自定义几何。
    """

    category: str
    #: 盒子中心（场景坐标 x, y=高度, z）
    center: tuple[float, float, float]
    #: 盒子尺寸（宽, 高, 深），米
    size: tuple[float, float, float]
    #: 绕 Y 轴的偏航角（度）
    yaw: float = 0.0
    #: 俯仰角（度，绕盒子的水平横轴）。默认 0=水平；导线用它做倾斜/下垂
    pitch: float = 0.0
    object_id: str | None = None
    tint: tuple[int, int, int] | None = None


DEFAULT_WALL_DEPTH_M = 0.6

#: ``depth`` 为负（FarmFence1 / SecurityFence1 都是 -1.0）表示"没有厚度"——
#: 铁丝网、铁栅栏是一张片，不是墙。给个极薄值示意。
THIN_FENCE_DEPTH_M = 0.12


def scene_yaw_for_direction(dx: float, dy: float) -> float:
    """世界方向 (dx, dy) → 绕场景 Y 轴的偏航角（度）。"""
    return math.degrees(math.atan2(-dy, dx))


def scene_yaw_for_heading(heading_deg: float) -> float:

    radians = math.radians(heading_deg)
    # 朝向 0° 指向 +y(南)，90° 指向 -x(西)
    return scene_yaw_for_direction(-math.sin(radians), math.cos(radians))

#: 贴地类别的示意厚度（米），给一层薄片而不是完全没有
FLAT_SLAB_M = 0.15


def iter_boxes(
    scene: Scene3D, *, wall_depth_m: float = DEFAULT_WALL_DEPTH_M
) -> list[BoxInstance]:
    """把体块拆成盒子实例，供 UI 一次性灌进实例化缓冲。"""
    from rwrmap.core.terrain_mesh import to_scene

    boxes: list[BoxInstance] = []
    for solid in scene.solids:
        if solid.kind == WIRE:
            boxes.extend(_wire_boxes(solid, to_scene))
        elif solid.kind == EXTRUSION:
            boxes.extend(_wall_boxes(solid, wall_depth_m, to_scene))
        elif solid.kind == PLANE:
            box = _polygon_box(solid, FLAT_SLAB_M, to_scene)
            if box is not None:
                boxes.append(box)
        else:
            box = _polygon_box(solid, solid.height, to_scene)
            if box is not None:
                boxes.append(box)
    return boxes


def _polygon_box(solid: Solid, height: float, to_scene) -> BoxInstance | None:
    """把（可能带旋转的）四角轮廓变成一个盒子。"""
    points = solid.footprint
    if len(points) < 3:
        return None

    cx = sum(p[0] for p in points) / len(points)
    cy = sum(p[1] for p in points) / len(points)

    if len(points) == 4:
        # 相邻两边的长度就是宽和深，方向给偏航角
        edge_a = (points[1][0] - points[0][0], points[1][1] - points[0][1])
        edge_b = (points[2][0] - points[1][0], points[2][1] - points[1][1])
        width = math.hypot(*edge_a) or 0.5
        depth = math.hypot(*edge_b) or 0.5
        yaw = scene_yaw_for_direction(*edge_a)
    else:
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        width = max(max(xs) - min(xs), 0.5)
        depth = max(max(ys) - min(ys), 0.5)
        yaw = 0.0

    if len(points) != 4 and solid.heading:
        yaw = scene_yaw_for_heading(solid.heading)
    center = to_scene(cx, cy, solid.base_z + height / 2)
    return BoxInstance(
        category=solid.category,
        center=center,
        size=(width, max(height, MIN_SOLID_HEIGHT), depth),
        yaw=yaw,
        object_id=solid.object_id,
    )


def _wire_boxes(solid: Solid, to_scene) -> list[BoxInstance]:
    """把下垂的 3D 导线折线拆成一段段带俯仰角的细盒子。"""
    boxes: list[BoxInstance] = []
    pts = solid.wire3d or ()
    for (ax, ay, az), (bx, by, bz) in zip(pts, pts[1:]):
        dx, dy, dz = bx - ax, by - ay, bz - az
        horiz = math.hypot(dx, dy)
        length = math.hypot(horiz, dz)
        if length < 1e-6:
            continue
        boxes.append(
            BoxInstance(
                category=solid.category,
                center=to_scene((ax + bx) / 2, (ay + by) / 2, (az + bz) / 2),
                size=(length * 1.02, WIRE_THICKNESS_M, WIRE_THICKNESS_M),
                yaw=scene_yaw_for_direction(dx, dy),
                pitch=math.degrees(math.atan2(dz, horiz)),
                object_id=solid.object_id,
            )
        )
    return boxes


def _wall_boxes(solid: Solid, depth: float, to_scene) -> list[BoxInstance]:

    boxes: list[BoxInstance] = []
    if solid.depth is not None:
        # 模板声明了厚度就用它；负值（FarmFence1/SecurityFence1 = -1.0）
        # 表示片状围栏，给个极薄值
        depth = THIN_FENCE_DEPTH_M if solid.depth < 0 else solid.depth
    if solid.pieces is not None:
        for ax, ay, bx, by, low, high in solid.pieces:
            dx, dy = bx - ax, by - ay
            length = math.hypot(dx, dy)
            # 从脚下最低的地面拉到"最高的地面 + 墙高"：顶边贴着墙高走，底边不悬空
            total = (high - low) + solid.height
            boxes.append(
                BoxInstance(
                    category=solid.category,
                    center=to_scene((ax + bx) / 2, (ay + by) / 2, low + total / 2),
                    size=(length * 1.05, total, depth),
                    yaw=scene_yaw_for_direction(dx, dy),
                    object_id=solid.object_id,
                )
            )
        return boxes
    points = solid.footprint
    for start, end in zip(points, points[1:]):
        dx = end[0] - start[0]
        dy = end[1] - start[1]
        length = math.hypot(dx, dy)
        if length < 1e-6:
            continue
        center = to_scene(
            (start[0] + end[0]) / 2,
            (start[1] + end[1]) / 2,
            solid.base_z + solid.height / 2,
        )
        boxes.append(
            BoxInstance(
                category=solid.category,
                center=center,
                # 段之间留一点重叠，免得转角处出现缝
                size=(length * 1.05, solid.height, depth),
                yaw=scene_yaw_for_direction(dx, dy),
                object_id=solid.object_id,
            )
        )
    return boxes
