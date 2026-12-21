import difflib
from pathlib import Path

import pytest

from rwrmap.core.commands import (
    ChangeSet,
    CommandError,
    InsertObject,
    MoveObject,
    RemoveDescEntry,
    RemoveObject,
    RotateObject,
    SetDescEntry,
)
from rwrmap.core.editing import EditSession
from rwrmap.core.objects_svg import ObjectsSvg

# desc 的三种形态都放进来：键值、无值标志、自由文本注记、以及 # 注释条目
SVG = """<?xml version="1.0" encoding="UTF-8" standalone="no"?>
<svg
   xmlns="http://www.w3.org/2000/svg"
   xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"
   width="2048"
   height="2048"
   id="root">
  <g
     inkscape:groupmode="layer"
     inkscape:label="layer1"
     id="layer-1">
    <rect
       width="7"
       height="7"
       x="1000.0000"
       y="1000.0000"
       id="spawn_truck"
       transform="matrix(1,0,0,1,0,0)"><desc
   id="d1">type = vehicle;
tag = truck;
no_collision_side1;
# 这是注释，不许动
rock</desc></rect>
    <rect
       width="8"
       height="8"
       x="500"
       y="600"
       id="house_a"><desc
   id="d2">template = bush5;</desc></rect>
    <path
       d="M 100,100 L 200,100"
       id="wall_a"><desc
   id="d3">wall = fence;</desc></path>
  </g>
</svg>
"""


@pytest.fixture
def svg_path(tmp_path: Path) -> Path:
    path = tmp_path / "objects.svg"
    path.write_text(SVG, encoding="utf-8")
    return path


@pytest.fixture
def session(svg_path: Path) -> EditSession:
    return EditSession(objects=ObjectsSvg.load(svg_path))


def _changed_lines(before: bytes, after: bytes) -> list[str]:
    diff = difflib.unified_diff(
        before.decode("utf-8").splitlines(),
        after.decode("utf-8").splitlines(),
        lineterm="",
        n=0,
    )
    return [line for line in diff if line[:1] in "+-" and line[:3] not in ("+++", "---")]


def test_移动载具后diff只碰该节点(session: EditSession, svg_path: Path):
    original = svg_path.read_bytes()
    session.execute(MoveObject("spawn_truck", dx_m=10.0, dy_m=-4.0))
    after = session.objects.document.to_bytes()

    lines = _changed_lines(original, after)
    assert len(lines) == 4, lines  # x 与 y 各一增一删
    assert all(("x=" in line or "y=" in line) for line in lines), lines


def test_移动按世界米换算(session: EditSession):
    obj = session.objects.object_by_id("spawn_truck")
    before = obj.world_center
    session.execute(MoveObject("spawn_truck", dx_m=10.0, dy_m=-4.0))
    after = session.objects.object_by_id("spawn_truck").world_center
    assert after[0] == pytest.approx(before[0] + 10.0)
    assert after[1] == pytest.approx(before[1] - 4.0)


def test_移动整条墙平移所有节点(session: EditSession):

    session.execute(MoveObject("wall_a", dx_m=1, dy_m=1))
    assert session.objects.object_by_id("wall_a").element.get("d") == (
        "M 102,102 L 202,102"
    )
    session.undo()
    assert session.objects.object_by_id("wall_a").element.get("d") == (
        "M 100,100 L 200,100"
    )


def test_撤销全部后等于原文件(session: EditSession, svg_path: Path):

    original = svg_path.read_bytes()
    session.execute(MoveObject("spawn_truck", dx_m=3, dy_m=3))
    session.execute(RotateObject("spawn_truck", 90))
    session.execute(SetDescEntry("spawn_truck", "tag", "tank"))
    assert session.objects.document.to_bytes() != original

    while session.can_undo:
        session.undo()
    assert session.objects.document.to_bytes() == original
    assert not session.dirty


def test_一百步撤销重做后仍逐字节一致(session: EditSession, svg_path: Path):
    original = svg_path.read_bytes()
    for step in range(100):
        session.execute(MoveObject("spawn_truck", dx_m=1, dy_m=1))
        assert step >= 0
    edited = session.objects.document.to_bytes()

    for _ in range(100):
        session.undo()
    assert session.objects.document.to_bytes() == original

    for _ in range(100):
        session.redo()
    assert session.objects.document.to_bytes() == edited


