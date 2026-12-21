"""SVG 源码的字节级索引。"""

from __future__ import annotations

from dataclasses import dataclass, field
import re

_TAG_NAME_RE = re.compile(rb"<([^\s/>]+)")
_ATTR_RE = re.compile(
    rb"\s*([^\s=/>][^\s=]*)\s*=\s*(?:\"([^\"]*)\"|'([^']*)')",
)
_WS_RE = re.compile(rb"\s*")


@dataclass(frozen=True)
class AttrSpan:
    """一个属性在源码中的位置。"""

    name: str
    #: 属性名起始（含）
    name_start: int
    #: 整个 ``name="value"`` 的结束（不含）
    end: int
    #: 引号内值的区间
    value_start: int
    value_end: int
    #: 使用的引号字符，回写时沿用
    quote: bytes
    #: 属性名前的空白（含换行/缩进）区间起点，删除属性时一并抹掉
    lead_start: int


@dataclass
class TagSpan:
    """一个元素在源码中的位置。"""

    name: str
    #: 起始标签 ``<...>`` 的字节区间
    tag_start: int
    tag_end: int
    self_closing: bool
    attrs: dict[str, AttrSpan] = field(default_factory=dict)
    #: 起始标签与结束标签之间的内容区间；自闭合标签为 ``None``
    content_start: int | None = None
    content_end: int | None = None
    #: 结束标签 ``</...>`` 的结束位置；自闭合标签等于 ``tag_end``
    element_end: int = 0

    @property
    def last_attr_end(self) -> int:
        """最后一个属性的结束位置；无属性时为标签名结束位置。"""
        if self.attrs:
            return max(a.end for a in self.attrs.values())
        return self.tag_start + 1 + len(self.name)


class ScanError(ValueError):
    """源码扫描失败（结构不合法或与 lxml 解析结果不一致）。"""


def scan_elements(raw: bytes) -> list[TagSpan]:
    """按文档顺序扫描出全部元素的字节区间。

    注释、PI、DOCTYPE、CDATA 一律跳过（它们不参与元素序列，与 lxml 的
    ``iter(tag=etree.Element)`` 结果对齐）。
    """
    spans: list[TagSpan] = []
    stack: list[TagSpan] = []
    pos = 0
    size = len(raw)

    while True:
        lt = raw.find(b"<", pos)
        if lt < 0:
            break

        if raw.startswith(b"<!--", lt):
            pos = _skip_until(raw, lt + 4, b"-->", "注释")
            continue
        if raw.startswith(b"<![CDATA[", lt):
            pos = _skip_until(raw, lt + 9, b"]]>", "CDATA")
            continue
        if raw.startswith(b"<?", lt):
            pos = _skip_until(raw, lt + 2, b"?>", "处理指令")
            continue
        if raw.startswith(b"<!", lt):
            pos = _skip_doctype(raw, lt)
            continue

        if raw.startswith(b"</", lt):
            gt = raw.find(b">", lt)
            if gt < 0:
                raise ScanError(f"结束标签未闭合，位置 {lt}")
            if not stack:
                raise ScanError(f"多余的结束标签，位置 {lt}")
            span = stack.pop()
            span.content_end = lt
            span.element_end = gt + 1
            pos = gt + 1
            continue

        span, pos = _scan_start_tag(raw, lt)
        spans.append(span)
        if span.self_closing:
            span.element_end = span.tag_end
        else:
            span.content_start = span.tag_end
            stack.append(span)

        if pos > size:
            break

    if stack:
        raise ScanError(f"有 {len(stack)} 个标签未闭合，首个为 <{stack[0].name}>")
    return spans


def _skip_until(raw: bytes, start: int, marker: bytes, what: str) -> int:
    end = raw.find(marker, start)
    if end < 0:
        raise ScanError(f"{what}未闭合，位置 {start}")
    return end + len(marker)


def _skip_doctype(raw: bytes, start: int) -> int:
    """跳过 ``<!DOCTYPE ...>``，支持内部子集 ``[ ... ]``。"""
    depth = 0
    i = start + 2
    while i < len(raw):
        ch = raw[i : i + 1]
        if ch == b"[":
            depth += 1
        elif ch == b"]":
            depth -= 1
        elif ch == b">" and depth <= 0:
            return i + 1
        i += 1
    raise ScanError(f"DOCTYPE 未闭合，位置 {start}")


def _scan_start_tag(raw: bytes, lt: int) -> tuple[TagSpan, int]:
    match = _TAG_NAME_RE.match(raw, lt)
    if not match:
        raise ScanError(f"无法解析起始标签，位置 {lt}")
    name = match.group(1).decode("utf-8")
    pos = match.end()

    attrs: dict[str, AttrSpan] = {}
    while True:
        attr = _ATTR_RE.match(raw, pos)
        if not attr:
            break
        attr_name = attr.group(1).decode("utf-8")
        if attr.group(2) is not None:
            quote = b'"'
            value_start, value_end = attr.span(2)
        else:
            quote = b"'"
            value_start, value_end = attr.span(3)
        attrs[attr_name] = AttrSpan(
            name=attr_name,
            name_start=attr.start(1),
            end=attr.end(),
            value_start=value_start,
            value_end=value_end,
            quote=quote,
            lead_start=attr.start(),
        )
        pos = attr.end()

    pos = _WS_RE.match(raw, pos).end()
    if raw.startswith(b"/>", pos):
        self_closing, tag_end = True, pos + 2
    elif raw.startswith(b">", pos):
        self_closing, tag_end = False, pos + 1
    else:
        raise ScanError(f"<{name}> 起始标签结构异常，位置 {pos}")

    return (
        TagSpan(
            name=name,
            tag_start=lt,
            tag_end=tag_end,
            self_closing=self_closing,
            attrs=attrs,
        ),
        tag_end,
    )
