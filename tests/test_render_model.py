"""场景模型：类别判定、几何、图层与模式过滤。"""

import pytest

from rwrmap.core.objects_svg import ObjectsSvg
from rwrmap.core.render_model import (
    HIDDEN_CATEGORIES,
    POINT,
    POLYGON,
    POLYLINE,
    STYLES,
    build_scene,
    categorize,
    default_mode,
    split_mode,
    template_index,
)

SVG_HEAD = """<?xml version="1.0" encoding="UTF-8" standalone="no"?>
<svg xmlns="http://www.w3.org/2000/svg"
     xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"
     width="2048" height="2048" id="svg2">
"""


def make(*layers: str) -> ObjectsSvg:
    return ObjectsSvg.from_bytes((SVG_HEAD + "".join(layers) + "</svg>\n").encode())


def layer(label: str, *children: str) -> str:
    return (
        f'<g inkscape:groupmode="layer" inkscape:label="{label}" id="g_{label}">'
        + "".join(children)
        + "</g>"
    )


def rect(rid: str, desc: str = "", title: str = "", x=100, y=100, w=8, h=8) -> str:
    body = f'<title>{title}</title>' if title else ""
    body += f'<desc id="d_{rid}">{desc}</desc>' if desc else ""
    return f'<rect id="{rid}" x="{x}" y="{y}" width="{w}" height="{h}">{body}</rect>'


def path(pid: str, d: str, desc: str = "") -> str:
    body = f'<desc id="d_{pid}">{desc}</desc>' if desc else ""
    return f'<path id="{pid}" d="{d}">{body}</path>'


def one(*children: str):
    """造一张只有 layer1 的图，返回 (objects, scene)。"""
    objects = make(layer("layer1", *children))
    return objects, build_scene(objects)


# 类别判定


@pytest.mark.parametrize(
    "desc, title, tag, expected",
    [
        ("type = vehicle; tag = tank;", "", "rect", "vehicle"),
        ("type = deck_start;", "", "path", "deck"),
        ("type = deck_end; height = 4;", "", "path", "deck"),
        ("type = stash;", "", "rect", "stash"),
        ("type = weapon_rack;", "", "rect", "weapon_rack"),
        ("tag = safezone;", "", "path", "safezone"),
        ("tag = danger;", "", "path", "danger"),
        ("tag = random_crate;", "", "rect", "crate"),
        ("tag = fixed_crate;", "", "rect", "crate"),
        ("name = 东城;", "", "rect", "base"),
        ("template = bush0;", "", "rect", "prop"),
        ("template = SandbagWall1;", "", "path", "wall"),
        ("name = rock; mesh_name = rock.mesh;", "", "rect", "template_def"),
        ("mode = fallen;", "", "rect", "tree"),
        ("", "rock", "rect", "prop"),
        ("index = 0; texture = dirt.png;", "", "rect", "other"),
    ],
)
def test_类别判定(desc, title, tag, expected):
    if tag == "path":
        objects = make(layer("layer1", path("x", "M 0,0 L 10,10", desc)))
    else:
        objects = make(layer("layer1", rect("x", desc, title)))
    assert categorize(objects.object_by_id("x")) == expected


def test_title单独就能定位道具():

    objects = make(layer("layer1", rect("r", "", "rock")))
    obj = objects.object_by_id("r")
    assert not obj.desc.fields and obj.title == "rock"
    assert categorize(obj) == "prop"


def test_material靠模板定义区分树与建筑():
    """TreeBirch 的定义写着 type = tree，BuildingDefault 带 1st_floor_*。"""
    objects = make(
        layer(
            "materials",
            rect("t_def", "name = TreeBirch; type = tree; detail_texture = t.png;"),
            rect("b_def", "name = BuildingDefault; 1st_floor_1 = shack; roof_color = fill;"),
        ),
        layer(
            "layer1",
            rect("tree1", "material = TreeBirch; height = 3;"),
            rect("bld1", "material = BuildingDefault; height = 4;"),
        ),
    )
    templates = template_index(objects)
    assert categorize(objects.object_by_id("tree1"), templates) == "tree"
    assert categorize(objects.object_by_id("bld1"), templates) == "building"
    # 没有模板表时退化成建筑（有 height+material），不会崩
    assert categorize(objects.object_by_id("tree1")) == "building"


def test_模板定义不进场景():
    objects, scene = one(rect("d", "name = rock; mesh_name = rock.mesh;"))
    assert "template_def" in HIDDEN_CATEGORIES
    assert scene.shapes == []


def test_每个类别都有样式():
    for style_key in STYLES:
        assert STYLES[style_key].label


# 几何


def test_小件用点大件用多边形():
    _, scene = one(
        rect("prop1", "template = bush0;", x=100, y=200, w=8, h=8),
        rect("bld", "height = 4; material = BuildingDefault;", x=100, y=200, w=40, h=20),
    )
    shapes = {s.object_id: s for s in scene.shapes}
    assert shapes["prop1"].kind == POINT
    assert shapes["bld"].kind == POLYGON
    assert len(shapes["bld"].points) == 4


