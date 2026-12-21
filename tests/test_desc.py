"""desc 键值语法解析测试。"""

from rwrmap.core.desc import parse_desc


def test_基本键值():
    d = parse_desc("type = vehicle; tag = tank;")
    assert d["type"] == "vehicle"
    assert d["tag"] == "tank"
    assert d.keys() == ["type", "tag"]


def test_末尾无分号也解析():
    d = parse_desc("name = car3; collision_model_size = 2.0 1.45 4.8")
    assert d["collision_model_size"] == "2.0 1.45 4.8"


def test_跨行值与多行条目():
    d = parse_desc("type = vehicle;\nkey = water_tower.vehicle;")
    assert d["key"] == "water_tower.vehicle"


def test_井号条目是注释且只影响到下一个分号():
    """BuildingDefault 里 `# brick;` 后面的字段必须仍然生效。"""
    d = parse_desc(
        "color = stroke; color_variance = 0.01 0.1 0.1; # brick; "
        "detail_texture = wall_atlas1.png;"
    )
    assert d["color"] == "stroke"
    assert d["detail_texture"] == "wall_atlas1.png"
    assert "#" not in "".join(d.keys())
    assert [e.raw for e in d.entries if e.is_comment] == ["# brick"]


def test_井号紧贴键名的注释():

    d = parse_desc("template = HangarWall;\n#color = fill;")
    assert "color" not in d
    assert d["template"] == "HangarWall"


def test_重复键保留全部():
    d = parse_desc("name = shack; sequence = empty; sequence = apartment1_window;")
    assert d.get_all("sequence") == ["empty", "apartment1_window"]

    assert d["sequence"] == "apartment1_window"


def test_无等号条目保留为裸条目():
    d = parse_desc("template = pipe; garbage_token; name = x;")
    assert d["name"] == "x"
    bare = [e for e in d.entries if e.key is None and not e.is_comment]
    assert [e.raw for e in bare] == ["garbage_token"]


def test_值中允许等号():
    d = parse_desc("expr = a=b;")
    assert d["expr"] == "a=b"


def test_原文往返一致():
    """desc 未修改时 to_text() 必须逐字节还原原文（round-trip 的组成部分）。"""
    src = "  type = vehicle;\n\ttag = tank;  # note;\n#color = fill;\n"
    assert parse_desc(src).to_text() == src


def test_空desc():
    d = parse_desc("")
    assert d.entries == []
    assert d.to_text() == ""
    assert d.get("anything") is None
