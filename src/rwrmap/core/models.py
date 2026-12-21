from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re
import struct
import subprocess
import sys

from PIL import Image


def packages_dir(folder):
    """接受安装目录、media、packages 或某个包。"""
    path = Path(folder).expanduser()
    for p in (path / "media/packages", path / "packages", path, path.parent):
        if p.name.lower() == "packages" and p.is_dir():
            return p.resolve()
    raise ValueError("请选择游戏目录或 media/packages 目录")


def discover_roots():
    """只读发现 RWR。优先环境设置和 Steam 库，不遍历其他游戏或订阅内容。"""
    roots = []
    if os.getenv("RWR_ROOT"):
        roots.append(Path(os.environ["RWR_ROOT"]))
    steam = []
    if sys.platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
                steam.append(Path(winreg.QueryValueEx(key, "SteamPath")[0]))
        except OSError:
            pass
        programs = os.environ.get("ProgramFiles(x86)") or os.environ.get("ProgramFiles")
        if programs:
            steam.append(Path(programs) / "Steam")
    else:
        steam.append(Path.home() / ".steam/steam")
    for base in tuple(steam):
        try:
            text = (base / "steamapps/libraryfolders.vdf").read_text(encoding="utf-8")
            steam.extend(Path(p) for p in re.findall(r'"path"\s+"([^"]+)"', text))
        except (OSError, UnicodeError):
            pass
    roots.extend(s / "steamapps/common/RunningWithRifles" for s in steam)
    for root in roots:
        try:
            path = packages_dir(root)
            if (path / "vanilla/models").is_dir():
                return [path]
        except (OSError, ValueError):
            pass
    return []


def resolve_template(name, templates):
    """仅在本图内沿 base_template 合并字段，子模板覆盖父模板。"""
    result = {}
    seen = set()
    while name and name in templates and name not in seen:
        seen.add(name)
        current = templates[name]
        result = {**current, **result}
        name = current.get("base_template") or current.get("mesh_template")
    return result


@dataclass
class Part:
    data: bytes
    faces: bytes
    low: tuple
    high: tuple

    def vertex_bytes(self):
        return self.data

    def index_bytes(self):
        return self.faces

    def bounds(self):
        return self.low, self.high


def read_parts(path):
    if path.stat().st_size > 96 * 1024 * 1024:
        raise ValueError("模型缓存过大")
    raw = json.loads(path.read_bytes())
    if not isinstance(raw, list) or not 0 < len(raw) <= 256:
        raise ValueError("无效子网格")
    parts = []
    for vertices, indices in raw:
        if not vertices or not indices or len(indices) % 3 or any(
                type(i) is not int or not 0 <= i < len(vertices) for i in indices):
            raise ValueError("无效三角形")
        data = bytearray()
        for row in vertices:
            if len(row) != 8 or not all(math.isfinite(c) and abs(c) < 1e6 for c in row):
                raise ValueError("无效顶点")
            data.extend(struct.pack("<8f", *row))
        low = tuple(min(v[i] for v in vertices) for i in range(3))
        high = tuple(max(v[i] for v in vertices) for i in range(3))
        parts.append(Part(bytes(data), struct.pack(f"<{len(indices)}I", *indices), low, high))
    return parts


def cache_key(path):
    stat = path.stat()
    stamp = f"ogre142-v1|{path.resolve()}|{stat.st_size}|{stat.st_mtime_ns}"
    return hashlib.sha256(stamp.encode()).hexdigest()


def worker_command():
    if getattr(sys, "frozen", False):
        return [sys.executable, "--mesh-worker"]
    return [sys.executable, "-I", "-B", "-X", "utf8", str(Path(__file__).with_name("mesh_worker.py"))]


def atlas_bounds(size, cell="", rect=""):
    """归一化左上、右下矩形或网格列行，支持格内单轴及双轴留边。"""
    width, height = size
    if rect:
        left, top, right, bottom = map(float, rect.split())
    else:
        fields = cell.split()
        if not 4 <= len(fields) <= 6:
            raise ValueError("图集格子参数数量错误")
        x, y, cols, rows = map(int, fields[:4])
        if not (0 <= x < cols <= width and 0 <= y < rows <= height):
            raise ValueError("图集格子超出范围")
        u = float(fields[4]) if len(fields) >= 5 else 0.
        v = float(fields[5]) if len(fields) >= 6 else u
        if not (0 <= u < .5 and 0 <= v < .5):
            raise ValueError("图集留边超出范围")
        left, top = (x+u)/cols, (y+v)/rows
        right, bottom = (x+1-u)/cols, (y+1-v)/rows
    if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
        raise ValueError("图集矩形超出范围")
    a, b, c, d = round(left*width), round(top*height), round(right*width), round(bottom*height)
    if a >= c or b >= d:
        raise ValueError("图集矩形为空")
    return a, b, c, d


class MeshLibrary:
    """一个窗口一份，转换时只向子进程传当前地图需要的模型路径。"""

    def __init__(self, assets, cache):
        self.assets = assets
        self.cache = Path(cache).resolve()
        self.parts = {}
        self.errors = {}
        self.textures = {}
        folders = [assets.preferred_package / "textures"] if assets.preferred_package else []
        for directory in assets.roots:
            folders.extend(sorted(Path(directory).glob("*/textures")))
        for folder in dict.fromkeys(folders):
            if folder.is_dir():
                for file in folder.iterdir():
                    if file.suffix.lower() in {".png", ".jpg", ".jpeg", ".dds", ".tga"}:
                        self.textures.setdefault(file.name.casefold(), file)

    def prepare(self, paths):
        missing = {}
        for path in set(paths) - self.parts.keys() - self.errors.keys():
            try:
                key = cache_key(path)
                cached = self.cache / (key + ".json")
                if cached.is_file():
                    try:
                        self.parts[path] = read_parts(cached)
                        continue
                    except (ValueError, TypeError, IndexError, KeyError, OverflowError, struct.error):
                        pass
                missing[key] = path
            except OSError as error:
                self.errors[path] = str(error)
        if not missing:
            return
        jobs = "".join(json.dumps((k, str(p.resolve()))) + "\n" for k, p in missing.items())
        reports = {}
        failure = "转换器没有返回有效模型"
        try:
            self.cache.mkdir(parents=True, exist_ok=True)
            proc = subprocess.run(worker_command(), input=jobs.encode(), cwd=self.cache,
                                  capture_output=True, timeout=30,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            reports = dict(line.split(" ", 1) for line in proc.stdout.decode("utf-8", "replace").splitlines()
                           if " " in line)
            if proc.returncode:
                failure = f"转换进程退出 {proc.returncode}，请检查 OGRE 14.2.3"
        except (OSError, subprocess.TimeoutExpired) as error:
            failure = str(error)
        for key, path in missing.items():
            try:
                dest = self.cache / (key + ".json")
                if dest.is_file():
                    self.parts[path] = read_parts(dest)
                else:
                    self.errors[path] = reports.get(key, failure)
            except (OSError, ValueError, TypeError, IndexError, KeyError, OverflowError, struct.error) as error:
                self.errors[path] = str(error)

    def texture(self, name, cell="", rect=""):
        file = self.textures.get(name.casefold())
        if not file:
            return None
        with Image.open(file) as original:
            if original.width * original.height > 16777216:
                raise ValueError("纹理尺寸过大")
            if rect or cell:
                original = original.crop(atlas_bounds(original.size, cell, rect))
            original.thumbnail((1024, 1024))
            return original.convert("RGBA")
