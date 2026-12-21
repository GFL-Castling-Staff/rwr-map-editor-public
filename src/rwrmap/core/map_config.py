"""map_config.xml 与 init_match.xml 解析。"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from lxml import etree


@dataclass
class MapConfig:
    """map_config.xml。"""

    path: Path | None = None
    #: 根元素属性，如 min_factions / max_factions / add_neutral_last / custom_bases
    attrib: dict[str, str] = field(default_factory=dict)
    #: 标签 → 该标签全部元素的属性字典（保序）
    entries: dict[str, list[dict[str, str]]] = field(default_factory=dict)

    error_code: str | None = None
    error_message: str = ""
    error_line: int | None = None

    @property
    def exists(self) -> bool:
        return self.path is not None

    # -- 便捷访问 ---------------------------------------------------------

    @property
    def include_layers(self) -> list[str]:
        """``<include_layer name="layer1.default"/>`` 列表。"""
        return [e["name"] for e in self.entries.get("include_layer", []) if "name" in e]

    @property
    def referenced_files(self) -> dict[str, list[str]]:
        """按种类列出被引用的文件名（faction/weapon/vehicle/...）。"""
        result: dict[str, list[str]] = {}
        for tag, items in self.entries.items():
            files = [e["file"] for e in items if "file" in e]
            if files:
                result[tag] = files
        return result

    @property
    def min_factions(self) -> int | None:
        return _as_int(self.attrib.get("min_factions"))

    @property
    def max_factions(self) -> int | None:
        return _as_int(self.attrib.get("max_factions"))

    @property
    def faction_files(self) -> list[str]:
        return [e["file"] for e in self.entries.get("faction", []) if "file" in e]

    @property
    def dependencies(self) -> list[str]:
        """``<dependency package="..."/>``——本图依赖的其它包。"""
        return [e["package"] for e in self.entries.get("dependency", []) if "package" in e]


@dataclass
class MatchCommand:
    """init_match.xml 里的一条 ``<command>``。"""

    class_name: str
    attrib: dict[str, str] = field(default_factory=dict)
    #: 子元素（faction / vehicle / item ...），保序
    children: list[tuple[str, dict[str, str]]] = field(default_factory=list)

    def get(self, key: str, default: str | None = None) -> str | None:
        return self.attrib.get(key, default)

    def children_of(self, tag: str) -> list[dict[str, str]]:
        return [attrs for name, attrs in self.children if name == tag]


@dataclass
class InitMatch:
    """init_match.xml。"""

    path: Path | None = None
    commands: list[MatchCommand] = field(default_factory=list)

    @property
    def exists(self) -> bool:
        return self.path is not None

    def command(self, class_name: str) -> MatchCommand | None:
        """取第一条指定 class 的命令。"""
        for cmd in self.commands:
            if cmd.class_name == class_name:
                return cmd
        return None

    @property
    def start_game(self) -> MatchCommand | None:
        return self.command("start_game")

    @property
    def max_soldiers(self) -> int | None:
        cmd = self.start_game
        return _as_int(cmd.get("max_soldiers")) if cmd else None

    @property
    def faction_count(self) -> int:
        cmd = self.start_game
        return len(cmd.children_of("faction")) if cmd else 0


# 加载


def _parser() -> etree.XMLParser:

    return etree.XMLParser(recover=True, resolve_entities=False)


def load_map_config(path: str | os.PathLike[str]) -> MapConfig:
    """加载 map_config.xml；文件不存在时返回空对象（``exists`` 为 False）。"""
    p = Path(path)
    if not p.is_file():
        return MapConfig()
    try:
        root = etree.parse(str(p), etree.XMLParser(resolve_entities=False)).getroot()
    except etree.XMLSyntaxError as exc:
        line, column = exc.position
        return MapConfig(
            path=p, error_code="map_config_xml_invalid", error_line=line,
            error_message=f"map_config.xml 的 XML 结构损坏（第 {line} 行，第 {column} 列）："
                          f"{exc.msg}。引擎可能停机或在加载途中退出，请修复后重试。",
        )
    except OSError as exc:
        return MapConfig(path=p, error_code="map_config_unreadable",
                         error_message=f"无法读取 map_config.xml：{exc}")
    # 引擎按原始标签名找顶层元素；XML 默认命名空间不改变原始标签名。
    if root is None or root.prefix is not None or etree.QName(root).localname != "map_config":
        return MapConfig(
            path=p, error_code="map_config_root_missing",
            error_line=root.sourceline if root is not None else 1,
            error_message="map_config.xml 缺少顶层 <map_config> 元素；"
                          "放在其他元素内部也不会被引擎找到，地图加载会停止。",
        )

    entries: dict[str, list[dict[str, str]]] = {}
    for child in root:
        if not isinstance(child.tag, str):  # 注释
            continue
        entries.setdefault(child.tag, []).append(dict(child.attrib))
    return MapConfig(path=p, attrib=dict(root.attrib), entries=entries)


def load_init_match(path: str | os.PathLike[str]) -> InitMatch:
    """加载 init_match.xml；文件不存在时返回空对象。"""
    p = Path(path)
    if not p.is_file():
        return InitMatch()
    root = etree.parse(str(p), _parser()).getroot()
    if root is None:
        return InitMatch(path=p)

    commands: list[MatchCommand] = []
    for node in root.iter("command"):
        children = [
            (child.tag, dict(child.attrib))
            for child in node
            if isinstance(child.tag, str)
        ]
        commands.append(
            MatchCommand(
                class_name=node.get("class", ""),
                attrib=dict(node.attrib),
                children=children,
            )
        )
    return InitMatch(path=p, commands=commands)


def _as_int(value: str | None) -> int | None:
    try:
        return int(float(value)) if value is not None else None
    except ValueError:
        return None
