"""SvgDocument —— 保留原 DOM、最小改动回写的 SVG 文档。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from lxml import etree

from rwrmap.core.svg_source import ScanError, TagSpan, scan_elements


@dataclass(frozen=True, order=True)
class _Edit:
    """一次待应用的字节区间替换。

    ``order`` 保证同一位置的多次**插入**按提交顺序排列——插入的区间是零长度的
    ``[p, p)``，光靠 (start, end) 排不出先后。
    """

    start: int
    end: int
    replacement: bytes
    order: int = 0


@dataclass
class Checkpoint:
    """一次编辑前的状态快照，用于精确回滚（见 :meth:`SvgDocument.checkpoint`）。"""

    edits: dict[object, "_Edit"]
    elements: dict[int, tuple[dict, str | None, "etree._Element | None", int]]
    synthetic: set[int]
    inserted: dict[int, object]


def _index_of(element: etree._Element) -> int:
    parent = element.getparent()
    return parent.index(element) if parent is not None else 0


class SvgDocument:
    """一份 objects.svg（或任意 SVG）的可编辑视图。"""

    def __init__(self, raw: bytes, path: Path | None = None) -> None:
        self._raw = raw
        self.path = path

        parser = etree.XMLParser(
            remove_blank_text=False,
            remove_comments=False,
            resolve_entities=False,
            huge_tree=True,
        )
        self._tree = etree.fromstring(raw, parser).getroottree()

        # 必须持有全部元素代理的强引用：lxml 的代理对象会被回收再重建，
        # 一旦回收，id() 就不再稳定，字节区间映射会串位。
        self._elements: list[etree._Element] = list(
            self._tree.getroot().iter(tag=etree.Element)
        )
        spans = scan_elements(raw)
        if len(spans) != len(self._elements):
            raise ScanError(
                f"字节扫描得到 {len(spans)} 个元素，lxml 得到 {len(self._elements)} 个，"
                "无法建立映射（文件可能含实体引用或非常规结构）"
            )
        self._spans: dict[int, TagSpan] = {
            id(el): span for el, span in zip(self._elements, spans)
        }
        #: 逻辑键 → 改动。**键不能只用 (start, end)**：同一位置的多次插入

        self._edits: dict[object, _Edit] = {}
        self._edit_seq = 0
        #: 由 insert_after 造出来、在原始字节里不存在的元素
        self._synthetic: set[int] = set()
        #: 合成元素 → 它所属的插入改动键
        self._inserted_spans: dict[int, object] = {}
        #: 合成元素（含子孙）→ 它所属的**顶层**插入元素。改合成元素的属性/文本时，
        #: 靠它找到那段插入、整体重写（新元素在原始字节里没有 span，改不了单个属性）
        self._synthetic_owner: dict[int, etree._Element] = {}
        self._line_starts: list[int] | None = None
        self._prefix_to_uri: dict[str, str] = dict(self._tree.getroot().nsmap or {})

    # -- 构造 -------------------------------------------------------------

    @classmethod
    def from_bytes(cls, raw: bytes) -> SvgDocument:
        return cls(raw)

    @classmethod
    def load(cls, path: str | os.PathLike[str]) -> SvgDocument:
        p = Path(path)
        return cls(p.read_bytes(), path=p)

    # -- 只读访问 ---------------------------------------------------------

    @property
    def tree(self) -> etree._ElementTree:
        return self._tree

    @property
    def root(self) -> etree._Element:
        return self._tree.getroot()

    @property
    def raw(self) -> bytes:
        """原始字节。"""
        return self._raw

    @property
    def is_modified(self) -> bool:
        return bool(self._edits)

    def elements(self) -> list[etree._Element]:
        """按文档顺序的全部元素。"""
        return list(self._elements)

    def span_of(self, element: etree._Element) -> TagSpan:
        """取元素的源码字节区间。"""
        span = self._spans.get(id(element))
        if span is None:
            raise KeyError("该元素不属于本文档（或是解析后新建的节点）")
        return span

    def line_of(self, element: etree._Element) -> int:
        """元素起始标签所在的行号（1 起）。校验报告要"文件+行号"。"""
        import bisect

        if self._line_starts is None:
            starts = [0]
            pos = self._raw.find(b"\n")
            while pos >= 0:
                starts.append(pos + 1)
                pos = self._raw.find(b"\n", pos + 1)
            self._line_starts = starts
        return bisect.bisect_right(self._line_starts, self.span_of(element).tag_start)

    def find_by_id(self, element_id: str) -> etree._Element | None:
        for el in self._elements:
            if el.get("id") == element_id:
                return el
        return None

    # -- 编辑 -------------------------------------------------------------

    def set_attr(self, element: etree._Element, name: str, value: str) -> None:
        """设置属性；已存在则原地改值（沿用原引号风格），否则追加。

        值相同则不产生任何改动，``is_modified`` 保持 False。
        """
        if element.get(name) == value:
            return
        if id(element) in self._synthetic:
            # 新插入的元素：改 lxml 属性后整体重写那段插入文本
            element.set(name, value)
            self._rewrite_inserted(element)
            return
        span = self.span_of(element)
        raw_name = self._raw_attr_name(name)
        attr = span.attrs.get(raw_name)
        if attr is not None:
            quote = attr.quote
            self._add_edit(
                attr.value_start,
                attr.value_end,
                _escape_attr(value, quote).encode("utf-8"),
            )
        else:
            # 原文里没有这个属性 ⇒ 追加。键带上元素与属性名，这样"先加后改"
            # 会替换同一条改动，而不是再追加一个同名属性
            insert_at = span.last_attr_end
            text = f'{self._attr_separator(span)}{raw_name}="{_escape_attr(value)}"'
            self._add_edit(
                insert_at, insert_at, text.encode("utf-8"),
                key=("attr", id(element), raw_name),
            )
        element.set(name, value)

    def del_attr(self, element: etree._Element, name: str) -> None:
        """删除属性，连同其前导空白一并抹掉。"""
        if element.get(name) is None:
            return
        if id(element) in self._synthetic:
            del element.attrib[name]
            self._rewrite_inserted(element)
            return
        span = self.span_of(element)
        raw_name = self._raw_attr_name(name)
        attr = span.attrs.get(raw_name)
        if attr is not None:
            self._add_edit(attr.lead_start, attr.end, b"")
        else:
            # 原文里没有、是我们自己加进去的：撤掉那条插入即可
            self._edits.pop(("attr", id(element), raw_name), None)
        del element.attrib[name]

    def set_text(self, element: etree._Element, text: str) -> None:
        """替换元素的文本内容（仅限没有子元素的节点，如 desc / title）。"""
        if len(element):
            raise ValueError("含子元素的节点不支持整体替换文本")
        if id(element) in self._synthetic:
            if element.text == text:
                return
            element.text = text
            self._rewrite_inserted(element)
            return
        span = self.span_of(element)
        if span.self_closing or span.content_start is None or span.content_end is None:
            raise ValueError("自闭合元素没有文本内容区间")
        if element.text == text:
            return
        self._add_edit(span.content_start, span.content_end, _escape_text(text).encode("utf-8"))
        element.text = text


    def insert_after(self, reference: etree._Element, xml_text: str) -> etree._Element:
        """在 ``reference`` 元素之后插入一段 XML，返回新元素。"""
        span = self.span_of(reference)
        # 用**文档自己的命名空间表**来解析片段：不带 SVG 默认命名空间的话，
        # 解析出的 <rect>/<desc> 落在空命名空间、构不成物件；不带 inkscape 前缀的话

        declarations = " ".join(
            (f'xmlns="{uri}"' if prefix is None else f'xmlns:{prefix}="{uri}"')
            for prefix, uri in self._prefix_to_uri.items()
        )
        fragment = etree.fromstring(f"<wrap {declarations}>{xml_text}</wrap>")
        if len(fragment) != 1:
            raise ValueError("一次只能插入一个元素")
        new_element = fragment[0]

        parent = reference.getparent()
        if parent is None:
            raise ValueError("根元素后面不能插入")
        parent.insert(parent.index(reference) + 1, new_element)

        key = self._add_edit(
            span.element_end,
            span.element_end,
            xml_text.encode("utf-8"),
            key=("elem", self._edit_seq + 1),
        )
        # 新元素及其子孙没有原始字节区间——它们整体活在这一次插入里，

        for element in new_element.iter(tag=etree.Element):
            self._elements.append(element)
            self._synthetic.add(id(element))
            self._synthetic_owner[id(element)] = new_element
        self._inserted_spans[id(new_element)] = key
        return new_element

    def append_child(self, parent: etree._Element, xml_text: str) -> etree._Element:
        """向图层末尾追加，原节点保持字节不变；合成图层只重写自己的插入段。"""
        declarations = " ".join(
            (f'xmlns="{uri}"' if prefix is None else f'xmlns:{prefix}="{uri}"')
            for prefix, uri in self._prefix_to_uri.items()
        )
        wrapper = etree.fromstring(f"<wrap {declarations}>{xml_text}</wrap>")
        if len(wrapper) != 1:
            raise ValueError("一次只能追加一个元素")
        element = wrapper[0]
        synthetic_parent = id(parent) in self._synthetic
        span = None if synthetic_parent else self.span_of(parent)
        parent.append(element)
        if synthetic_parent:
            owner = self._synthetic_owner[id(parent)]
        else:
            if span.self_closing:
                # 原开标签只去掉斜线；所有子节点在原标签末尾、闭标签之前插入。
                self._add_edit(span.tag_end - 2, span.tag_end - 1, b"")
                position = span.tag_end
                closing_key = ("closing", id(parent))
                self._edits[closing_key] = _Edit(position, position,
                                               f"</{span.name}>".encode("utf-8"), 2**60)
            else:
                position = span.content_end
            key = self._add_edit(position, position, xml_text.encode("utf-8"),
                                 key=("elem", self._edit_seq + 1))
            self._inserted_spans[id(element)] = key
            owner = element
        for child in element.iter(tag=etree.Element):
            self._elements.append(child)
            self._synthetic.add(id(child))
            self._synthetic_owner[id(child)] = owner
        if synthetic_parent:
            self._rewrite_inserted(parent)
        return element

    def _rewrite_inserted(self, element: etree._Element) -> None:
        """改了某个合成元素（属性/文本）后，重写它所属的整段插入文本。

        新元素在原始字节里没有 span，改单个属性无从下手；但它整体活在一次插入里，
        重新序列化顶层元素、替换那次插入的字节即可（diff 仍是"改了这一个新节点"）。
        """
        top = self._synthetic_owner.get(id(element))
        key = self._inserted_spans.get(id(top)) if top is not None else None
        if key is None or key not in self._edits:
            raise KeyError("合成元素找不到所属的插入改动")
        old = self._edits[key]
        # 保留原插入的前导空白（换行+缩进），只重写元素本身，diff 才干净
        old_text = old.replacement.decode("utf-8")
        cut = old_text.find("<")
        prefix = old_text[:cut] if cut > 0 else ""
        self._edits[key] = _Edit(
            old.start,
            old.end,
            (prefix + self._render_inserted(top)).encode("utf-8"),
            old.order,
        )

    def _render_inserted(self, element: etree._Element) -> str:
        """序列化一个插入元素为干净片段：去掉冗余的 xmlns 声明（祖先已声明、在作用域内）。"""
        import re

        text = etree.tostring(element, encoding="unicode")
        return re.sub(
            r'\s+xmlns(?::([\w-]+))?="([^"]*)"',
            lambda match: "" if self._prefix_to_uri.get(match[1]) == match[2] else match[0],
            text,
        )

    def has_span(self, element: etree._Element) -> bool:
        """元素在原始字节里有没有位置。合成元素（insert_after 造的）没有。"""
        return id(element) in self._spans

    def indent_like(self, element: etree._Element) -> str:
        """返回"换行 + 与该元素同级的缩进"，给插入新元素时对齐用。"""
        span = self.span_of(element)
        start = self._whitespace_start(span.tag_start)
        lead = self._raw[start : span.tag_start].decode("utf-8", "replace")
        return chr(10) + lead.rsplit(chr(10), 1)[-1]

    def remove_element(self, element: etree._Element) -> None:
        """删除元素。连同它前面的空白一起抹掉，避免留下空行。"""
        nested_owner = None
        if id(element) in self._synthetic:
            key = self._inserted_spans.pop(id(element), None)
            if key is not None:
                self._edits.pop(key, None)
            else:
                nested_owner = self._synthetic_owner.get(id(element))
        else:
            span = self.span_of(element)
            start = self._whitespace_start(span.tag_start)
            self._add_edit(start, span.element_end, b"")
        parent = element.getparent()
        if parent is not None:
            parent.remove(element)
        if nested_owner is not None:
            self._rewrite_inserted(nested_owner)

    def _whitespace_start(self, position: int) -> int:
        """往回吃掉该位置之前的空白（含换行），让删除不留空行。"""
        cursor = position
        while cursor > 0 and self._raw[cursor - 1 : cursor].isspace():
            cursor -= 1
        return cursor

    # -- 检查点（撤销/重做的底座） ---------------------------------------

    def checkpoint(self, elements: Iterable[etree._Element] = ()) -> Checkpoint:
        """记下当前的改动集与若干元素的 lxml 状态。"""
        # 合成子树的新增/删除也要记录DOM位置，否则撤销字节后重做会留下幽灵节点。
        targets = {id(el): el for el in elements}
        targets.update({id(el): el for el in self._elements if id(el) in self._synthetic})
        return Checkpoint(
            edits=dict(self._edits),
            elements={
                id(el): (dict(el.attrib), el.text, el.getparent(), _index_of(el))
                for el in targets.values()
            },
            synthetic=set(self._synthetic),
            inserted=dict(self._inserted_spans),
        )

    def restore(self, checkpoint: Checkpoint) -> None:
        """回到检查点的状态。"""
        for element in self._elements:
            if id(element) in self._synthetic - checkpoint.synthetic:
                parent = element.getparent()
                if parent is not None:
                    parent.remove(element)
        self._edits = dict(checkpoint.edits)
        self._synthetic = set(checkpoint.synthetic)
        self._inserted_spans = dict(checkpoint.inserted)
        for element in self._elements:
            state = checkpoint.elements.get(id(element))
            if state is None:
                continue
            attrib, text, parent, index = state
            element.attrib.clear()
            element.attrib.update(attrib)
            element.text = text
            if parent is None and element.getparent() is not None:
                element.getparent().remove(element)
            if parent is not None and element.getparent() is None:
                parent.insert(min(index, len(parent)), element)

    # -- 输出 -------------------------------------------------------------

    def to_bytes(self) -> bytes:
        """套用全部改动后的完整字节。未改动时与原文件逐字节一致。"""
        if not self._edits:
            return self._raw
        edits = sorted(
            self._edits.values(), key=lambda e: (e.start, e.end, e.order)
        )
        out = bytearray()
        cursor = 0
        for edit in edits:
            if edit.start < cursor:
                raise ValueError("改动区间重叠，无法拼接")
            out += self._raw[cursor : edit.start]
            out += edit.replacement
            cursor = edit.end
        out += self._raw[cursor:]
        return bytes(out)

    def save(self, path: str | os.PathLike[str] | None = None) -> Path:
        target = Path(path) if path is not None else self.path
        if target is None:
            raise ValueError("未指定保存路径")
        target.write_bytes(self.to_bytes())
        return target

    # -- 内部 -------------------------------------------------------------

    def _add_edit(
        self, start: int, end: int, replacement: bytes, key: object = None
    ) -> object:
        """登记一次改动。

        ``key`` 不给时按 ``(start, end)`` 归并——同一个区间改两次，后一次覆盖前一次，
        这对"替换"是对的。**插入必须自带唯一键**，否则同位置的多次插入会互相覆盖。
        """
        self._edit_seq += 1
        edit_key = (start, end) if key is None else key
        self._edits[edit_key] = _Edit(start, end, replacement, self._edit_seq)
        return edit_key

    def _raw_attr_name(self, name: str) -> str:
        """把 lxml 的 ``{uri}local`` 还原成源码里的 ``prefix:local``。"""
        if not name.startswith("{"):
            return name
        uri, _, local = name[1:].partition("}")
        for prefix, ns in self._prefix_to_uri.items():
            if ns == uri and prefix:
                return f"{prefix}:{local}"
        if uri == "http://www.w3.org/XML/1998/namespace":
            return f"xml:{local}"
        raise ValueError(f"命名空间 {uri} 在文档里没有前缀，暂不支持新增该属性")

    def _attr_separator(self, span: TagSpan) -> str:
        """新增属性时沿用同一标签内已有属性的换行缩进风格。"""
        if not span.attrs:
            return " "
        first = min(span.attrs.values(), key=lambda a: a.lead_start)
        lead = self._raw[first.lead_start : first.name_start].decode("utf-8")
        return lead if "\n" in lead else " "


def _escape_attr(value: str, quote: bytes = b'"') -> str:
    out = value.replace("&", "&amp;").replace("<", "&lt;")
    return out.replace('"', "&quot;") if quote == b'"' else out.replace("'", "&apos;")


def _escape_text(value: str) -> str:
    return value.replace("&", "&amp;").replace("<", "&lt;")
