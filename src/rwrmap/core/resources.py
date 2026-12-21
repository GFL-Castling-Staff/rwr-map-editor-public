"""跨包资源查找。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Iterable, Sequence

#: map_config 的元素名 → 包内的约定子目录。查找时优先试这里，再退回全包索引。
KIND_DIRECTORIES = {
    "faction": "factions",
    "weapon": "weapons",
    "projectile": "weapons",
    "vehicle": "vehicles",
    "call": "calls",
    "carry_item": "items",
}


class ResourceIndex:
    """按包名顺序查找资源文件，索引按需构建并缓存。"""

    def __init__(self, package_dirs: Sequence[str | os.PathLike[str]] = ()) -> None:
        self.package_dirs: list[Path] = [Path(p) for p in package_dirs]
        self._indexes: dict[Path, dict[str, Path]] = {}

    # -- 构造 -------------------------------------------------------------

    @classmethod
    def from_packages_root(
        cls, root: str | os.PathLike[str], *, first: Iterable[str] = ()
    ) -> ResourceIndex:
        """把 ``media/packages/`` 下所有包收进来，``first`` 里的包名排在前面。"""
        base = Path(root)
        dirs = sorted(d for d in base.iterdir() if d.is_dir())
        priority = list(first)
        dirs.sort(key=lambda d: priority.index(d.name) if d.name in priority else len(priority))
        return cls(dirs)

    def with_priority(self, package_dir: str | os.PathLike[str]) -> ResourceIndex:
        """返回一个把指定包排到最前的新索引（共享已建好的缓存）。"""
        head = Path(package_dir)
        rest = [p for p in self.package_dirs if p != head]
        clone = ResourceIndex([head, *rest])
        clone._indexes = self._indexes
        return clone

    # -- 查找 -------------------------------------------------------------

    def index_of(self, package_dir: str | os.PathLike[str]) -> dict[str, Path]:
        """某个包的 ``文件名（小写）→ 路径`` 索引，首次调用时构建。"""
        pkg = Path(package_dir)
        cached = self._indexes.get(pkg)
        if cached is None:
            cached = {}
            if pkg.is_dir():
                for path in pkg.rglob("*"):
                    if path.is_file():
                        cached.setdefault(path.name.lower(), path)
            self._indexes[pkg] = cached
        return cached

    def resolve(
        self,
        name: str,
        *,
        kind: str | None = None,
        local_dirs: Sequence[str | os.PathLike[str]] = (),
    ) -> Path | None:
        """按 局部目录 → 各包约定子目录 → 各包全量索引 的顺序查找。"""
        for directory in local_dirs:
            candidate = Path(directory) / name
            if candidate.is_file():
                return candidate

        subdir = KIND_DIRECTORIES.get(kind or "")
        if subdir:
            for pkg in self.package_dirs:
                candidate = pkg / subdir / name
                if candidate.is_file():
                    return candidate

        lowered = name.lower()
        for pkg in self.package_dirs:
            hit = self.index_of(pkg).get(lowered)
            if hit is not None:
                return hit
        return None
