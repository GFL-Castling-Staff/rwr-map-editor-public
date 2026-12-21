"""跨包资产名索引：模板能用的 mesh / static_object，以及载具 ``key=``。"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

#: ``factions/*.resources`` 里的载具声明
_VEHICLE_KEY_RE = re.compile(r'<vehicle[^>]*\bkey\s*=\s*"([^"]+)"', re.IGNORECASE)

#: 模板能落到的资产：模型网格与静态物件定义
_MESH_DIRS = (("models", ".mesh"), ("static_objects", ".static_object"))

#: 根目录组合 → 已建好的索引
_INDEX_CACHE: dict[tuple[str, ...], "AssetIndex"] = {}


def clear_index_cache() -> None:
    """清空索引缓存（测试与"重新扫描资源"用）。"""
    _INDEX_CACHE.clear()


def normalize_vehicle_key(key: str) -> str:
    """``vehicles/humvee.vehicle`` / ``humvee`` → ``humvee.vehicle``（小写）。

    语料里三种写法都有，还有写成 ``sdkfz251.vehicle.vehicle`` 的（多写了一层后缀，
    这条是真错误，规范化时不能顺手把它"修好"，否则就漏报了）。
    """
    name = key.replace("\\", "/").rsplit("/", 1)[-1].strip().lower()
    return name if name.endswith(".vehicle") else name + ".vehicle"


@dataclass
class AssetIndex:
    """名字 → 提供它的包名。找不到就是真的不存在。"""

    #: mesh / static_object 名（小写，不含后缀）→ 包名
    meshes: dict[str, str] = field(default_factory=dict)
    #: 载具 key（小写，含 ``.vehicle``）→ 包名
    vehicle_keys: dict[str, str] = field(default_factory=dict)

    mesh_files: dict[str, Path] = field(default_factory=dict)
    #: 扫过的包根目录，报告里带上方便排查
    roots: tuple[Path, ...] = ()
    preferred_package: Path | None = None

    @classmethod
    def from_roots(cls, roots: Iterable[str | os.PathLike[str]]) -> AssetIndex:
        """扫描若干个 ``media/packages/`` 根目录下的所有包。"""
        key = tuple(str(Path(r)) for r in roots)
        cached = _INDEX_CACHE.get(key)
        if cached is not None:
            return cached
        index = cls._scan(key)
        _INDEX_CACHE[key] = index
        return index

    @classmethod
    def _scan(cls, roots: Iterable[str | os.PathLike[str]], preferred=None) -> AssetIndex:
        index = cls(roots=tuple(Path(r) for r in roots), preferred_package=preferred)
        if preferred is not None:
            index._add_package(preferred)
        for root in index.roots:
            if not root.is_dir():
                continue
            for package in sorted(p for p in root.iterdir() if p.is_dir() and p != preferred):
                index._add_package(package)
        return index

    @classmethod
    def for_map(
        cls,
        package_dir: str | os.PathLike[str] | None,
        extra_roots: Iterable[str | os.PathLike[str]] = (),
    ) -> AssetIndex:
        """按地图所在的包反推包根目录（``<包>/..``），再加上额外指定的根。"""
        roots: list[Path] = []
        if package_dir is not None:
            roots.append(Path(package_dir).parent)
        roots.extend(Path(r) for r in extra_roots)
        # 去重但保序
        seen: set[Path] = set()
        unique = [r for r in roots if not (r in seen or seen.add(r))]
        if package_dir is None:
            return cls.from_roots(unique)
        # 同一 packages 下有多个 Mod，不能由包名字母顺序决定本图的材质和网格。
        package = Path(package_dir)
        key = ("map:", str(package), *(str(r) for r in unique))
        if key not in _INDEX_CACHE:
            _INDEX_CACHE[key] = cls._scan(unique, package)
        return _INDEX_CACHE[key]

    def _add_package(self, package: Path) -> None:
        name = package.name
        for subdir, suffix in _MESH_DIRS:
            directory = package / subdir
            if not directory.is_dir():
                continue
            for item in directory.iterdir():
                if item.suffix == suffix:
                    self.meshes.setdefault(item.stem.lower(), name)
                    if suffix == ".mesh":
                        self.mesh_files.setdefault(item.stem.lower(), item)

        vehicles = package / "vehicles"
        if vehicles.is_dir():
            for item in vehicles.iterdir():
                if item.suffix == ".vehicle":
                    self.vehicle_keys.setdefault(item.name.lower(), name)

        factions = package / "factions"
        if factions.is_dir():
            for item in factions.iterdir():
                if item.suffix not in {".resources", ".xml"}:
                    continue
                try:
                    text = item.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                for key in _VEHICLE_KEY_RE.findall(text):
                    self.vehicle_keys.setdefault(normalize_vehicle_key(key), name)

    # -- 查询 -------------------------------------------------------------

    def mesh_package(self, name: str) -> str | None:
        return self.meshes.get(name.lower())

    def mesh_file(self, name: str) -> Path | None:
        """``.mesh`` 文件路径。``name`` 可带可不带 ``.mesh`` 后缀（mesh_name 带，模板名不带）。"""
        key = name.lower()
        if key.endswith(".mesh"):
            key = key[: -len(".mesh")]
        return self.mesh_files.get(key)

    def vehicle_package(self, key: str) -> str | None:
        return self.vehicle_keys.get(normalize_vehicle_key(key))

    @property
    def empty(self) -> bool:
        """没扫到任何东西——多半是包根目录给错了，这时两条规则必须整条跳过。"""
        return not self.meshes and not self.vehicle_keys

    @property
    def complete(self) -> bool:
        """索引是否足够完整到可以下"这东西不存在"的结论。"""
        return any((root / "vanilla").is_dir() for root in self.roots)
