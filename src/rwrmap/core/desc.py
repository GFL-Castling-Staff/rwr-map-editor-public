"""RWR 物件 ``<desc>`` 的键值语法解析。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterator


@dataclass(frozen=True)
class DescEntry:
    """desc 中的一个条目。

    :param raw: 去掉两端空白后的条目原文（不含分隔符 ``;``）
    :param key: 键名；注释条目与无 ``=`` 的裸条目为 ``None``
    :param value: 值；同上
    :param is_comment: 是否 ``#`` 注释
    :param prefix: 该条目在原文中的前导空白
    :param suffix: 该条目在原文中的尾随空白
    :param terminated: 原文中该条目后面是否有 ``;``（最后一条可能没有）
    """

    raw: str
    key: str | None
    value: str | None
    is_comment: bool
    prefix: str = ""
    suffix: str = ""
    terminated: bool = True

    def to_text(self) -> str:
        """还原该条目在 desc 原文中的片段（含空白与分隔符）。"""
        return f"{self.prefix}{self.raw}{self.suffix}" + (";" if self.terminated else "")


@dataclass
class Desc:
    """一个 ``<desc>`` 的解析结果，保序、允许重复键。"""

    entries: list[DescEntry] = field(default_factory=list)

    # -- 只读访问 ---------------------------------------------------------

    @property
    def fields(self) -> list[DescEntry]:
        """有效（非注释、有键）的条目。"""
        return [e for e in self.entries if e.key is not None and not e.is_comment]

    def keys(self) -> list[str]:
        """按出现顺序返回有效键名，重复键只留第一次出现的位置。"""
        seen: list[str] = []
        for e in self.fields:
            if e.key not in seen:
                seen.append(e.key)  # type: ignore[arg-type]
        return seen

    def get_all(self, key: str) -> list[str]:
        """返回该键的全部取值（按出现顺序）。"""
        return [e.value for e in self.fields if e.key == key]  # type: ignore[misc]

    def get(self, key: str, default: str | None = None) -> str | None:
        """取单值；重复键取**最后一个**。"""
        values = self.get_all(key)
        return values[-1] if values else default

    def __getitem__(self, key: str) -> str:
        values = self.get_all(key)
        if not values:
            raise KeyError(key)
        return values[-1]

    def __contains__(self, key: object) -> bool:
        return any(e.key == key for e in self.fields)

    def __iter__(self) -> Iterator[str]:
        return iter(self.keys())

    def __len__(self) -> int:
        return len(self.fields)

    def to_dict(self) -> dict[str, str]:
        """扁平化为 dict（重复键后者覆盖前者）。"""
        return {e.key: e.value for e in self.fields}  # type: ignore[misc]

    # -- 序列化 -----------------------------------------------------------

    def to_text(self) -> str:
        """还原 desc 全文。未经修改时与原文逐字节一致。"""
        return "".join(e.to_text() for e in self.entries)


def parse_desc(text: str | None) -> Desc:
    """解析 desc 文本。``None`` / 空串得到空 :class:`Desc`。"""
    if not text:
        return Desc()

    entries: list[DescEntry] = []
    chunks = text.split(";")
    # split 后最后一段是"最后一个 ; 之后的残留"，没有终止符
    for index, chunk in enumerate(chunks):
        terminated = index < len(chunks) - 1
        stripped = chunk.strip()
        if not stripped:
            if terminated or chunk:
                # 空条目（连续 ;; 或尾部空白）也要保留原文才能还原
                entries.append(
                    DescEntry(
                        raw="",
                        key=None,
                        value=None,
                        is_comment=False,
                        prefix=chunk,
                        suffix="",
                        terminated=terminated,
                    )
                )
            continue

        start = chunk.index(stripped)
        prefix = chunk[:start]
        suffix = chunk[start + len(stripped) :]

        if stripped.startswith("#"):
            entries.append(
                DescEntry(
                    raw=stripped,
                    key=None,
                    value=None,
                    is_comment=True,
                    prefix=prefix,
                    suffix=suffix,
                    terminated=terminated,
                )
            )
            continue

        key: str | None = None
        value: str | None = None
        if "=" in stripped:
            head, _, tail = stripped.partition("=")
            key = head.strip()
            value = tail.strip()
            if not key:  # 形如 "= x" 的畸形条目，当裸条目处理
                key = value = None

        entries.append(
            DescEntry(
                raw=stripped,
                key=key,
                value=value,
                is_comment=False,
                prefix=prefix,
                suffix=suffix,
                terminated=terminated,
            )
        )

    return Desc(entries)
