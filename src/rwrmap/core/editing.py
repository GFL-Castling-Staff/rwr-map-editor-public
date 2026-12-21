from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from rwrmap.core.commands import ChangeSet, Command
from rwrmap.core.objects_svg import ObjectsSvg
from rwrmap.core.svg_document import Checkpoint

#: 变更订阅者
Listener = Callable[[ChangeSet], None]


@dataclass
class _Entry:
    """撤销栈上的一格：命令 + 它执行前的检查点。"""

    command: Command
    before: Checkpoint
    change: ChangeSet
    #: 结构性命令（增删物件）额外记的索引快照
    index: tuple | None = None


@dataclass
class EditSession:
    """一张地图的编辑会话。"""

    objects: ObjectsSvg
    #: 已执行的命令（越靠后越新）
    _undo: list[_Entry] = field(default_factory=list, repr=False)
    #: 被撤销、可重做的命令
    _redo: list[_Entry] = field(default_factory=list, repr=False)
    _listeners: list[Listener] = field(default_factory=list, repr=False)
    #: 本次会话编辑过的物件 id（保存前只对这些做几何警告，不烦地图里原有的东西）
    _touched: set = field(default_factory=set, repr=False)

    # -- 订阅 -------------------------------------------------------------

    def subscribe(self, listener: Listener) -> Callable[[], None]:
        """订阅变更，返回取消订阅的函数。"""
        self._listeners.append(listener)

        def unsubscribe() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return unsubscribe

    def _emit(self, change: ChangeSet) -> None:
        for listener in list(self._listeners):
            listener(change)

    # -- 状态 -------------------------------------------------------------

    @property
    def dirty(self) -> bool:
        """有未保存的改动。

        判据是**文档字节是否真的变了**，不是"执行过命令"——把物件移开再移回来
        应当算干净，不该逼用户保存一个内容相同的文件。
        """
        document = self.objects.document
        if not document.is_modified:
            return False  # 没有任何改动区间，不必拼 23MB 的字节
        return document.to_bytes() != document.raw

    @property
    def touched_ids(self) -> frozenset:
        """本次会话编辑过的物件 id。"""
        return frozenset(self._touched)

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)

    @property
    def history_labels(self):
        return ([entry.command.label for entry in self._undo],
                [entry.command.label for entry in reversed(self._redo)])

    @property
    def undo_label(self) -> str | None:
        return self._undo[-1].command.label if self._undo else None

    @property
    def redo_label(self) -> str | None:
        return self._redo[-1].command.label if self._redo else None

    # -- 执行 -------------------------------------------------------------

    def execute(self, command: Command) -> ChangeSet:
        """执行一条命令并压入撤销栈。命令抛异常时状态原样回滚。"""
        before = self.objects.document.checkpoint(command.targets(self.objects))
        index = self.objects.index_snapshot() if command.structural else None
        try:
            change = command.run(self.objects)
        except Exception:
            self._rollback(before, index, None)
            raise
        self._undo.append(_Entry(command, before, change, index))
        self._redo.clear()  # 新分支产生，旧的重做链作废
        self._touched.update(change.object_ids)
        self._emit(change)
        return change

    def undo(self) -> ChangeSet | None:
        if not self._undo:
            return None
        entry = self._undo.pop()
        after = self.objects.document.checkpoint(
            self._targets_or_empty(entry.command)
        )
        after_index = self.objects.index_snapshot() if entry.command.structural else None
        self._rollback(entry.before, entry.index, entry.change)
        self._redo.append(_Entry(entry.command, after, entry.change, after_index))
        change = _invert(entry.change)
        self._emit(change)
        return change

    def redo(self) -> ChangeSet | None:
        if not self._redo:
            return None
        entry = self._redo.pop()
        before = self.objects.document.checkpoint(
            self._targets_or_empty(entry.command)
        )
        before_index = self.objects.index_snapshot() if entry.command.structural else None
        self._rollback(entry.before, entry.index, entry.change)
        self._undo.append(_Entry(entry.command, before, entry.change, before_index))
        self._emit(entry.change)
        return entry.change

    def _rollback(
        self,
        checkpoint: Checkpoint,
        index: tuple | None,
        change: ChangeSet | None = None,
    ) -> None:
        """回滚字节改动、lxml 状态、物件索引，并刷新受影响物件的几何缓存。"""
        self.objects.document.restore(checkpoint)
        if index is not None:
            self.objects.restore_index(index)
        for object_id in (change.object_ids if change else ()):
            obj = self.objects.object_by_id(object_id)
            if obj is not None:
                obj.refresh()

    def _targets_or_empty(self, command: Command):
        """取命令的目标元素；目标已被删掉时返回空表（删除命令的撤销会用到）。"""
        try:
            return command.targets(self.objects)
        except Exception:
            return []

    # -- 保存 -------------------------------------------------------------

    def save(self, path: str | Path | None = None, *, backup: bool = True) -> Path:
        """把累计改动写盘。默认先留一份 ``.bak``。"""
        document = self.objects.document
        target = Path(path) if path is not None else document.path
        if target is None:
            raise ValueError("未指定保存路径")

        data = document.to_bytes()
        if backup and target.is_file() and target.read_bytes() != data:
            shutil.copy2(target, target.with_suffix(target.suffix + ".bak"))
        from rwrmap.core.recovery import atomic_write
        atomic_write(target, data)
        return target


def _invert(change: ChangeSet) -> ChangeSet:
    """撤销时新增与删除对调。"""
    return ChangeSet(
        changed=change.changed, added=change.removed, removed=change.added
    )


__all__ = ["EditSession", "Listener"]