def test_重做链在新命令后作废(session: EditSession):
    session.execute(MoveObject("spawn_truck", dx_m=1, dy_m=0))
    session.undo()
    assert session.can_redo
    session.execute(MoveObject("spawn_truck", dx_m=0, dy_m=1))
    assert not session.can_redo


def test_撤销标签给菜单用(session: EditSession):
    assert session.undo_label is None
    session.execute(RotateObject("spawn_truck", 45))
    assert session.undo_label == "旋转物件"
    session.undo()
    assert session.redo_label == "旋转物件"


def test_移开再移回仍算脏但撤销后干净(session: EditSession):
    """脏标记看字节，而"移回去"拿不回原字节。

    原文是 ``x="1000.0000"``，移开再移回写出来是 ``x="1000"``——**语义相同、
    字节不同**。这正是撤销必须走检查点回滚、不能靠"把值设回去"的原因。
    """
    session.execute(MoveObject("spawn_truck", dx_m=5, dy_m=0))
    assert session.dirty
    session.execute(MoveObject("spawn_truck", dx_m=-5, dy_m=0))
    assert session.dirty
    assert session.objects.object_by_id("spawn_truck").world_center[0] == pytest.approx(
        501.75
    )

    while session.can_undo:
        session.undo()
    assert not session.dirty


# ※ desc 三种形态


def _desc_text(session: EditSession, object_id: str) -> str:
    from rwrmap.core.objects_svg import SVG_NS

    element = session.objects.object_by_id(object_id).element
    return element.find(f"{{{SVG_NS}}}desc").text


def test_改键值条目(session: EditSession):
    session.execute(SetDescEntry("spawn_truck", "tag", "tank"))
    assert session.objects.object_by_id("spawn_truck").desc["tag"] == "tank"
    assert "tag = tank" in _desc_text(session, "spawn_truck")


def test_新增无值标志(session: EditSession):

    session.execute(SetDescEntry("house_a", "no_collision_side2"))
    text = _desc_text(session, "house_a")
    assert "no_collision_side2" in text
    assert "template = bush5" in text


def test_重复设置同一个标志不会追加两次(session: EditSession):
    """按键名匹配会漏掉无值标志，导致同一个标志越加越多。"""
    session.execute(SetDescEntry("spawn_truck", "no_collision_side1"))
    text = _desc_text(session, "spawn_truck")
    assert text.count("no_collision_side1") == 1


def test_注释与自由文本原样保留(session: EditSession):
    """改一个键不该动到 ``# 注释`` 与裸文本 ``rock``。"""
    session.execute(SetDescEntry("spawn_truck", "tag", "jeep"))
    text = _desc_text(session, "spawn_truck")
    assert "# 这是注释，不许动" in text
    assert text.rstrip().endswith("rock")
    assert "no_collision_side1" in text


def test_删除条目(session: EditSession):
    session.execute(RemoveDescEntry("spawn_truck", "tag"))
    assert "tag" not in session.objects.object_by_id("spawn_truck").desc
    # 其它形态一个都不能少
    text = _desc_text(session, "spawn_truck")
    assert "no_collision_side1" in text and "# 这是注释，不许动" in text


def test_删不存在的键要报错(session: EditSession):
    with pytest.raises(CommandError):
        session.execute(RemoveDescEntry("spawn_truck", "不存在"))
    assert not session.can_undo  # 失败的命令不该进栈


# 元素增删


NEW_RECT = (
    '<rect width="6" height="6" x="700" y="700" id="new_crate">'
    "<desc>type = crate;</desc></rect>"
)


def test_插入新物件的diff只含新节点(session: EditSession, svg_path: Path):
    original = svg_path.read_bytes()
    session.execute(InsertObject("house_a", NEW_RECT, "new_crate"))
    lines = _changed_lines(original, session.objects.document.to_bytes())
    assert all(line.startswith("+") for line in lines), lines
    assert session.objects.object_by_id("new_crate") is not None


