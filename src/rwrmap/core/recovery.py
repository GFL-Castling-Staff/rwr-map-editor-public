"""恢复快照保存在用户数据区。快照带原始文件指纹，拒绝覆盖外部新版本。"""

from hashlib import sha256
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


def atomic_write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, prefix=".rwrmap-", delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


class Recovery:
    def __init__(self, folder, svg):
        self.svg = Path(svg).resolve()
        self._owned = None
        key = sha256(os.path.normcase(str(self.svg)).encode()).hexdigest()
        self.path = Path(folder) / (key + ".snapshot")

    def save(self, base, current):
        if current == base:
            self.clear()
            return
        data = sha256(base).digest() + current
        if read_optional(self.path) != self._owned:
            raise ValueError("其他窗口已有恢复快照，未覆盖。")
        atomic_write(self.path, data)
        self._owned = data

    def load(self):
        if not self.path.is_file():
            return None
        saved = self.path.read_bytes()
        disk = self.svg.read_bytes()
        if saved[32:] == disk:
            self._owned = saved
            return None
        if saved[:32] != sha256(disk).digest():
            raise ValueError(f"地图已由其他程序改动，不自动恢复。保留快照：{self.path}")
        if not saved[32:]:
            raise ValueError("快照内容为空")
        self._owned = saved
        return saved[32:]

    def validate_base(self, raw):
        if self._owned is None or self._owned[:32] != sha256(raw).digest():
            raise ValueError("恢复确认期间原图发生变化，已停止恢复并保留快照。")

    def clear(self):
        if self._owned is not None and read_optional(self.path) == self._owned:
            self.path.unlink(missing_ok=True)
            self._owned = None


def read_optional(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def commit_map(svg, before, current, outputs=None):
    """先校验整组，再依次原子替换，SVG 最后提交。普通写盘失败时回滚本次改动。"""
    svg = Path(svg)
    items = {}
    for name, pair in (outputs or {}).items():
        if (Path(name).name != name or not name.lower().endswith(".png") or
                any(c in name for c in "/\\:") or Path(name).is_reserved()):
            raise ValueError(f"无效地形文件名：{name}")
        path = svg.parent / name
        if path in items:
            raise ValueError("烘焙产生重名文件")
        items[path] = pair
    if before != current:
        backup = svg.with_suffix(svg.suffix + ".bak")
        items[backup] = (read_optional(backup), before)
    items[svg] = (before, current)

    def verify(path, expected):
        if path.is_symlink() or read_optional(path) != expected:
            raise ValueError(f"{path.name} 已被外部修改，已阻止覆盖")

    for path, (old, _) in items.items():
        verify(path, old)
    written = []
    try:
        for path, (old, new) in items.items():
            if old == new:
                continue
            verify(path, old)
            if new is None:
                path.unlink()
            else:
                atomic_write(path, new)
            written.append(path)
        for path, (_, new) in items.items():
            verify(path, new)
    except (ValueError, OSError) as error:
        failed = []
        for path in reversed(written):
            old, new = items[path]
            try:
                verify(path, new)
                if old is None:
                    path.unlink()
                else:
                    atomic_write(path, old)
            except (OSError, ValueError):
                failed.append(path.name)
        if failed:
            raise OSError(f"保存失败，以下文件未能回滚：{failed}") from error
        raise
