"""校验规则引擎。"""

from __future__ import annotations

import math
import os

import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Iterable, Iterator

from rwrmap.core.asset_index import AssetIndex
from rwrmap.core.map_dir import MapDirectory, MapIssue
from rwrmap.core.objects_svg import MapObject, ObjectsSvg
from rwrmap.core.terrain_materials import (
    COMBINED_ALPHA_CHANNELS,
    alpha_layers,
    terrain_layers,
    unused_alpha_files,
)
from rwrmap.core.resources import ResourceIndex

ERROR, WARNING, INFO = "error", "warning", "info"
SEVERITY_ORDER = {ERROR: 0, WARNING: 1, INFO: 2}

#: 世界边界外的容差（米）。地图边缘的护栏物件本来就会略微出界。
WORLD_MARGIN = 5.0

#: 看起来像"无值标志"的条目，如 ``no_collision_side1;``——官方 platform 定义常用，

FLAG_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass(frozen=True)
class Finding:
    """一条校验结果。"""

    rule_id: str
    severity: str
    message: str
    fix: str = ""
    file: Path | None = None
    line: int | None = None
    element_id: str | None = None
    layer_path: tuple[str, ...] = ()

    def location(self) -> str:
        if self.file is None:
            return ""
        return f"{self.file.name}:{self.line}" if self.line else self.file.name

    def __str__(self) -> str:
        head = f"{self.severity.upper():7s} {self.rule_id}"
        where = self.location()
        if where:
            head += f"  {where}"
        if self.element_id:
            head += f"  <{self.element_id}>"
        text = f"{head}\n    {self.message}"
        if self.fix:
            text += f"\n    修复：{self.fix}"
        return text


@dataclass
class CheckContext:
    """一次校验的上下文。objects.svg 惰性加载（最大 23MB）。"""

    map_dir: MapDirectory
    resources: ResourceIndex | None = None
    #: 额外的 ``media/packages/`` 根目录（CLI ``--packages``）
    extra_package_roots: tuple[Path, ...] = ()

    #:

    #: 约 2 秒，而编辑要的是"改完立刻看到"。
    scope_ids: frozenset[str] | None = None
    _objects: ObjectsSvg | None = field(default=None, repr=False)
    _assets: AssetIndex | None = field(default=None, repr=False)
    #: scoped_objects / scoped_vehicles 的缓存。增量模式下每条规则都要按 id 把全图过一遍

    #: 上下文一次校验一建、规则不改物件，所以缓存不会过期。
    _scoped_cache: dict[str, list[MapObject]] = field(default_factory=dict, repr=False, init=False)
    #: 一次校验内可复用的中间结果（如 materials 定义表）。同样一次校验一建、不会过期
    _memo: dict[str, object] = field(default_factory=dict, repr=False, init=False)

    @property
    def assets(self) -> AssetIndex:
        """跨包资产索引，按需构建（扫目录，约几十毫秒）。"""
        if self._assets is None:
            self._assets = AssetIndex.for_map(
                self.map_dir.package_dir, self.extra_package_roots
            )
        return self._assets

    @property
    def objects(self) -> ObjectsSvg | None:
        if self._objects is None and self.map_dir.objects_svg_path.is_file():
            self._objects = self.map_dir.load_objects()
        return self._objects

    @property
    def svg_path(self) -> Path:
        return self.map_dir.objects_svg_path

    @property
    def world_size(self) -> tuple[float, float]:
        return self.map_dir.world_size or (1024.0, 1024.0)

    def in_world(self, x: float, y: float) -> bool:
        w, h = self.world_size
        return -WORLD_MARGIN <= x <= w + WORLD_MARGIN and -WORLD_MARGIN <= y <= h + WORLD_MARGIN

    @property
    def scoped(self) -> bool:
        """是不是增量模式。文件级规则在增量模式下直接跳过。"""
        return self.scope_ids is not None

    def scoped_objects(self) -> list[MapObject]:
        """按 :attr:`scope_ids` 收窄后的物件表。"""
        objects = self.objects
        if objects is None:
            return []
        if self.scope_ids is None:
            return objects.objects
        if "objects" not in self._scoped_cache:
            self._scoped_cache["objects"] = [o for o in objects.objects if o.id in self.scope_ids]
        return self._scoped_cache["objects"]

    def scoped_vehicles(self) -> list[MapObject]:
        objects = self.objects
        if objects is None:
            return []
        if self.scope_ids is None:
            return objects.vehicles
        if "vehicles" not in self._scoped_cache:
            self._scoped_cache["vehicles"] = [o for o in objects.vehicles if o.id in self.scope_ids]
        return self._scoped_cache["vehicles"]

    def finding(self, rule: Rule, message: str, obj: MapObject | None = None, **kw) -> Finding:
        """按规则元数据造一条 Finding，自动补上文件与行号。"""
        line = None
        if obj is not None and self.objects is not None:
            line = self.objects.document.line_of(obj.element)
        return Finding(
            rule_id=rule.id,
            severity=rule.severity,
            message=message,
            fix=kw.pop("fix", rule.fix),
            file=kw.pop("file", self.svg_path if obj is not None else None),
            line=line,
            element_id=obj.id if obj is not None else kw.pop("element_id", None),
            layer_path=obj.layer.path if obj is not None and obj.layer else (),
        )


CheckFn = Callable[["Rule", CheckContext], Iterator[Finding]]


@dataclass(frozen=True)
class Rule:
    """一条规则的全部元数据 + 判定函数。"""

    id: str
    title: str
    severity: str

    evidence: str
    #: 修复建议
    fix: str
    check: CheckFn | None = None

    status: str = "active"

    calibration: str = ""


    #: "静态不可见"误判就是漏扫烘焙层导致的）。每条有 check 的规则都必须显式声明。
    filters: str = ""
    note: str = ""

    @property
    def enabled(self) -> bool:
        return self.status == "active" and self.check is not None

    def run(self, ctx: CheckContext) -> Iterator[Finding]:
        if not self.enabled:
            return iter(())
        assert self.check is not None
        return self.check(self, ctx)


# 判定函数


def _vehicles(ctx: CheckContext) -> Iterable[MapObject]:
    return ctx.scoped_vehicles()


def check_vehicle_spawn_marker(rule: Rule, ctx: CheckContext) -> Iterator[Finding]:
    for v in _vehicles(ctx):
        if "spawn" in (v.id or "").lower() or v.element.get("transform") is not None:
            continue
        yield ctx.finding(
            rule,
            f"载具刷新点 {v.id} 的 id 不含 spawn、也没有 transform 属性，"
            "这种写法可能导致载具未生成",
            v,
        )


def check_vehicle_spawn_scaled(rule: Rule, ctx: CheckContext) -> Iterator[Finding]:
    for v in _vehicles(ctx):
        if not v.local_transform.has_scaling(0.02):
            continue
        sx, sy = v.local_transform.scale_factors()
        yield ctx.finding(
            rule,
            f"载具刷新点 {v.id} 的 transform 带缩放（{sx:.3f}×{sy:.3f}）。"
            "载具朝向由旋转矩阵决定、落点是矩形中心，缩放会同时改掉这两者",
            v,
        )


GOLDEN_LADDER_W, GOLDEN_LADDER_H = 6.0, 2.25


def _ladders(ctx: CheckContext) -> Iterator[MapObject]:
    for obj in ctx.scoped_objects():
        if obj.label == "#ladder":
            yield obj


#: 尺寸容差（±10%）
LADDER_SIZE_TOL = 0.10


#: 出现 ≥3 次的。在册尺寸一律豁免，**官方零误报由构造保证**。含 4.06×1.22（0.68×，130 个）
LADDER_REGISTERED_SIZES = (
    (6.00, 2.25), (4.06, 1.22), (2.28, 0.86), (2.72, 1.02), (3.08, 1.15),
    (4.19, 1.57), (1.65, 0.48), (3.39, 1.27), (7.20, 2.70),
)
#: 最小在册面积——小于它且不在册才报
LADDER_MIN_REGISTERED_AREA = min(w * h for w, h in LADDER_REGISTERED_SIZES)


def _is_registered_ladder_size(w: float, h: float) -> bool:
    return any(
        abs(w - cw) <= cw * LADDER_SIZE_TOL and abs(h - ch) <= ch * LADDER_SIZE_TOL
        for cw, ch in LADDER_REGISTERED_SIZES
    )