def test_坐标是世界米():

    _, scene = one(rect("p", "template = bush0;", x=100, y=200, w=8, h=8))
    shape = scene.shapes[0]
    # 中心 = (100+4, 200+4) = (104, 204) px → ×0.5 = (52, 102) m
    assert shape.points[0] == pytest.approx((52.0, 102.0))


def test_墙按引擎规则折线化():

    _, scene = one(path("w", "M 0,0 C 0,-60 60,-60 60,0", "template = SandbagWall1;"))
    shape = scene.shapes[0]
    assert shape.kind == POLYLINE
    assert len(shape.points) == pytest.approx(61, abs=3)  # 弧长 120px = 60m


def test_不折线化时只取端点():
    objects = make(layer("layer1", path("w", "M 0,0 C 0,-60 60,-60 60,0", "template = X;")))
    scene = build_scene(objects, flatten_curves=False)
    assert len(scene.shapes[0].points) == 2


def test_闭合的安全区画成多边形():
    _, scene = one(path("s", "M 0,0 L 100,0 L 100,100 Z", "tag = safezone;"))
    assert scene.shapes[0].kind == POLYGON


def test_画序按z排列():
    _, scene = one(
        rect("v", "type = vehicle;"),
        rect("p", "template = bush0;"),
        path("w", "M 0,0 L 10,0", "template = SandbagWall1;"),
    )
    order = [s.category for s in scene.draw_order()]
    assert order.index("prop") < order.index("wall") < order.index("vehicle")


# 图层与模式


def test_模式拆分():
    assert split_mode("layer1.default") == ("layer1", "default")
    assert split_mode("bases.tdm1") == ("bases", "tdm1")
    assert split_mode("layer1") == ("layer1", None)
    assert split_mode("walls") == ("walls", None)


def test_按模式过滤():
    """map1 有 24 个模式，全画出来安全区会叠满整张图。"""
    objects = make(
        layer("layer1", rect("common", "template = bush0;")),
        layer("layer1.default", rect("d", "type = vehicle;")),
        layer("layer1.tdm1", path("s1", "M 0,0 L 9,9 Z", "tag = safezone;")),
        layer("layer1.tdm2", path("s2", "M 0,0 L 9,9 Z", "tag = safezone;")),
    )
    scene = build_scene(objects)
    assert scene.modes == ["default", "tdm1", "tdm2"]
    # 不带模式后缀的图层对所有模式可见
    assert {s.object_id for s in scene.filtered(mode="tdm1")} == {"common", "s1"}
    assert {s.object_id for s in scene.filtered(mode="default")} == {"common", "d"}
    assert len(scene.filtered()) == 4  # 不给 mode 就是全都要


def test_默认模式取自include_layer():
    objects = make(
        layer("layer1.default", rect("d", "type = vehicle;")),
        layer("layer1.tdm1", rect("t", "type = vehicle;")),
    )
    scene = build_scene(objects)
    assert default_mode(["bases.default", "layer1.default"], scene) == "default"
    # map7 那种没有 include_layer 的图，退回场景里的第一个模式
    assert default_mode([], scene) == "default"
    assert default_mode(["layer1"], scene) == "default"


def test_按类别与图层前缀过滤():
    objects = make(
        layer("layer1", layer("walls", path("w", "M 0,0 L 9,0", "template = X;"))),
        layer("layer2", rect("v", "type = vehicle;")),
    )
    scene = build_scene(objects)
    assert [s.object_id for s in scene.filtered(categories=["wall"])] == ["w"]
    assert [s.object_id for s in scene.filtered(layer_prefix=("layer2",))] == ["v"]
    assert scene.layers == [("layer1", "walls"), ("layer2",)]


def test_统计():
    _, scene = one(rect("a", "type = vehicle;"), rect("b", "type = vehicle;"))
    assert scene.category_counts()["vehicle"] == 2
    assert scene.layer_counts()["layer1"] == 2


def test_带阵营的基地不该被当成模板定义():

    from rwrmap.core.desc import parse_desc
    from rwrmap.core.render_model import BASE_KEYS, categorize
    from rwrmap.core.objects_svg import MapObject
    from rwrmap.core.geometry import Geometry
    from rwrmap.core.transform import Matrix
    from lxml import etree

    def fake(desc_text: str) -> MapObject:
        element = etree.fromstring('<rect xmlns="http://www.w3.org/2000/svg" id="x"/>')
        return MapObject(
            element=element, tag="rect", layer=None, desc=parse_desc(desc_text),
            title=None, geometry=Geometry(kind="rect"),
            local_transform=Matrix.identity(), ctm=Matrix.identity(),
        )

    assert categorize(fake("name = 前哨;")) == "base"
    assert categorize(fake("name = 前哨; faction_index = 1;")) == "base"
    assert categorize(fake("name = 前哨; faction_index = 1; capturable = 0;")) == "base"
    # 模板定义带的键不在 BASE_KEYS 里
    assert categorize(fake("name = 墙; side_texture = x.png; height = 3;")) == "template_def"
    assert "faction_index" in BASE_KEYS and "side_texture" not in BASE_KEYS


