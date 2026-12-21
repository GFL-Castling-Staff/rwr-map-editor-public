"""SvgDocument：保留原 DOM + 最小改动回写。"""

from pathlib import Path

import pytest
from lxml import etree

from rwrmap.core.svg_document import SvgDocument

FIXTURE = Path(__file__).parent / "fixtures" / "mini_objects.svg"


@pytest.fixture
def doc() -> SvgDocument:
    return SvgDocument.load(FIXTURE)


# round-trip


def test_未修改时字节完全一致(doc: SvgDocument):
    assert doc.to_bytes() == FIXTURE.read_bytes()
    assert not doc.is_modified


def test_保存到磁盘也一致(doc: SvgDocument, tmp_path: Path):
    out = tmp_path / "out.svg"
    doc.save(out)
    assert out.read_bytes() == FIXTURE.read_bytes()


def test_dom_完整保留(doc: SvgDocument):
    """注释、DOCTYPE、命名空间前缀都还在树上。"""
    assert doc.root.tag == "{http://www.w3.org/2000/svg}svg"
    assert "inkscape" in doc.root.nsmap
    assert doc.root.get("width") == "2048"
    assert doc.find_by_id("spawn_tank") is not None


def test_元素与字节区间一一对应(doc: SvgDocument):
    """扫描器与 lxml 的元素序列必须严格对齐，否则定点拼接会错位。"""
    elements = list(doc.root.iter(tag=etree.Element))
    raw = FIXTURE.read_bytes()
    for el in elements:
        span = doc.span_of(el)
        tag_bytes = raw[span.tag_start : span.tag_end]
        assert tag_bytes.startswith(b"<")
        assert tag_bytes.endswith(b">")
        local = etree.QName(el).localname.encode()
        assert local in tag_bytes.split(b" ", 1)[0].split(b"\n", 1)[0]


# 最小 diff 回写


def test_改单个属性只影响该节点(doc: SvgDocument):
    before = FIXTURE.read_bytes()
    rect = doc.find_by_id("spawn_tank")
    doc.set_attr(rect, "x", "1030")
    after = doc.to_bytes()

    assert doc.is_modified
    assert after != before
    # 长度差 = 值长度差
    assert len(after) - len(before) == len("1030") - len("1024")
    # 逐行 diff：只有一行不同
    diff = [
        (i, a, b)
        for i, (a, b) in enumerate(zip(before.splitlines(), after.splitlines()))
        if a != b
    ]
    assert len(diff) == 1
    assert diff[0][1].strip() == b'x="1024"'
    assert diff[0][2].strip() == b'x="1030"'
    # 树上也同步了
    assert doc.find_by_id("spawn_tank").get("x") == "1030"


def test_改带命名空间的属性(doc: SvgDocument):
    path = doc.find_by_id("wall_curve")
    doc.set_attr(path, "{http://www.inkscape.org/namespaces/inkscape}label", "#wall2")
    assert b'inkscape:label="#wall2"' in doc.to_bytes()
    assert b'inkscape:label="#wall"\n' not in doc.to_bytes()


def test_单引号属性原地改写不破坏引号风格(doc: SvgDocument):
    """fixture 里 desc1 用的是单引号，改写后仍应是单引号。"""
    desc = doc.find_by_id("desc1")
    doc.set_attr(desc, "id", "desc1x")
    assert b"id='desc1x'" in doc.to_bytes()


def test_新增属性沿用同节点的换行缩进(doc: SvgDocument):
    rect = doc.find_by_id("rect_plain")
    doc.set_attr(rect, "fill", "#ff0000")
    out = doc.to_bytes().decode()
    assert '\n         fill="#ff0000"' in out
    # 其余节点一字未动
    assert out.count('id="spawn_tank"') == 1
    assert SvgDocument.from_bytes(doc.to_bytes()).find_by_id("rect_plain").get(
        "fill"
    ) == "#ff0000"


def test_删除属性(doc: SvgDocument):
    rect = doc.find_by_id("rect_plain")
    doc.del_attr(rect, "height")
    out = doc.to_bytes()
    assert b'height="10"' not in out
    assert b'width="10"' in out
    assert SvgDocument.from_bytes(out).find_by_id("rect_plain").get("height") is None


def test_属性值转义(doc: SvgDocument):
    rect = doc.find_by_id("rect_plain")
    doc.set_attr(rect, "id", 'a&b<c"d')
    out = doc.to_bytes()
    assert b'id="a&amp;b&lt;c&quot;d"' in out
    assert SvgDocument.from_bytes(out).find_by_id('a&b<c"d') is not None


def test_改文本内容(doc: SvgDocument):
    title = doc.find_by_id("title1")
    doc.set_text(title, "heavy tank")
    out = doc.to_bytes()
    assert b">heavy tank</title>" in out
    assert b">tank</title>" not in out


def test_改多行desc文本(doc: SvgDocument):
    desc = doc.find_by_id("desc1")
    doc.set_text(desc, "type = vehicle;\ntag = apc;")
    out = doc.to_bytes()
    assert b"tag = apc;</desc>" in out
    assert SvgDocument.from_bytes(out).find_by_id("desc1").text.endswith("tag = apc;")


def test_有子元素时禁止改文本(doc: SvgDocument):
    with pytest.raises(ValueError):
        doc.set_text(doc.find_by_id("spawn_tank"), "x")


def test_多处修改互不干扰(doc: SvgDocument):
    doc.set_attr(doc.find_by_id("spawn_tank"), "x", "999")
    doc.set_attr(doc.find_by_id("rect_plain"), "y", "-201")
    doc.set_text(doc.find_by_id("title1"), "T")
    out = doc.to_bytes()
    reparsed = SvgDocument.from_bytes(out)
    assert reparsed.find_by_id("spawn_tank").get("x") == "999"
    assert reparsed.find_by_id("rect_plain").get("y") == "-201"
    assert reparsed.find_by_id("title1").text == "T"
    # 再往返一次仍然稳定
    assert reparsed.to_bytes() == out


def test_设置相同值不算修改(doc: SvgDocument):
    doc.set_attr(doc.find_by_id("rect_plain"), "width", "10")
    assert not doc.is_modified
    assert doc.to_bytes() == FIXTURE.read_bytes()


# 真实地图 round-trip（依赖本机游戏目录）