def check_ladder_undersized(rule: Rule, ctx: CheckContext) -> Iterator[Finding]:

    for lad in _ladders(ctx):
        if lad.layer and lad.layer.path and lad.layer.path[0] == "materials":
            continue
        try:
            w = float(lad.element.get("width") or 0.0)
            h = float(lad.element.get("height") or 0.0)
        except ValueError:
            continue
        if w <= 0 or h <= 0:
            continue
        if _is_registered_ladder_size(w, h):
            continue  # 在册 → 豁免
        if w * h < LADDER_MIN_REGISTERED_AREA * (1 - LADDER_SIZE_TOL):
            yield ctx.finding(
                rule,
                f"梯子 {lad.id} 尺寸 {w:g}×{h:g}px 不在官方在册尺寸集、且比最小官方梯子"
                f"（{1.65:g}×{0.48:g}）还小——异常缩小可能破坏攀爬",
                lad,
            )


#: note），暂用占位值；规则 disabled，不影响运行
LADDER_ATTACH_RADIUS_M = 8.0
#: 地形高差判定：这个半径内高差≥阈值即算"可吸附的地形断面"。

LADDER_TERRAIN_RADIUS_M = 8.0
LADDER_TERRAIN_STEP_M = 1.5


#

# 货轮/塔等"地形堆出的结构"其实是**烘焙层（height/dirt/alpha）里作者画的矢量 rect/path**，
# objects.svg 里完全可见。候选集 = 全部非 materials 图层的几何形状（物件层 + 烘焙层矢量
# 形状，含 desc 带 height=N 的地形结构 + boundaries 矩形），**不再按 category 过滤**。
# 高差采样降为辅助判据。
#

#   1. 排除 materials 图层（画布外调色板，非场景结构）
#   2. 排除 #ladder 自身（梯子不锚定梯子）
#   3. 无法算出世界几何的元素（无 x/y/d 的空形状）自然落选
# 除此之外**全部图层的 rect/path/形状都算候选**。

#: 候选集排除的顶层图层名
_LADDER_CANDIDATE_EXCLUDE_LAYERS = frozenset({"materials"})