def test_烘焙专用图层单独归类():

    from rwrmap.core.bake import is_bake_only_layer

    assert is_bake_only_layer("map_view_bases")
    assert is_bake_only_layer("map_view_decoration_allies")
    assert is_bake_only_layer("alpha_grass")
    assert is_bake_only_layer("height")
    # 游戏图层不能被误伤
    assert not is_bake_only_layer("layer1.default")
    assert not is_bake_only_layer("bases.default")
    assert not is_bake_only_layer("materials")
    assert not is_bake_only_layer("offroad")


def test_多子路径拆成多条折线不跨接():
    """一条 d 里两个 M ⇒ 两个独立 Shape，子路径之间不连线。"""
    objects, scene = one(
        path("w", "M 0,0 L 100,0 M 500,500 L 600,500", "template = TrenchWall1;")
    )
    shapes = [s for s in scene.shapes if s.object_id == "w"]
    assert len(shapes) == 2
    # 没有哪个 Shape 同时含 (0,0) 和 (500,500)——那才会画出跨接长线
    for s in shapes:
        xs = {round(p[0]) for p in s.points}
        assert not ({0} & xs and {250, 300} & xs)


def test_flatten_subpaths_按M分组标闭合():
    from rwrmap.core.geometry import flatten_subpaths, parse_path_data

    segs = parse_path_data("M 0,0 L 10,0 L 10,10 Z M 50,50 L 60,50")
    groups = flatten_subpaths(segs)
    assert len(groups) == 2
    assert groups[0][1] is True   # 第一段有 Z，闭合
    assert groups[1][1] is False  # 第二段开放


def test_post_template归电线类():
    objects, scene = one(
        path("pl", "M 0,0 L 100,0 L 100,100", "post_template = post1_4;")
    )
    from rwrmap.core.render_model import categorize, template_index

    obj = objects.object_by_id("pl")
    assert categorize(obj, template_index(objects)) == "powerline"


def test_电线画成导线加电线杆():
    """折线是导线（1 条 POLYLINE），每个顶点一根杆（POINT）。"""
    objects, scene = one(
        path("pl", "M 0,0 L 100,0 L 100,100", "post_template = post1_4;")
    )
    ss = [s for s in scene.shapes if s.object_id == "pl"]
    kinds = sorted(s.kind for s in ss)
    assert kinds.count(POLYLINE) == 1  # 导线
    assert kinds.count(POINT) == 3     # 3 个顶点 = 3 根杆


def test_带template的墙不会被post抢走():
    """同时有 template 就还是墙（template 优先，post 只是补柱）。"""
    from rwrmap.core.render_model import categorize, template_index

    objects, _ = one(
        path("w", "M 0,0 L 100,0", "template = SandbagWall1;\npost_template = post1_4;")
    )
    obj = objects.object_by_id("w")
    assert categorize(obj, template_index(objects)) == "wall"


def test_ladder标记归梯子类():
    from rwrmap.core.render_model import categorize, template_index

    objects = make(layer(
        "other",
        '<rect inkscape:label="#ladder" x="10" y="10" width="6" height="2.25" id="lad">'
        "<title>ladder</title></rect>",
    ))
    obj = objects.object_by_id("lad")
    assert categorize(obj, template_index(objects)) == "ladder"


def test_walkable0隐形碰撞归阻挡体_不误抓可见物():
    from rwrmap.core.render_model import categorize, template_index

    objects = make(
        layer("materials",
              '<rect inkscape:label="#mesh" x="0" y="0" width="9" height="9" id="d1">'
              "<desc>name = container_green; mesh_name = container.mesh; "
              "texture0 = alpha.png; walkable = 0; collision_model_size = 11 6 .5;</desc></rect>"
              '<rect inkscape:label="#mesh" x="0" y="20" width="9" height="9" id="d2">'
              "<desc>name = solidrock; mesh_name = rock.mesh; texture0 = rock.png; walkable = 0;</desc></rect>"),
        layer("other",
              '<rect x="100" y="100" width="22" height="12" id="bar"><desc>template = container_green;</desc></rect>'
              '<rect x="200" y="100" width="8" height="8" id="rock"><desc>template = solidrock;</desc></rect>'),
    )
    ti = template_index(objects)
    # walkable=0 + alpha 贴图 → 隐形阻挡体
    assert categorize(objects.object_by_id("bar"), ti) == "invisible_barrier"
    # walkable=0 但有可见贴图(rock.png) → 不是隐形阻挡体（不误抓）
    assert categorize(objects.object_by_id("rock"), ti) != "invisible_barrier"


def test_梯子和阻挡体画成有向矩形():
    objects, scene = one(
        '<rect inkscape:label="#ladder" x="10" y="10" width="6" height="2.25" id="lad"><title>ladder</title></rect>',
    )
    shapes = [s for s in scene.shapes if s.object_id == "lad"]
    assert shapes and shapes[0].kind == POLYGON  # 有向矩形，看得出朝向