def test_插入后撤销回到原文件(session: EditSession, svg_path: Path):
    original = svg_path.read_bytes()
    session.execute(InsertObject("house_a", NEW_RECT, "new_crate"))
    session.undo()
    assert session.objects.document.to_bytes() == original


def test_删除物件(session: EditSession):
    session.execute(RemoveObject("house_a"))
    assert session.objects.object_by_id("house_a") is None
    assert b'id="house_a"' not in session.objects.document.to_bytes()


def test_删除后撤销回到原文件(session: EditSession, svg_path: Path):
    original = svg_path.read_bytes()
    session.execute(RemoveObject("house_a"))
    session.undo()
    assert session.objects.document.to_bytes() == original
    assert session.objects.object_by_id("house_a") is not None


def test_插入声明的id对不上要报错(session: EditSession):
    with pytest.raises(CommandError, match="不符"):
        session.execute(InsertObject("house_a", NEW_RECT, "别的名字"))


# ※3D：变更通知


def test_命令提交后派发事件(session: EditSession):

    seen: list[ChangeSet] = []
    session.subscribe(seen.append)

    session.execute(MoveObject("spawn_truck", dx_m=1, dy_m=1))
    assert seen[-1].changed == ("spawn_truck",)

    session.execute(RemoveObject("house_a"))
    assert seen[-1].removed == ("house_a",)

    session.execute(InsertObject("spawn_truck", NEW_RECT, "new_crate"))
    assert seen[-1].added == ("new_crate",)


def test_撤销时新增与删除对调(session: EditSession):
    seen: list[ChangeSet] = []
    session.subscribe(seen.append)
    session.execute(RemoveObject("house_a"))
    session.undo()
    assert seen[-1].added == ("house_a",) and seen[-1].removed == ()


def test_可以取消订阅(session: EditSession):
    seen: list[ChangeSet] = []
    unsubscribe = session.subscribe(seen.append)
    session.execute(MoveObject("spawn_truck", dx_m=1, dy_m=0))
    unsubscribe()
    session.execute(MoveObject("spawn_truck", dx_m=1, dy_m=0))
    assert len(seen) == 1


# 保存


def test_保存写盘并留备份(session: EditSession, svg_path: Path):
    original = svg_path.read_bytes()
    session.execute(MoveObject("spawn_truck", dx_m=2, dy_m=2))
    session.save()

    backup = svg_path.with_suffix(".svg.bak")
    assert backup.is_file() and backup.read_bytes() == original
    assert svg_path.read_bytes() == session.objects.document.to_bytes()
    assert svg_path.read_bytes() != original


def test_内容没变时不留备份(session: EditSession, svg_path: Path):
    session.save()
    assert not svg_path.with_suffix(".svg.bak").exists()


def test_保存后仍可继续撤销(session: EditSession, svg_path: Path):
    original = svg_path.read_bytes()
    session.execute(MoveObject("spawn_truck", dx_m=2, dy_m=2))
    session.save()
    session.undo()
    session.save()
    assert svg_path.read_bytes() == original


# 回归守卫：同一位置的多次改动不能互相覆盖


def test_连续插入多个物件都要落盘(session: EditSession):
    """走过的弯路：改动集用 (start, end) 当键，同一位置的 6 次插入互相覆盖，
    导致序列化结果只保留最后一个物件。"""
    for index in range(6):
        session.execute(
            InsertObject(
                "house_a",
                f'<rect x="{700 + index}" y="700" width="4" height="4" '
                f'id="crate_{index}"><desc>type = crate;</desc></rect>',
                f"crate_{index}",
            )
        )
    out = session.objects.document.to_bytes()
    for index in range(6):
        assert f'id="crate_{index}"'.encode() in out, index
    assert len(session.objects.document.to_bytes().split(b"crate_")) == 7


def test_连续插入后逐个撤销(session: EditSession, svg_path: Path):
    original = svg_path.read_bytes()
    for index in range(3):
        session.execute(
            InsertObject(
                "house_a",
                f'<rect x="700" y="{700 + index}" width="4" height="4" '
                f'id="c{index}"><desc>type = crate;</desc></rect>',
                f"c{index}",
            )
        )
    while session.can_undo:
        session.undo()
    assert session.objects.document.to_bytes() == original


