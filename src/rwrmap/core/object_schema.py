from __future__ import annotations

from dataclasses import dataclass, field

#: 字段的取值形态
TEXT = "text"
CHOICE = "choice"
NUMBER = "number"
FLAG = "flag"


@dataclass(frozen=True)
class FieldSpec:
    """结构化表单里的一个字段。"""

    key: str
    label: str
    kind: str = TEXT
    #: ``desc``（写在 desc 键值里）或 ``transform``（朝向，走旋转命令）
    source: str = "desc"
    #: CHOICE 用的候选值；空表示自由输入
    choices: tuple[str, ...] = ()
    #: 界面上的提示文字
    hint: str = ""
    #: 需要跨包资源校验的字段（目前只有载具 key）
    validate: str = ""


#: 类别 → 字段清单。类别名与 :mod:`rwrmap.core.render_model` 的 ``STYLES`` 一致。
SCHEMAS: dict[str, tuple[FieldSpec, ...]] = {
    "vehicle": (
        FieldSpec("type", "类型", CHOICE, choices=("vehicle",), hint="固定为 vehicle"),
        FieldSpec(
            "key", "载具文件", TEXT, validate="vehicle",
            hint="如 humvee.vehicle；与 tag 二选一",
        ),
        FieldSpec("tag", "载具标签", TEXT, hint="如 truck / tank / jeep；与 key 二选一"),
        FieldSpec(
            "heading", "朝向（度）", NUMBER, source="transform",
            hint="0 = 南，顺时针为正",
        ),
    ),
    "base": (
        FieldSpec("name", "基地名", TEXT),
        FieldSpec("faction_index", "归属阵营", NUMBER, hint="留空 = 中立"),
        FieldSpec("capturable", "可占领", CHOICE, choices=("", "0", "1")),
    ),
    "spawnpoint": (
        FieldSpec("tag", "标签", TEXT),
        FieldSpec("heading", "朝向（度）", NUMBER, source="transform"),
    ),
    "building": (
        FieldSpec("height", "高度（米）", NUMBER),
        FieldSpec("material", "材质", TEXT),
        FieldSpec("roof_type", "屋顶类型", TEXT),
        FieldSpec("roof_elevation", "屋顶抬高", NUMBER),
        FieldSpec("heading", "朝向（度）", NUMBER, source="transform"),
    ),
    "wall": (
        FieldSpec("template", "墙模板", TEXT),
        FieldSpec("height", "高度（米）", NUMBER),
        FieldSpec("merge", "合并相邻段", CHOICE, choices=("", "0", "1")),
        FieldSpec("separator_at_start", "起点加分隔柱", FLAG),
        FieldSpec("separator_at_end", "终点加分隔柱", FLAG),
    ),
    "prop": (
        FieldSpec("template", "模板", TEXT),
        FieldSpec("offset", "偏移", TEXT),
        FieldSpec("heading", "朝向（度）", NUMBER, source="transform"),
    ),
}

#: 没有专属清单的类别退回这一套
DEFAULT_FIELDS: tuple[FieldSpec, ...] = (
    FieldSpec("template", "模板", TEXT),
    FieldSpec("heading", "朝向（度）", NUMBER, source="transform"),
)

#: 墙的隐形变体、树/箱子等沿用别的类别的清单
ALIASES = {
    "wall_invisible": "wall",
    "deck": "wall",
    "tree": "prop",
    "crate": "prop",
    "stash": "prop",
    "weapon_rack": "prop",
    "safezone": "base",
    "danger": "base",
}


def fields_for(category: str) -> tuple[FieldSpec, ...]:
    """取某个类别的字段清单。"""
    return SCHEMAS.get(ALIASES.get(category, category), DEFAULT_FIELDS)


@dataclass
class ValidationIssue:
    """一条即时提示。``level`` 取 ``error`` / ``warning`` / ``info``。"""

    field: str
    level: str
    message: str


def validate_field(spec: FieldSpec, value: str | None, assets=None) -> ValidationIssue | None:
    """字段级的即时校验。"""
    if not value or spec.validate != "vehicle" or assets is None:
        return None
    if not getattr(assets, "complete", False):
        return ValidationIssue(
            spec.key, "info", "扫不到 vanilla，无法判定该载具是否存在（用 --packages 补）"
        )
    if assets.vehicle_package(value) is None:
        return ValidationIssue(spec.key, "error", f"所有已知包里都没有 {value}")
    return ValidationIssue(
        spec.key, "info", f"来自 {assets.vehicle_package(value)} 包"
    )


__all__ = [
    "CHOICE",
    "DEFAULT_FIELDS",
    "FLAG",
    "FieldSpec",
    "NUMBER",
    "SCHEMAS",
    "TEXT",
    "ValidationIssue",
    "fields_for",
    "validate_field",
]