def _world_points(obj: MapObject) -> list[tuple[float, float]]:
    """物件的世界坐标点集：rect 取四角、path 取折线顶点、其它取中心。空几何返回 []。

    独立于 render_model.build_scene（那个会跳过烘焙层，正是我们要的层），直接用
    obj.geometry（局部）+ obj.ctm + svg_to_world 复合到世界。
    """
    from rwrmap.core.transform import svg_to_world

    geom = getattr(obj, "geometry", None)
    if geom is None:
        return []
    if geom.kind == "rect" and geom.width is not None and geom.height is not None:
        x, y = geom.anchor
        w, h = geom.width, geom.height
        local = [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
    elif geom.kind == "path":
        local = geom.flatten() or geom.points or [geom.anchor]
    else:
        local = [geom.center]
    return [svg_to_world(*obj.ctm.apply(px, py)) for px, py in local]


def _world_box(obj: MapObject):
    """物件的世界轴对齐包围盒 (minx,miny,maxx,maxy)；空几何返回 None。"""
    pts = _world_points(obj)
    if not pts:
        return None
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def _point_seg_dist(px: float, py: float, ax: float, ay: float,
                    bx: float, by: float) -> float:
    """点到线段 (a,b) 的距离。"""
    dx, dy = bx - ax, by - ay
    seg2 = dx * dx + dy * dy
    if seg2 == 0.0:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / seg2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _box_dist(x: float, y: float, b) -> float:
    """点到轴对齐包围盒 b=(x0,y0,x1,y1) 的距离（盒内为 0）。"""
    dx = max(b[0] - x, 0, x - b[2])
    dy = max(b[1] - y, 0, y - b[3])
    return math.hypot(dx, dy)


def _build_ladder_candidates(objects) -> list[tuple[tuple, list | None]]:
    """收集吸附候选：全部非 materials 图层的形状，返回 [(世界bbox, 世界折线或None)]。

    rect/点状候选只留 bbox（精确）；path 额外留折线顶点，供 bbox 粗筛命中后精算
    点到折线距离——避免整图环形 path 的大 bbox 把所有梯子都误判为"贴附"。
    """
    cands: list[tuple[tuple, list | None]] = []
    for ob in objects.objects:
        if ob.label == "#ladder":
            continue  # 梯子不锚定梯子
        if ob.layer and ob.layer.path and ob.layer.path[0] in _LADDER_CANDIDATE_EXCLUDE_LAYERS:
            continue
        pts = _world_points(ob)
        if not pts:
            continue
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        bbox = (min(xs), min(ys), max(xs), max(ys))
        geom = getattr(ob, "geometry", None)
        poly = pts if (geom is not None and geom.kind == "path" and len(pts) >= 2) else None
        cands.append((bbox, poly))
    return cands


def check_ladder_unattached(rule: Rule, ctx: CheckContext) -> Iterator[Finding]:
    """孤立梯子（附近无任何几何形状可吸附、也无地形断面）→ warning。"""
    from rwrmap.core.terrain_mesh import make_height_sampler

    objects = ctx.objects
    if objects is None or ctx.scoped:
        return  # 文件级结构规则，增量模式跳过（重建全图候选太贵）
    cands = _build_ladder_candidates(objects)
    sampler = make_height_sampler(ctx.map_dir)
    R = LADDER_ATTACH_RADIUS_M

    def near_geometry(x: float, y: float) -> bool:
        for bbox, poly in cands:
            if _box_dist(x, y, bbox) > R:
                continue
            if poly is None:  # rect/点：bbox 即精确
                return True
            # path：bbox 命中后精算点到折线距离
            for i in range(len(poly) - 1):
                ax, ay = poly[i]
                bx, by = poly[i + 1]
                if _point_seg_dist(x, y, ax, ay, bx, by) <= R:
                    return True
        return False

    def terrain_step(x: float, y: float) -> bool:  # 辅助判据
        r = LADDER_TERRAIN_RADIUS_M
        hs = [sampler(x, y)] + [
            sampler(x + dx, y + dy)
            for dx, dy in ((r, 0), (-r, 0), (0, r), (0, -r))
        ]
        return max(hs) - min(hs) >= LADDER_TERRAIN_STEP_M

    for lad in _ladders(ctx):
        if lad.layer and lad.layer.path and lad.layer.path[0] == "materials":
            continue
        lx, ly = lad.world_center
        if near_geometry(lx, ly) or terrain_step(lx, ly):
            continue
        yield ctx.finding(
            rule,
            f"梯子 {lad.id} 附近 {R:g}m 内没有任何可吸附的形状（建筑/墙/栏杆/"
            "烘焙层地形结构等），也无地形断面——孤立梯子游戏内可能不生成",
            lad,
        )


def check_vehicle_out_of_world(rule: Rule, ctx: CheckContext) -> Iterator[Finding]:
    w, h = ctx.world_size
    for v in _vehicles(ctx):
        if v.layer and v.layer.path[0] == "materials":
            continue
        x, y = v.world_anchor
        if ctx.in_world(x, y):
            continue
        yield ctx.finding(
            rule,
            f"载具刷新点 {v.id} 的落点 ({x:.0f}, {y:.0f}) 在世界范围 "
            f"0~{w:.0f} × 0~{h:.0f} 米之外",
            v,
        )


def check_materials_object_in_world(rule: Rule, ctx: CheckContext) -> Iterator[Finding]:
    if ctx.objects is None:
        return
    for obj in ctx.scoped_objects():
        if not obj.layer or obj.layer.path[0] != "materials":
            continue
        x, y = obj.world_anchor
        if not ctx.in_world(x, y):
            continue  # 素材调色板本来就在画布外
        yield ctx.finding(
            rule,
            f"物件 {obj.id} 在 materials 素材层里，但落点 ({x:.0f}, {y:.0f}) "
            "落在正式地图区内——素材层的样品应当留在画布之外",
            obj,
        )


def check_desc_suspicious_entry(rule: Rule, ctx: CheckContext) -> Iterator[Finding]:
    if ctx.objects is None:
        return
    for obj in ctx.scoped_objects():
        if not obj.desc.fields:
            continue  # 整段自由文本的 desc 是人写的注记，不是数据
        for entry in obj.desc.entries:
            if entry.key is not None or entry.is_comment or not entry.raw:
                continue
            if FLAG_PATTERN.match(entry.raw):
                continue  # 无值标志，如 no_collision_side1
            yield ctx.finding(
                rule,
                f"物件 {obj.id} 的 desc 里有一段既不是 key=value、也不像标志的内容："
                f"{entry.raw!r}",
                obj,
            )


def check_path_arc_command(rule: Rule, ctx: CheckContext) -> Iterator[Finding]:
    if ctx.objects is None:
        return
    for warning in ctx.objects.warnings:
        if warning.code != "path_has_arc_command":
            continue
        obj = ctx.objects.object_by_id(warning.element_id or "")
        yield ctx.finding(rule, warning.message, obj)


def check_wall_curve_subdivision(rule: Rule, ctx: CheckContext) -> Iterator[Finding]:
    if ctx.objects is None:
        return
    for obj in ctx.scoped_objects():
        if obj.layer and (obj.layer.path[0] == "height" or obj.layer.path[0].startswith("alpha_")):
            continue  # 烘焙源由 SVG 栅格器绘制，不生成引擎墙段。
        if not obj.geometry.has_curves:
            continue
        segments = obj.geometry.engine_segment_count
        if segments < 50:
            continue
        yield ctx.finding(
            rule,
            f"曲线路径 {obj.id} 会被引擎按约 1m 的段长切成约 {segments} 段折线、"
            f"生成约 {segments + 1} 根分隔柱",
            obj,
        )


def check_duplicate_element_id(rule: Rule, ctx: CheckContext) -> Iterator[Finding]:
    if ctx.scoped:
        return  # 文件级/全局规则不参与增量校验
    if ctx.objects is None:
        return
    document = ctx.objects.document
    seen: dict[str, list] = {}
    for element in document.elements():
        element_id = element.get("id")
        if element_id:
            seen.setdefault(element_id, []).append(element)
    for element_id, elements in seen.items():
        if len(elements) > 1:
            # 重复的可能是 desc 等非物件元素，物件模型反查不到行号，这里直接按字节位置定位
            lines = [document.line_of(el) for el in elements if document.has_span(el)]
            where = f"（第 {'、'.join(map(str, lines))} 行）" if lines else ""
            yield Finding(
                rule_id=rule.id,
                severity=rule.severity,
                message=f"id \"{element_id}\" 在文件里出现了 {len(elements)} 次{where}",
                fix=rule.fix,
                file=ctx.svg_path,
                line=lines[0] if lines else None,
                element_id=element_id,
            )


#: MapDirectory.scan() 的问题码 → 修复建议
FILE_RULE_FIXES = {
    "map_config_xml_invalid": "按报错行列修复 XML 标签、属性引号和闭合结构；空文件需从备份恢复",
    "map_config_root_missing": "将顶层根元素改为 <map_config>，去掉包在它外面的额外元素",
    "map_config_unreadable": "检查文件读取权限和文件是否仍在原路径，然后重新加载地图",
    "missing_required_file": "从同类地图复制一份再改，或确认目录路径没写错",
    "bad_png": "用图像软件重新导出这张 PNG",
    "missing_terrain_cfg": "从同包的其它地图复制一份 terrain.cfg 并按本图调整 "
    "PageSize / PageWorldX / MaxHeight",
    "terrain_cfg_no_max_height": "补一行 MaxHeight=<灰度255对应的米数>",
    "terrain_cfg_no_page_size": "补一行 PageSize=<高度图边长像素>",
    "terrain_cfg_from_package": "如需本图独立的高度参数，在地图目录里放一份 terrain.cfg",
    "missing_heightmap": "补上高度图，或把 terrain.cfg 的 Heightmap.image 改成实际文件名",
    "heightmap_not_grayscale": "另存为 8bit 灰度 PNG",
    "heightmap_bit_depth": "另存为 8bit 灰度 PNG",
    "heightmap_has_gama": "导出时去掉 gamma 信息（65 张官方图无一带 gAMA）",
    "heightmap_not_square": "高度图必须是正方形，边长等于 terrain.cfg 的 PageSize",
    "heightmap_size_mismatch": "把高度图缩放到 PageSize×PageSize，或改 terrain.cfg 的 PageSize",
    "svg_scale_mismatch": "objects.svg 的 width/height 必须等于 PageWorldX×2 像素",
    "missing_init_match": "补一个 init_match.xml，否则快速比赛的默认配置会接管兵力与倍率",
    "init_match_no_start_game": "init_match.xml 里补一条 <command class=\"start_game\" …>",
    "faction_count_mismatch": "为预期参战阵营补齐 init_match 的 <faction> 设置；"
    "直接执行 start_game XML 时，条数必须等于当次实际加载阵营数（含中立阵营），不要只按 min_factions 填写",
    "reference_unresolved": "确认文件名拼写，或把提供该文件的包加入依赖",
}


def check_map_directory(rule: Rule, ctx: CheckContext) -> Iterator[Finding]:

    if ctx.scoped:
        return  # 文件级/全局规则不参与增量校验
    for issue in ctx.map_dir.scan(ctx.resources):
        yield _issue_to_finding(issue)


def _issue_to_finding(issue: MapIssue) -> Finding:
    return Finding(
        rule_id=issue.code,
        severity=issue.severity,
        message=issue.message,
        fix=FILE_RULE_FIXES.get(issue.code, ""),
        file=issue.path,
        line=issue.line,
    )


def _incomplete_index_finding(rule: Rule, ctx: CheckContext) -> Finding:
    """资产索引不完整时不下结论，只说明为什么跳过。"""
    roots = "、".join(str(r) for r in ctx.assets.roots) or "（无）"
    return Finding(
        rule_id=rule.id,
        severity=INFO,
        message=f"跳过：扫到的包根目录里没有 vanilla，无法判定资源是否真的不存在"
        f"（已扫 {roots}）",
        fix="用 --packages 指向游戏本体的 media/packages 再跑一次",
        file=ctx.map_dir.path,
    )


def _placed_in_world(ctx: CheckContext, obj: MapObject) -> bool:
    """物件是不是真的摆在地图里。"""
    x, y = obj.world_anchor
    return ctx.in_world(x, y)


def _template_definitions(ctx: CheckContext) -> set[str]:
    """本图 objects.svg 里定义的模板名（``name = xxx;``）。"""
    if ctx.objects is None:
        return set()
    return {o.name for o in ctx.objects.template_definitions if o.name}


#

# "图层名当数据"管的是编辑器别替 mod 假设图层名；引擎自己怎么认，照引擎来）。


#: ``Ogre::StringUtil::startsWith(label, "layer", true)``——先转小写再比）。
#: ``materials`` / ``bases`` / ``road`` / ``alpha_road`` / ``offroad`` 各走专门分支；
#: 其余名字（library、alpha_grass、references、height……）一律不当物件加载。
ENGINE_OBJECT_LAYER_PREFIX = "layer"


def parse_bool(value: str | None, default: bool = False) -> bool:

    v = (value or "").strip().lower()
    if v.startswith(("true", "yes", "1")):
        return True
    if v.startswith(("false", "no", "0")):
        return False
    return default


def _in_scope(ctx: CheckContext, obj: MapObject) -> bool:

    return ctx.scope_ids is None or obj.id in ctx.scope_ids


def _top_root(obj: MapObject):
    layer = obj.layer
    while layer is not None and layer.parent is not None:
        layer = layer.parent
    return layer


def _top_layer(obj: MapObject) -> str:
    # 沿父链走到顶，不用 layer.path（每次都拼元组，全图扫一遍在增量校验里太贵）
    layer = obj.layer
    if layer is None:
        return ""
    while layer.parent is not None:
        layer = layer.parent
    return layer.label


def _engine_loads(obj: MapObject) -> bool:
    """这个物件所在的顶层图层会不会被引擎当物件层加载。"""
    return _top_layer(obj).lower().startswith(ENGINE_OBJECT_LAYER_PREFIX)


def _mentions(obj: MapObject, keyword: str) -> bool:

    return keyword in (obj.label or "") or keyword in (obj.id or "")


def _crate_rects(ctx: CheckContext) -> Iterator[MapObject]:

    from rwrmap.core.desc import parse_desc
    from rwrmap.core.geometry import parse_geometry
    from rwrmap.core.objects_svg import SVG_NS, LABEL_ATTR
    from rwrmap.core.transform import Matrix, parse_transform

    if ctx.objects is None:
        return
    layers = {layer.element: layer for layer in ctx.objects.all_layers}
    for element in ctx.objects.document.root.iter(f"{{{SVG_NS}}}rect"):
        markers = (element.get("id", ""), element.get(LABEL_ATTR, ""))
        if not any("crate" in s for s in markers):
            continue
        # 矩形分派中这些类别先于普通 crate；有歧义时宁可不推定为箱子。
        if any(k in s for k in ("building", "rock", "grenadecrate") for s in markers):
            continue
        if ctx.scope_ids is not None and element.get("id") not in ctx.scope_ids:
            continue
        desc = parse_desc(element.findtext(f"{{{SVG_NS}}}desc"))
        if "material" in desc or desc.get("type") == "vehicle":
            continue
        ancestors = list(element.iterancestors())
        layer = next((layers[a] for a in ancestors if a in layers), None)
        ctm = Matrix.identity()
        for node in [*reversed(ancestors), element]:
            ctm = ctm @ parse_transform(node.get("transform"))
        obj = MapObject(element, "rect", layer, desc, None,
                        parse_geometry("rect", element.attrib),
                        parse_transform(element.get("transform")), ctm)
        if _engine_loads(obj):
            yield obj


def check_crate_out_of_world(rule: Rule, ctx: CheckContext) -> Iterator[Finding]:
    """箱子中心越界会导致引擎找不到世界块，不能沿用载具的 5m 容差。"""
    size = ctx.map_dir.world_size
    # 当前证据只覆盖正方形世界；缺配置时不能假定 1024m 后报致命错误。
    if size is None or size[0] != size[1] or not math.isfinite(size[0]) or size[0] <= 0:
        return
    w, h = size
    for obj in _crate_rects(ctx):
        x, y = obj.world_anchor
        if 0 <= x <= w and 0 <= y <= h:
            continue
        yield ctx.finding(
            rule, f"箱子 {obj.id or '（无 id）'} 的中心 ({x:g}, {y:g}) 米在世界范围 "
            f"[0, {w:g}] × [0, {h:g}] 之外或不是有限坐标；加载该物件时引擎无法定位世界块，"
            "会报 CHECK, crate, error while creating objects 并停机。", obj)


def _is_engine_wall(obj: MapObject) -> bool:

    return obj.tag == "path" and _mentions(obj, "wall") and not _mentions(obj, "trench")


#: **命中第一个就定类**。比如 id 同时含 ``general`` 和 ``wall_template`` 的算 general。

MATERIALS_KINDS = (
    "material",
    "general",
    "texture_groups",
    "building_style",
    "wall_template",
    "mesh_set_template",
    "rock_config",
    "mesh_template",
    "decal_template",
    "post_template",
)


def _materials_definitions(ctx: CheckContext) -> list[tuple[str, MapObject]]:
    """materials 顶层图层里的定义，**按文档顺序**，附引擎分类；不属于任何类的跳过。"""
    if ctx.objects is None:
        return []
    if "materials_definitions" in ctx._memo:
        return ctx._memo["materials_definitions"]
    out: list[tuple[str, MapObject]] = []
    ctx._memo["materials_definitions"] = out
    for root in ctx.objects.root_layers:
        if not root.label.lower().startswith("materials"):
            continue
        order = {el: i for i, el in enumerate(root.element.iter())}
        objs = sorted(
            (o for layer in root.walk() for o in layer.objects),
            key=lambda o: order.get(o.element, 0),
        )
        for o in objs:
            kind = next((k for k in MATERIALS_KINDS if _mentions(o, k)), None)
            if kind is not None:
                out.append((kind, o))
    return out


def _wall_template_names(ctx: CheckContext) -> set[str]:

    return {o.name for kind, o in _materials_definitions(ctx) if kind == "wall_template" and o.name}


def check_materials_layer_order(rule: Rule, ctx: CheckContext) -> Iterator[Finding]:

    if ctx.objects is None or ctx.scoped:
        return
    roots = ctx.objects.root_layers
    first_mat = next(
        (i for i, r in enumerate(roots) if r.label.lower().startswith("materials")), None
    )
    if first_mat is None:
        return
    early = [r for r in roots[:first_mat]
             if r.label.lower().startswith(ENGINE_OBJECT_LAYER_PREFIX)]
    if not early:
        return

    # 只有别的模板引用 ⇒ 静默不生成（warning）；一个模板引用都没有 ⇒ 无害，不报
    early_ids = {id(r) for r in early}
    fatal = soft = 0
    for obj in ctx.objects.objects:
        if id(_top_root(obj)) not in early_ids:
            continue
        if (_is_engine_wall(obj) and obj.desc.get("template")) or (
            _is_engine_platform(obj) and obj.desc.get("wall_template")
        ):
            fatal += 1
        elif obj.desc.get("template") or obj.title:
            soft += 1
    if not fatal and not soft:
        return
    names = "、".join(r.label for r in early)
    if fatal:
        message = (f"materials 图层排在物件层 {names} 后面：引擎按文档顺序处理顶层图层，处理到这些层时"
                   f"模板还没注册——其中 {fatal} 条墙/平台会报 wall template not found，引擎停机或崩溃")
    else:
        message = (f"materials 图层排在物件层 {names} 后面：这些层里 {soft} 个引用模板的物件"
                   "在模板注册前就被处理，会静默不生成")
    finding = ctx.finding(
        rule, message, file=ctx.svg_path, element_id=roots[first_mat].element.get("id")
    )
    yield finding if fatal else replace(finding, severity=WARNING)


_MATERIAL_REQUIRED = {
    "building": ("detail_texture", "1st_floor_1"),
    "tree": ("detail_texture",),
}


def check_material_incomplete(rule: Rule, ctx: CheckContext) -> Iterator[Finding]:
    """建筑/树材质缺了引擎必需的键——解析 materials 时就停机，没有物件用它也一样。"""
    if ctx.objects is None:
        return
    for kind, obj in _materials_definitions(ctx):
        if kind != "material" or not _in_scope(ctx, obj):
            continue
        mtype = obj.desc.get("type") or "building"
        missing = [k for k in _MATERIAL_REQUIRED.get(mtype, ()) if not obj.desc.get(k)]
        if not missing:
            continue
        yield ctx.finding(
            rule,
            f"{mtype} 材质 {obj.name or obj.id} 缺少 {'、'.join(missing)}：引擎解析 materials 时"
            "报错并停机，整张图加载失败（没有物件用这个材质也一样）",
            obj,
        )


def check_material_color_needs_style(rule: Rule, ctx: CheckContext) -> Iterator[Finding]:

    if ctx.objects is None:
        return
    for kind, obj in _materials_definitions(ctx):
        if kind != "material" or obj.element.get("style") is not None or not _in_scope(ctx, obj):
            continue
        keys = [k for k in ("color", "roof_color")
                if (obj.desc.get(k) or "").strip() in ("stroke", "fill")]
        if not keys:
            continue
        yield ctx.finding(
            rule,
            f"材质 {obj.name or obj.id} 的 {'、'.join(f'{k} = {obj.desc.get(k).strip()}' for k in keys)} "
            "要从元素的 style 取颜色，但这个元素没有 style 属性：引擎会读空指针直接崩溃",
            obj,
        )


def check_wall_template_mesh_set(rule: Rule, ctx: CheckContext) -> Iterator[Finding]:
    """墙模板定义里的 ``mesh_set_template`` 指向的 mesh set 不存在，或写在它后面——引擎停机。"""
    if ctx.objects is None:
        return
    defs = _materials_definitions(ctx)
    all_sets = {o.name for kind, o in defs if kind == "mesh_set_template" and o.name}
    seen: set[str] = set()
    for kind, obj in defs:
        if kind == "mesh_set_template" and obj.name:
            seen.add(obj.name)
            continue
        if kind != "wall_template" or not _in_scope(ctx, obj):
            continue
        ref = obj.desc.get("mesh_set_template")
        if not ref or ref in seen:
            continue
        if ref in all_sets:
            why = (f"name = {ref} 的 mesh set 写在这个墙模板**后面**；引擎按文档顺序单遍解析 "
                   "materials，解析到这里时它还不存在")
            fix = f"把 name = {ref} 的 mesh set 定义挪到这个墙模板定义前面"
        else:
            why = f"本图 materials 层没有 name = {ref} 的 mesh set 定义"
            fix = "改成已有的 mesh set 名，或在这个墙模板前面补一个 mesh set 定义"
        yield ctx.finding(
            rule,
            f"墙模板 {obj.name or obj.id} 的 mesh_set_template = {ref}：{why}。"
            "引擎会报 mesh set template not found 并停机——哪怕没有任何墙用这个模板",
            obj,
            fix=fix,
        )


def check_wall_template_undefined(rule: Rule, ctx: CheckContext) -> Iterator[Finding]:
    """墙的 ``template`` 在本图的墙模板表里找不到——引擎会停机，整张图加载失败。

    没写 ``template`` 的墙不报：语料里 319 条这样的墙（多为平台边线），所在地图都能正常加载。
    """
    if ctx.objects is None:
        return
    # 先挑出范围内带 template 的墙，没有就不必建墙模板表（增量校验每次只看一两个物件）
    walls = [
        o for o in ctx.scoped_objects()
        if _is_engine_wall(o) and o.desc.get("template") and _engine_loads(o)
    ]
    if not walls:
        return
    names = _wall_template_names(ctx)
    for obj in walls:
        name = obj.desc.get("template")
        if name in names:
            continue
        hint = ""
        if ctx.assets.complete and ctx.assets.mesh_package(name) is not None:
            hint = "（包里有同名 mesh，但墙只查墙模板表，不按 mesh 名兜底）"
        yield ctx.finding(
            rule,
            f"墙的 template = {name}：本图 materials 层没有 name = {name} 的墙模板{hint}。"
            "引擎会报 wall template not found 并停机，整张图加载失败",
            obj,
        )


def check_wall_merge_disconnected(rule: Rule, ctx: CheckContext) -> Iterator[Finding]:

    from rwrmap.core.path_edit import absolute_segments, to_subpaths

    for obj in ctx.scoped_objects():
        if not _is_engine_wall(obj) or not _engine_loads(obj):
            continue
        if not parse_bool(obj.desc.get("merge")):
            continue
        segments = getattr(obj.geometry, "segments", None)
        if not segments:
            continue
        pieces = len(to_subpaths(absolute_segments(segments)))
        if pieces <= 1:
            continue
        yield ctx.finding(
            rule,
            f"merge = 1 的墙由 {pieces} 段不相连的子路径组成：引擎报 wall set to be merged, "
            "but is disconnected itself -- fix your walls! 并停机，整张图加载失败",
            obj,
        )


def check_wall_zero_segment_subpath(rule: Rule, ctx: CheckContext) -> Iterator[Finding]:

    from rwrmap.core.path_edit import absolute_segments, to_subpaths

    for obj in ctx.scoped_objects():
        if not _is_engine_wall(obj) or not _engine_loads(obj):
            continue
        segments = getattr(obj.geometry, "segments", None)
        if not segments:
            # d 为空或解析不出任何线段：同样是"零线段"，引擎一样受不了
            yield ctx.finding(
                rule, "这条墙没有任何线段（d 为空或画不出线）：引擎加载到这里会直接终止", obj
            )
            continue
        subpaths = to_subpaths(absolute_segments(segments))
        lonely = [index for index, sub in enumerate(subpaths) if len(sub.points) < 2]
        if not lonely:
            continue
        which = "、".join(f"第 {index + 1} 段" for index in lonely[:3])
        more = "…" if len(lonely) > 3 else ""
        yield ctx.finding(
            rule,
            f"这条墙里有 {len(lonely)} 个孤立点（{which}{more}只有一个节点、连不成线）："
            "服务器加载到这一层会直接终止——没有报错、没有崩溃提示，日志就断在半路",
            obj,
        )


def _is_engine_platform(obj: MapObject) -> bool:

    return obj.tag == "path" and _mentions(obj, "platform")


#: 第 i 块 = [i×边长, (i+1)×边长)），块数是引擎常量。

#: 456→13、520→15、600→17）全部符合 floor(x ÷ (1024/30))；② map1 里作者留的 `grid`
#: 图层（默认隐藏）线距 68.26 svg = 34.13m = 1024/30。小地图上的格子就是这个块
#: （HUD 里按 `MapViewBlockBase` 逐块画）
WORLD_BLOCKS_PER_SIDE = 30


BASE_MAX_BLOCK_SPAN = 4


def _block_of(coord: float, block: float) -> int:

    import math

    return math.floor(coord / block)


def check_base_zone_block_span(rule: Rule, ctx: CheckContext) -> Iterator[Finding]:

    import math

    from rwrmap.core.edit_controller import object_corners

    if ctx.objects is None:
        return
    world_w, _ = ctx.world_size
    block = world_w / WORLD_BLOCKS_PER_SIDE
    if block <= 0:
        return
    for obj in ctx.scoped_objects():
        if obj.tag != "rect" or not _top_layer(obj).lower().startswith("bases"):
            continue
        name = obj.desc.get("name")
        if not name:
            continue
        corners = object_corners(obj)
        if not corners:
            continue
        xs = [p[0] for p in corners]
        ys = [p[1] for p in corners]
        span_x = _block_of(max(xs), block) - _block_of(min(xs), block)
        span_y = _block_of(max(ys), block) - _block_of(min(ys), block)
        span = max(span_x, span_y)
        if span <= BASE_MAX_BLOCK_SPAN:
            continue
        yield ctx.finding(
            rule,
            f"据点「{name}」的占领区跨了 {span + 1} 个世界块（本图一块 {block:.0f} 米，"
            f"上限 {BASE_MAX_BLOCK_SPAN + 1} 块）：加载这个据点的模式下，引擎会报 "
            "capture zone out of bounds 然后停机。把矩形改小或拆成两个据点",
            obj,
        )


def _platform_groups(ctx: CheckContext):
    """按**父分组**收拢平台边：``{父元素: {deck_start: [...], deck_end: [...]}}``。"""
    from rwrmap.core.geometry import parse_path_data
    from rwrmap.core.path_edit import absolute_segments, to_subpaths

    groups: dict = {}
    for obj in ctx.objects.objects:
        if obj.tag != "path" or not _mentions(obj, "platform") or not _engine_loads(obj):
            continue
        kind = obj.desc.get("type")
        if kind not in ("deck_start", "deck_end"):
            continue
        segments = parse_path_data(obj.element.get("d") or "")
        nodes = sum(len(sub.points) for sub in to_subpaths(absolute_segments(segments))) if segments else 0
        parent = obj.element.getparent()
        entry = groups.setdefault(id(parent), {"deck_start": [], "deck_end": []})
        entry[kind].append((obj, nodes))
    return groups


def check_platform_group_shape(rule: Rule, ctx: CheckContext) -> Iterator[Finding]:

    if ctx.objects is None:
        return
    for entry in _platform_groups(ctx).values():
        starts, ends = entry["deck_start"], entry["deck_end"]
        if not starts or not ends:
            continue  # 组里只有单边：官方图就有，引擎不当回事
        targets = [obj for obj, _ in starts + ends if _in_scope(ctx, obj)]
        if not targets:
            continue
        if len(starts) > 1 or len(ends) > 1:
            yield ctx.finding(
                rule,
                f"这个分组里有 {len(starts)} 条起始边、{len(ends)} 条结束边——"
                "一个分组只能放一对平台边。引擎会把两条平台的点混在一起配对，"
                "服务器可能直接终止（没有任何报错）。把多出来的那对移到自己的分组里",
                targets[0],
            )
            continue
        start_nodes = starts[0][1]
        end_nodes = ends[0][1]
        if start_nodes != end_nodes:
            yield ctx.finding(
                rule,
                f"平台的起始边有 {start_nodes} 个节点、结束边有 {end_nodes} 个——"
                "两边节点数必须一致，否则引擎报 creating platform, start size "
                f"{start_nodes} != end size {end_nodes} 后停机，整张图加载失败",
                targets[0],
            )


def check_platform_wall_template_undefined(rule: Rule, ctx: CheckContext) -> Iterator[Finding]:

    if ctx.objects is None:
        return
    edges = [
        o for o in ctx.scoped_objects()
        if _is_engine_platform(o) and o.desc.get("wall_template") and _engine_loads(o)
    ]
    if not edges:
        return
    names = _wall_template_names(ctx)
    for obj in edges:
        name = obj.desc.get("wall_template")
        if name in names:
            continue
        yield ctx.finding(
            rule,
            f"平台边的 wall_template = {name}：本图 materials 层没有这个墙模板。引擎报 wall template "
            "not found 后读空指针，**进程直接崩溃**，整张图加载失败",
            obj,
        )


def check_template_undefined(rule: Rule, ctx: CheckContext) -> Iterator[Finding]:
    """模板名在本图没定义，且**所有已知包里都没有同名 mesh / static_object**。"""
    if ctx.objects is None:
        return
    # 顺序要紧：先判「不完整」再判「空」，否则索引空的时候会一声不吭地跳过，
    # 用户看不出规则压根没跑
    if not ctx.assets.complete:
        yield _incomplete_index_finding(rule, ctx)
        return
    if ctx.assets.empty:
        return
    defined = _template_definitions(ctx)
    for obj in ctx.scoped_objects():
        if not _engine_loads(obj) or not _placed_in_world(ctx, obj):
            continue
        wall = _is_engine_wall(obj)
        platform = _is_engine_platform(obj)
        for key in ("template", "wall_template"):
            if key == "template" and wall:
                continue
            if key == "wall_template" and platform:
                continue
            name = obj.desc.get(key)
            if not name or name in defined:
                continue
            if ctx.assets.mesh_package(name) is not None:
                continue
            yield ctx.finding(
                rule,
                f"{key} = {name}：本图没有 name = {name} 的模板定义，"
                f"扫过的所有包里也没有同名 mesh / static_object",
                obj,
            )


def check_vehicle_key_unresolved(rule: Rule, ctx: CheckContext) -> Iterator[Finding]:
    """载具 ``key=`` 指向的 .vehicle 在所有已知包里都不存在。"""
    if ctx.objects is None:
        return
    # 顺序要紧：先判「不完整」再判「空」，否则索引空的时候会一声不吭地跳过，
    # 用户看不出规则压根没跑
    if not ctx.assets.complete:
        yield _incomplete_index_finding(rule, ctx)
        return
    if ctx.assets.empty:
        return
    for vehicle in _vehicles(ctx):
        key = vehicle.desc.get("key")
        if not key or ctx.assets.vehicle_package(key) is not None:
            continue
        if not _placed_in_world(ctx, vehicle):
            continue
        yield ctx.finding(
            rule,
            f"key = {key}：扫过的所有包里都没有这个 .vehicle"
            "（既没有同名文件，也没有阵营资源声明过这个 key）",
            vehicle,
        )


def check_splat_combined_fallback(rule: Rule, ctx: CheckContext) -> Iterator[Finding]:
    """带 alpha 的地表层超过 4 个 ⇒ combined_alpha 装不下。"""
    if ctx.scoped:
        return  # 文件级/全局规则不参与增量校验
    if ctx.objects is None:
        return
    layers = alpha_layers(terrain_layers(ctx.objects))
    if len(layers) <= COMBINED_ALPHA_CHANNELS:
        return
    names = "/".join(layer.material for layer in layers)
    yield ctx.finding(
        rule,
        f"声明了 {len(layers)} 个带 alpha 的地表层（{names}），超过 "
        f"terrain5_combined_alpha.png 的 {COMBINED_ALPHA_CHANNELS} 个通道",
        file=ctx.svg_path,
    )


def check_splat_alpha_unused(rule: Rule, ctx: CheckContext) -> Iterator[Finding]:
    """磁盘上有 terrain5_alpha_X.png，但 materials 层里没有任何一层引用它。

    引擎只读声明过的层，这些文件是烘焙残留的死文件——占空间，还会让人以为
    地图有更多层。map11 的 asphalt/sand、map7 的 asphalt 都是这种。
    """
    if ctx.scoped:
        return  # 文件级/全局规则不参与增量校验
    if ctx.objects is None:
        return
    layers = terrain_layers(ctx.objects)
    if not layers:
        return  # 连声明都没有就别猜了
    for material in unused_alpha_files(layers, list(ctx.map_dir.splat_alphas)):
        yield ctx.finding(
            rule,
            f"terrain5_alpha_{material}.png 在目录里，但 materials 层没有任何一层"
            f"引用它——引擎不会读它",
            file=ctx.map_dir.path / f"terrain5_alpha_{material}.png",
        )


# 规则表


RULES: list[Rule] = [
    Rule(
        id="crate_out_of_world", title="箱子中心越出世界边界", severity=ERROR,
        evidence='检查项「箱子中心越出世界边界」的判定逻辑见 check_crate_out_of_world。',
        fix="将箱子中心移回地图范围内；检查元素及父分组的 transform，不能仅检查矩形左上角",
        check=check_crate_out_of_world,
        filters="原 DOM 的 rect（含无 desc/title）；id/label 含小写 crate；顶层 layer*；"
        "排除 building/rock/grenadecrate 标记、material 属性或 vehicle 类型歧义；"
        "只在已知正方形世界范围判定；支持按 id 增量；不按可见性或在图内过滤",
        calibration='未提供公开地图集的误报率数据，请结合目标地图复核。',
    ),
    Rule(
        id="map_directory",
        title="地图目录完整性",
        severity=WARNING,  # 实际严重级由每条 MapIssue 自己决定
        evidence='检查项「地图目录完整性」的判定逻辑见 check_map_directory。',
        fix="",
        check=check_map_directory,
        filters="仅文件/目录级检查（terrain.cfg/heightmap/init_match 等），不遍历 objects；"
        "增量模式（scoped）整条跳过",
        calibration='未提供公开地图集的误报率数据，请结合目标地图复核。',
    ),
    Rule(
        id="vehicle_spawn_missing_marker",
        title="载具刷新点缺少 spawn 标记",
        severity=WARNING,
        evidence='检查项「载具刷新点缺少 spawn 标记」的判定逻辑见 check_vehicle_spawn_marker。',
        fix="把 id 改成以 spawn 开头，或给矩形加上 transform 属性",
        check=check_vehicle_spawn_marker,
        filters="只查 vehicles 层载具（scoped_vehicles）；id 含 spawn 或带 transform 的豁免；"
        "非载具对象不查",
        calibration='未提供公开地图集的误报率数据，请结合目标地图复核。',
    ),
    Rule(
        id="vehicle_spawn_scaled",
        title="载具刷新点带缩放变换",
        severity=WARNING,
        evidence='检查项「载具刷新点带缩放变换」的判定逻辑见 check_vehicle_spawn_scaled。',
        fix="在 Inkscape 里按 Esc 取消选择后用旋转手柄（再次点击对象）调整，"
        "不要用 F1 选择工具拖角缩放；或直接把 transform 改成纯旋转矩阵",
        check=check_vehicle_spawn_scaled,
        filters="只查 vehicles 层载具；缩放阈值 0.02 以下当无缩放；非载具不查",
        calibration='未提供公开地图集的误报率数据，请结合目标地图复核。',
    ),
    Rule(
        id="ladder_undersized",
        title="梯子异常小（不在官方在册尺寸集且小于最小在册）",
        severity=WARNING,
        evidence='检查项「梯子异常小（不在官方在册尺寸集且小于最小在册）」的判定逻辑见 check_ladder_undersized。',
        fix="用物件库的内建梯子项重放（金标 6×2.25），或改成官方用过的尺寸",
        check=check_ladder_undersized,
        status="active",
        filters="只查 label=#ladder 的梯子；排除 materials 图层的样品梯子；在册尺寸集(±10%)"
        "命中者与面积≥最小在册者豁免；非梯子对象不查",
        calibration='未提供公开地图集的误报率数据，请结合目标地图复核。',
    ),
    Rule(
        id="ladder_unattached",
        title="梯子未贴附任何结构/地形形状",
        severity=WARNING,
        evidence='检查项「梯子未贴附任何结构/地形形状」的判定逻辑见 check_ladder_unattached。',
        fix="把梯子移到贴着某个形状（建筑/墙/栏杆/烘焙层地形结构）边缘 8m 内",
        check=check_ladder_unattached,
        status="active",
        filters='适用条件见 check_ladder_unattached。',
        calibration='未提供公开地图集的误报率数据，请结合目标地图复核。',
    ),

    # map16 命中在新候选集下瓦解（梯子在货轮形状内部，非"唯一斜顶候选"）；

    Rule(
        id="vehicle_out_of_world",
        title="载具刷新点在世界范围外",
        severity=ERROR,
        evidence='检查项「载具刷新点在世界范围外」的判定逻辑见 check_vehicle_out_of_world。',
        fix="把矩形移回地图范围内；若是素材样品，放进 materials 层并留在画布外",
        check=check_vehicle_out_of_world,
        filters="只查 vehicles；排除 materials 图层的载具样品；边界含 5m 容差（护栏物件）",
        calibration='未提供公开地图集的误报率数据，请结合目标地图复核。',
    ),
    Rule(
        id="materials_object_in_world",
        title="素材层的物件落在正式地图区",
        severity=WARNING,
        evidence='检查项「素材层的物件落在正式地图区」的判定逻辑见 check_materials_object_in_world。',
        fix="把它移到正式图层，或移回画布外的素材区",
        check=check_materials_object_in_world,
        filters="只查 materials 图层内、且落点在世界范围内的对象（画布外的样品豁免）；"
        "非 materials 图层不查",
        calibration='未提供公开地图集的误报率数据，请结合目标地图复核。',
    ),
    Rule(
        id="desc_suspicious_entry",
        title="desc 里有可疑片段",
        severity=WARNING,
        evidence='检查项「desc 里有可疑片段」的判定逻辑见 check_desc_suspicious_entry。',
        fix="检查是不是多写了一个 ';'，或者漏写了键名",
        check=check_desc_suspicious_entry,
        filters="遍历所有 scoped 对象的 desc 键值片段；整段自由文本 desc（无 fields）跳过；"
        "合法无值标志（FLAG_PATTERN，如 no_collision_side1）与 # 注释行已排除",
        calibration='未提供公开地图集的误报率数据，请结合目标地图复核。',
    ),
    Rule(
        id="path_arc_command",
        title="路径使用了 SVG 圆弧命令 A",
        severity=ERROR,
        evidence='检查项「路径使用了 SVG 圆弧命令 A」的判定逻辑见 check_path_arc_command。',
        fix="在 Inkscape 里选中路径，执行「路径 → 对象转为路径」把弧转成贝塞尔曲线",
        check=check_path_arc_command,
        filters="只查 path 的 A/a（解析器 warnings）；height/alpha 烘焙源与非 path 不查",
        calibration='未提供公开地图集的误报率数据，请结合目标地图复核。',
    ),
    Rule(
        id="wall_curve_heavy",
        title="曲线路径会被切成大量折线段",
        severity=INFO,
        evidence='检查项「曲线路径会被切成大量折线段」的判定逻辑见 check_wall_curve_subdivision。',
        fix="若不需要这么细，把曲线改成折线可以显著减少段数与分隔柱",
        check=check_wall_curve_subdivision,
        filters="只查含曲线段的 path（scoped 对象）；height/alpha 烘焙源、直线折线和非 path 不查",
        calibration='未提供公开地图集的误报率数据，请结合目标地图复核。',
    ),
    Rule(
        id="duplicate_element_id",
        title="元素 id 重复",
        severity=WARNING,
        evidence='检查项「元素 id 重复」的判定逻辑见 check_duplicate_element_id。',
        fix="给其中一个换个 id",
        check=check_duplicate_element_id,
        filters="遍历全文档所有元素 id（不限图层/类型）；增量模式（scoped）整条跳过",
        calibration='未提供公开地图集的误报率数据，请结合目标地图复核。',
    ),
    Rule(
        id="template_undefined",
        title="desc 引用的 template 没有定义",
        severity=ERROR,
        evidence='检查项「desc 引用的 template 没有定义」的判定逻辑见 check_template_undefined。',
        fix="检查模板名拼写；注意写的是模板名不是文件名（rock_s4 而不是 rock_s4.mesh）",
        check=check_template_undefined,
        filters='适用条件见 check_template_undefined。',
        calibration='未提供公开地图集的误报率数据，请结合目标地图复核。',
    ),
    Rule(
        id="wall_template_undefined",
        title="墙的 template 不在本图的墙模板里（引擎停机）",
        severity=ERROR,
        evidence='检查项「墙的 template 不在本图的墙模板里（引擎停机）」的判定逻辑见 check_wall_template_undefined。',
        fix="改成本图 materials 层里已有的墙模板名（label 含 #wall_template 的定义的 name），"
        "或先在 materials 层补一个同名的墙模板定义",
        check=check_wall_template_undefined,
        filters="只查引擎加载的顶层图层（名字以 layer 开头，不分大小写）里的 path；"
        "墙 = label 或 id 含 wall（区分大小写），含 trench 的排除；没写 template 的墙不报；"
        "墙模板表 = materials 顶层图层里 label 或 id 含 wall_template 且有 name 的定义",
        calibration='未提供公开地图集的误报率数据，请结合目标地图复核。',
    ),
    Rule(
        id="materials_layer_order",
        title="materials 图层排在物件层后面（引擎停机）",
        severity=ERROR,
        evidence='检查项「materials 图层排在物件层后面（引擎停机）」的判定逻辑见 check_materials_layer_order。',
        fix="在 Inkscape 的图层面板里把 materials 图层拖回所有 layer… 图层的上面（文档里更靠前）",
        check=check_materials_layer_order,
        filters="只比较顶层图层的文档顺序：第一个 materials 开头的顶层图层之前，不能有 layer 开头的"
        "顶层图层（都不分大小写）；没有 materials 图层的图不查；前置物件层里有带模板的墙/平台才是 error，"
        "只有别的模板引用降为 warning，一个模板引用都没有就不报；增量模式（scoped）整条跳过",
        calibration='未提供公开地图集的误报率数据，请结合目标地图复核。',
    ),
    Rule(
        id="base_zone_block_span",
        title="据点的占领区跨了太多世界块（引擎停机）",
        severity=WARNING,
        evidence='检查项「据点的占领区跨了太多世界块（引擎停机）」的判定逻辑见 check_base_zone_block_span。',
        fix="把据点矩形缩到 5 块以内（本图一块 = 世界宽 ÷ 32），或拆成相邻的两个据点",
        check=check_base_zone_block_span,
        filters="只查顶层图层名以 bases 开头的 rect，且 desc 里有 name；按渲染后的角点取 AABB；"
        "块 = 世界宽 ÷ 30（引擎常量，非默认模式的据点层照查）",
        calibration='未提供公开地图集的误报率数据，请结合目标地图复核。',
    ),
    Rule(
        id="platform_group_shape",
        title="平台的分组不对（多放一对 / 起止节点数不等）",
        severity=ERROR,
        evidence='检查项「平台的分组不对（多放一对 / 起止节点数不等）」的判定逻辑见 check_platform_group_shape。',
        fix="把多出来的那对平台边移到它自己的分组（Inkscape 里选中两条边后 Ctrl+G 成组），"
        "并保证起止两条边的节点数一样多（画的时候一一对应）",
        check=check_platform_group_shape,
        filters="只查引擎加载的顶层图层里的 path；平台 = label 或 id 含 platform（区分大小写）"
        "且 desc 的 type 是 deck_start / deck_end；按父元素分组；组里缺一侧的不报"
        "（官方图有 5 个这样的残留，照常加载）；增量模式只报范围内的物件",
        calibration='未提供公开地图集的误报率数据，请结合目标地图复核。',
    ),
    Rule(
        id="wall_zero_segment_subpath",
        title="墙里有连不成线的孤立点（服务器无声终止）",
        severity=ERROR,
        evidence='检查项「墙里有连不成线的孤立点（服务器无声终止）」的判定逻辑见 check_wall_zero_segment_subpath。',
        fix="删掉那个孤立点，或把它接成完整的一段墙（一条子路径至少要两个节点）。"
        "在 Inkscape 里按 N 进节点工具，孤立点是孤零零的一个方块",
        check=check_wall_zero_segment_subpath,
        filters="只查引擎加载的顶层图层（名字以 layer 开头，不分大小写）里的 path；"
        "墙 = label 或 id 含 wall（区分大小写），含 trench 的排除；按 moveto 切子路径，"
        "任一子路径的节点数 < 2 即报；d 为空或解析不出线段的墙同样报",
        calibration='未提供公开地图集的误报率数据，请结合目标地图复核。',
    ),
    Rule(
        id="wall_merge_disconnected",
        title="merge = 1 的墙由多段子路径组成（引擎停机）",
        severity=ERROR,
        evidence='检查项「merge = 1 的墙由多段子路径组成（引擎停机）」的判定逻辑见 check_wall_merge_disconnected。',
        fix="把墙拆成几条各自单段的路径，或去掉 merge = 1",
        check=check_wall_merge_disconnected,
        filters='适用条件见 check_wall_merge_disconnected。',
        calibration='未提供公开地图集的误报率数据，请结合目标地图复核。',
    ),
    Rule(
        id="platform_wall_template_undefined",
        title="平台的 wall_template 不在本图的墙模板里（引擎崩溃）",
        severity=ERROR,
        evidence='检查项「平台的 wall_template 不在本图的墙模板里（引擎崩溃）」的判定逻辑见 check_platform_wall_template_undefined。',
        fix="改成本图 materials 层里已有的墙模板名（label 含 #wall_template 的定义的 name）",
        check=check_platform_wall_template_undefined,
        filters="只查引擎加载层里 label 或 id 含 platform 的 path；写了 wall_template 才查，查的是墙模板表"
        "（与 wall_template_undefined 同一张表，不按 mesh 名兜底）；base_wall_template 不查",
        calibration='未提供公开地图集的误报率数据，请结合目标地图复核。',
    ),
    Rule(
        id="material_incomplete",
        title="建筑/树材质缺必需的键（引擎停机）",
        severity=ERROR,
        evidence='检查项「建筑/树材质缺必需的键（引擎停机）」的判定逻辑见 check_material_incomplete。',
        fix="补上缺的键（可以照抄同图其他材质的 detail_texture / 1st_floor_1）",
        check=check_material_incomplete,
        filters="只看 materials 顶层图层里按引擎顺序归为 material 的定义（label 或 id 含 material，链首）；"
        "type 缺省按 building；building 要 detail_texture 与 1st_floor_1，tree 要 detail_texture；"
        "其他 type 不查；增量模式照常判定、只报范围内的物件",
        calibration='未提供公开地图集的误报率数据，请结合目标地图复核。',
    ),
    Rule(
        id="material_color_needs_style",
        title="材质颜色取自 style 但元素没有 style（引擎崩溃）",
        severity=ERROR,
        evidence='检查项「材质颜色取自 style 但元素没有 style（引擎崩溃）」的判定逻辑见 check_material_color_needs_style。',
        fix="给这个元素加上 style 属性（至少含 fill / stroke 颜色），或把 color / roof_color 改成显式颜色值",
        check=check_material_color_needs_style,
        filters="只看 materials 顶层图层里归为 material 的定义；color 或 roof_color 的值为 stroke / fill、"
        "且元素没有 style 属性才报（style 存在但缺 fill/stroke 的情况未测，不报）；增量模式只报范围内的物件",
        calibration='未提供公开地图集的误报率数据，请结合目标地图复核。',
    ),
    Rule(
        id="wall_template_mesh_set_undefined",
        title="墙模板引用的 mesh set 不存在或写在它后面（引擎停机）",
        severity=ERROR,
        evidence='检查项「墙模板引用的 mesh set 不存在或写在它后面（引擎停机）」的判定逻辑见 check_wall_template_mesh_set。',
        fix="改成已有的 mesh set 名，或把对应的 mesh set 定义放到这个墙模板前面",
        check=check_wall_template_mesh_set,
        filters="只看 materials 顶层图层；定义按引擎顺序归类（MATERIALS_KINDS，label 或 id 含关键字、"
        "命中第一个即定类），只查归为 wall_template 且写了 mesh_set_template 的定义；"
        "按 XML 文档顺序判断先后；增量模式照常判定、只报范围内的墙模板",
        calibration='未提供公开地图集的误报率数据，请结合目标地图复核。',
    ),
    Rule(
        id="vehicle_key_unresolved",
        title="key= 引用的载具文件不存在",
        severity=ERROR,
        evidence='检查项「key= 引用的载具文件不存在」的判定逻辑见 check_vehicle_key_unresolved。',
        fix="检查拼写与后缀（sdkfz251.vehicle.vehicle 多写了一层）",
        check=check_vehicle_key_unresolved,
        filters='适用条件见 check_vehicle_key_unresolved。',
        calibration='未提供公开地图集的误报率数据，请结合目标地图复核。',
    ),
    Rule(
        id="splat_combined_fallback",
        title="splat 层数超过 combined_alpha 的容量",
        severity=INFO,
        evidence='检查项「splat 层数超过 combined_alpha 的容量」的判定逻辑见 check_splat_combined_fallback。',
        fix="把两层材质合并，或改用不需要 alpha 的基底层",
        check=check_splat_combined_fallback,
        filters="数 materials 层声明的 alpha 地表层数（**不数磁盘文件**——早先按文件数算误报 8 张）；"
        "增量模式（scoped）整条跳过",
        calibration='未提供公开地图集的误报率数据，请结合目标地图复核。',
    ),
    Rule(
        id="splat_alpha_unused",
        title="有没人引用的 splat alpha 文件",
        severity=INFO,
        evidence='检查项「有没人引用的 splat alpha 文件」的判定逻辑见 check_splat_alpha_unused。',
        fix="确认没用后删掉；留着不影响游戏，但会让人误判地图有几层",
        check=check_splat_alpha_unused,
        filters="比对磁盘 terrain5_alpha_*.png 与 materials 层引用；被 materials 声明的豁免；"
        "增量模式（scoped）整条跳过",
        calibration='未提供公开地图集的误报率数据，请结合目标地图复核。',
    ),
]

RULES_BY_ID = {rule.id: rule for rule in RULES}


@dataclass
class RuleConfig:
    """规则的启停与严重级覆盖（规则即数据 ⇒ 可配置）。"""

    #: 规则 id → 新严重级
    severity: dict[str, str] = field(default_factory=dict)
    #: 规则 id → 是否启用
    enabled: dict[str, bool] = field(default_factory=dict)

    def apply(self, rules: Iterable[Rule]) -> list[Rule]:
        result = []
        for rule in rules:
            changes = {}
            if rule.id in self.severity:
                changes["severity"] = self.severity[rule.id]
            if rule.id in self.enabled:
                changes["status"] = "active" if self.enabled[rule.id] else "disabled"
            result.append(replace(rule, **changes) if changes else rule)
        return result


# 执行


@dataclass
class Report:
    """一张地图的校验报告。"""

    map_name: str
    map_path: Path
    findings: list[Finding] = field(default_factory=list)

    skipped: list[Rule] = field(default_factory=list)

    def of_severity(self, severity: str) -> list[Finding]:
        return [f for f in self.findings if f.severity == severity]

    @property
    def errors(self) -> list[Finding]:
        return self.of_severity(ERROR)

    @property
    def ok(self) -> bool:
        return not self.errors

    def counts(self) -> dict[str, int]:
        return {level: len(self.of_severity(level)) for level in (ERROR, WARNING, INFO)}

    def to_dict(self) -> dict:
        return {
            "map": self.map_name,
            "path": str(self.map_path),
            "counts": self.counts(),
            "findings": [
                {
                    "rule": f.rule_id,
                    "severity": f.severity,
                    "message": f.message,
                    "fix": f.fix,
                    "file": str(f.file) if f.file else None,
                    "line": f.line,
                    "element_id": f.element_id,
                    "layer": "/".join(f.layer_path) or None,
                }
                for f in self.findings
            ],
            "skipped_rules": [{"rule": r.id, "status": r.status, "note": r.note} for r in self.skipped],
        }

    def to_text(self, *, show_skipped: bool = False) -> str:
        counts = self.counts()
        lines = [
            f"# {self.map_name}  —  错误 {counts[ERROR]} / 警告 {counts[WARNING]} / "
            f"提示 {counts[INFO]}"
        ]
        for finding in self.findings:
            lines.append(str(finding))
        if show_skipped and self.skipped:
            lines.append("\n未执行的规则：")
            for rule in self.skipped:
                lines.append(f"  {rule.status:8s} {rule.id}：{rule.note}")
        return "\n".join(lines)


def check_map(
    map_dir: MapDirectory,
    *,
    resources: ResourceIndex | None = None,
    rules: Iterable[Rule] | None = None,
    config: RuleConfig | None = None,
    extra_package_roots: Iterable[str | os.PathLike[str]] = (),
    scope_ids: Iterable[str] | None = None,
    objects: ObjectsSvg | None = None,
) -> Report:
    """对一张地图跑全部规则。

    ``extra_package_roots``：额外的 ``media/packages/`` 根目录（CLI ``--packages``）。
    创意工坊的 mod 需要靠它才能看见 vanilla 的资源，否则存在性规则会整条跳过。
    """
    active = list(rules if rules is not None else RULES)
    if config is not None:
        active = config.apply(active)

    ctx = CheckContext(
        map_dir=map_dir,
        resources=resources,
        extra_package_roots=tuple(Path(r) for r in extra_package_roots),
        scope_ids=None if scope_ids is None else frozenset(scope_ids),
    )
    if objects is not None:
        # 编辑器里已经有一份**带未保存改动**的 ObjectsSvg，必须用它，
        # 否则校验的是磁盘上的旧文件，改完问题不会消失
        ctx._objects = objects
    findings: list[Finding] = []
    skipped: list[Rule] = []
    for rule in active:
        if not rule.enabled:
            skipped.append(rule)
            continue
        findings.extend(rule.run(ctx))

    findings.sort(key=lambda f: (SEVERITY_ORDER.get(f.severity, 9), f.rule_id, f.line or 0))
    return Report(
        map_name=map_dir.name, map_path=map_dir.path, findings=findings, skipped=skipped
    )