def test_同一元素补两个新属性都要留下(session: EditSession):
    """属性追加也共用同一个插入位置，键不区分就会丢一个。"""
    document = session.objects.document
    element = session.objects.object_by_id("house_a").element
    document.set_attr(element, "transform", "matrix(1,0,0,1,0,0)")
    document.set_attr(
        element, "{http://www.inkscape.org/namespaces/inkscape}label", "#mesh"
    )
    out = document.to_bytes()
    assert b'transform="matrix(1,0,0,1,0,0)"' in out
    assert b'inkscape:label="#mesh"' in out


def test_先加后改同一个属性不会变成两个(session: EditSession):
    document = session.objects.document
    element = session.objects.object_by_id("house_a").element
    document.set_attr(element, "transform", "matrix(1,0,0,1,0,0)")
    document.set_attr(element, "transform", "matrix(0,1,-1,0,0,0)")
    out = document.to_bytes().decode("utf-8")
    assert out.count('transform=') == 2  # 原有的 spawn_truck 一个 + 这个一个
    assert "matrix(0,1,-1,0,0,0)" in out and "matrix(1,0,0,1,0,0)" in out


def test_撤销后几何缓存也要回去(session: EditSession):
    """字节回去了不够——``MapObject.geometry`` 是缓存，不刷新的话读坐标还是旧值。"""
    before = session.objects.object_by_id("spawn_truck").world_center
    session.execute(MoveObject("spawn_truck", dx_m=10, dy_m=10))
    assert session.objects.object_by_id("spawn_truck").world_center != before
    session.undo()
    assert session.objects.object_by_id("spawn_truck").world_center == pytest.approx(before)
    session.redo()
    assert session.objects.object_by_id("spawn_truck").world_center == pytest.approx(
        (before[0] + 10, before[1] + 10)
    )


def test_图层带变换时旋转不会让物件飞走(tmp_path: Path):

    path = tmp_path / "objects.svg"
    path.write_text(
        '<?xml version="1.0" encoding="UTF-8" standalone="no"?>\n'
        '<svg xmlns="http://www.w3.org/2000/svg"'
        ' xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"'
        ' width="2048" height="2048" id="s">'
        '<g inkscape:groupmode="layer" inkscape:label="layer1" id="g1"'
        ' transform="translate(600,400)">'
        '<rect x="100" y="100" width="20" height="20" id="v">'
        "<desc>type = vehicle;</desc></rect>"
        "</g></svg>\n",
        encoding="utf-8",
    )
    session = EditSession(objects=ObjectsSvg.load(path))
    before = session.objects.object_by_id("v").world_center

    for angle in (0, 45, 90, 180, 270):
        session.execute(RotateObject("v", angle))
        after = session.objects.object_by_id("v").world_center
        assert after == pytest.approx(before, abs=0.01), f"{angle}° 时物件跑了：{after}"


def test_图层带旋转时朝向仍是绝对值(tmp_path: Path):
    """图层自己转过 90°，物件设成 30° 就该真的是 30°，不是 120°。"""
    from rwrmap.core.edit_controller import effective_heading

    path = tmp_path / "objects.svg"
    path.write_text(
        '<?xml version="1.0" encoding="UTF-8" standalone="no"?>\n'
        '<svg xmlns="http://www.w3.org/2000/svg"'
        ' xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"'
        ' width="2048" height="2048" id="s">'
        '<g inkscape:groupmode="layer" inkscape:label="layer1" id="g1"'
        ' transform="matrix(0,1,-1,0,1000,0)">'
        '<rect x="100" y="100" width="20" height="20" id="v">'
        "<desc>type = vehicle;</desc></rect>"
        "</g></svg>\n",
        encoding="utf-8",
    )
    session = EditSession(objects=ObjectsSvg.load(path))
    session.execute(RotateObject("v", 30))
    assert effective_heading(session.objects.object_by_id("v")) == pytest.approx(30)
