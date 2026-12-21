from pathlib import Path

from PIL import Image

from rwrmap.core.map_dir import MapDirectory
from rwrmap.core.rules import RULES_BY_ID, check_map

SVG_HEAD = (
    '<?xml version="1.0" encoding="UTF-8" standalone="no"?>\n'
    '<svg xmlns="http://www.w3.org/2000/svg"'
    ' xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"'
    ' width="2048" height="2048" id="s">'
    '<g inkscape:groupmode="layer" inkscape:label="layer1" id="g1">'
)
TERRAIN_CFG = "MaxHeight 25\nPageWorldX 1024\nPageWorldZ 1024\n"


def _rect(element_id: str, x: int, desc: str) -> str:
    return (
        f'<rect id="{element_id}" x="{x}" y="100" width="4" height="4">'
        f"<desc>{desc}</desc></rect>"
    )


def _packages(tmp_path: Path) -> Path:
    """vanilla 提供 bush5.mesh 与 humvee.vehicle。"""
    root = tmp_path / "packages"
    (root / "vanilla" / "models").mkdir(parents=True)
    (root / "vanilla" / "models" / "bush5.mesh").write_bytes(b"x")
    (root / "vanilla" / "vehicles").mkdir(parents=True)
    (root / "vanilla" / "vehicles" / "humvee.vehicle").write_text("<x/>")
    return root


def _map_with(tmp_path: Path, body: str) -> MapDirectory:
    root = _packages(tmp_path)
    d = root / "mymod" / "maps" / "m1"
    d.mkdir(parents=True)
    (d / "objects.svg").write_text(SVG_HEAD + body + "</g></svg>\n", encoding="utf-8")
    (d / "terrain.cfg").write_text(TERRAIN_CFG)
    return MapDirectory.load(d)


def _run(map_dir: MapDirectory, rule_id: str, **kw):
    return check_map(map_dir, rules=[RULES_BY_ID[rule_id]], **kw).findings


# -- template_undefined -----------------------------------------------------


def test_模板有同名mesh就不报(tmp_path: Path):
    """本图没定义但包里有 bush5.mesh。"""
    m = _map_with(tmp_path, _rect("a", 100, "template = bush5;"))
    assert _run(m, "template_undefined") == []


def test_模板哪儿都找不到才报(tmp_path: Path):
    """rock_,m2 里那个逗号是真实语料里的拼写错误。"""
    m = _map_with(tmp_path, _rect("a", 100, "template = rock_,m2;"))
    findings = _run(m, "template_undefined")
    assert len(findings) == 1 and findings[0].severity == "error"
    assert "rock_,m2" in findings[0].message


def test_本图定义了模板就不报(tmp_path: Path):
    body = _rect("d", 100, "name = mything; mesh_name = whatever.mesh;") + _rect(
        "a", 120, "template = mything;"
    )
    assert _run(_map_with(tmp_path, body), "template_undefined") == []


def test_画布外的素材样品不报(tmp_path: Path):

    m = _map_with(tmp_path, _rect("a", 3080, "template = rock_,m2;"))
    assert _run(m, "template_undefined") == []


def test_墙模板也查(tmp_path: Path):
    m = _map_with(tmp_path, _rect("a", 100, "wall_template = nonexistent_wall;"))
    assert len(_run(m, "template_undefined")) == 1


def test_引擎不加载的图层里的模板引用不报(tmp_path: Path):

    body = "</g>" + _layer("library", "gl", _rect("a", 100, "template = rock_,m2;"))
    assert _run(_map_with(tmp_path, body), "template_undefined") == []


def _layer(label: str, layer_id: str, inner: str) -> str:
    """一个顶层图层。放在 body 里时要先用 ``</g>`` 关掉 SVG_HEAD 开的 layer1，
    末尾的 ``</g>`` 由 :func:`_map_with` 补上。"""
    return f'<g inkscape:groupmode="layer" inkscape:label="{label}" id="{layer_id}">{inner}'


def _path(element_id: str, desc: str, label: str | None = None) -> str:
    lab = f' inkscape:label="{label}"' if label is not None else ""
    return (
        f'<path id="{element_id}"{lab} d="M 100,100 L 140,100">'
        f"<desc>{desc}</desc></path>"
    )


def _wall_template_def(name: str) -> str:
    """materials 层里的墙模板定义（官方写法：label = #wall_template）。"""
    return (
        '</g><g inkscape:groupmode="layer" inkscape:label="materials" id="gm">'
        f'<rect id="wt" inkscape:label="#wall_template" x="3000" y="100" width="4" height="4">'
        f"<desc>name = {name}; height = 2;</desc></rect>"
    )


def test_墙模板不存在要报且是error(tmp_path: Path):
    m = _map_with(tmp_path, _path("wall1", "template = NoSuchWall1;"))
    findings = _run(m, "wall_template_undefined")
    assert len(findings) == 1 and findings[0].severity == "error"
    assert "NoSuchWall1" in findings[0].message and "停机" in findings[0].message


def test_墙模板写成mesh名也要报_且不和template_undefined重复(tmp_path: Path):

    m = _map_with(tmp_path, _path("wall1", "template = bush5;"))
    findings = _run(m, "wall_template_undefined")
    assert len(findings) == 1 and "不按 mesh 名兜底" in findings[0].message
    assert _run(m, "template_undefined") == []


def test_本图有墙模板定义就不报(tmp_path: Path):
    body = _path("wall1", "template = MyWall1;") + _wall_template_def("MyWall1")
    assert _run(_map_with(tmp_path, body), "wall_template_undefined") == []


def test_同名的非墙模板定义不算(tmp_path: Path):

    body = _path("wall1", "template = MyWall1;") + _rect(
        "d", 3000, "name = MyWall1; mesh_name = x.mesh;"
    )
    assert len(_run(_map_with(tmp_path, body), "wall_template_undefined")) == 1


def test_label含wall也算墙(tmp_path: Path):

    m = _map_with(tmp_path, _path("path9", "template = NoSuchWall1;", label="#wall"))
    assert len(_run(m, "wall_template_undefined")) == 1


def test_不是墙的path不归这条管(tmp_path: Path):

    m = _map_with(tmp_path, _path("path9", "template = NoSuchWall1;"))
    assert _run(m, "wall_template_undefined") == []


def test_判墙区分大小写(tmp_path: Path):
    m = _map_with(tmp_path, _path("Wall1", "template = NoSuchWall1;"))
    assert _run(m, "wall_template_undefined") == []


def test_没写template的墙不报(tmp_path: Path):
    """语料里 319 条这样的墙（多为平台边线），所在地图都能正常加载。"""
    m = _map_with(tmp_path, _path("wall1", "type = deck_end; height = 1.0;"))
    assert _run(m, "wall_template_undefined") == []


def test_含trench的墙不报(tmp_path: Path):
    m = _map_with(tmp_path, _path("wall1", "template = NoSuchWall1;", label="#trench"))
    assert _run(m, "wall_template_undefined") == []


def test_引擎不加载的图层里的墙不报(tmp_path: Path):
    """语料里那 260 条"查不到"的墙全在 library / alpha_grass，所在图都能加载。"""
    for i, label in enumerate(("library", "alpha_grass", "references")):
        body = "</g>" + _layer(label, f"gx{i}", _path("wall1", "template = NoSuchWall1;"))
        m = _map_with(tmp_path / label, body)
        assert _run(m, "wall_template_undefined") == [], label


def _materials(*defs: str) -> str:
    """关掉 layer1，开一个 materials 顶层图层放这些定义（末尾 </g> 由 _map_with 补）。"""
    return '</g><g inkscape:groupmode="layer" inkscape:label="materials" id="gm">' + "".join(defs)


def _def(element_id: str, desc: str, label: str = "") -> str:
    return (
        f'<rect id="{element_id}" inkscape:label="{label}" x="3000" y="100" width="4" height="4">'
        f"<desc>{desc}</desc></rect>"
    )


_MESH_SET = _def("mesh_set_template1", "name = rock1; mesh_template = rock_b1;")


def _wall_tpl(ref: str) -> str:
    return _def("wt1", f"name = MyWall1; height = 2; mesh_set_template = {ref};", "#wall_template")


def test_墙模板引用不存在的mesh_set要报(tmp_path: Path):

    m = _map_with(tmp_path, _materials(_MESH_SET, _wall_tpl("NoSuchSet")))
    findings = _run(m, "wall_template_mesh_set_undefined")
    assert len(findings) == 1 and findings[0].severity == "error"
    assert "NoSuchSet" in findings[0].message and "没有" in findings[0].message


def test_mesh_set写在墙模板后面也要报(tmp_path: Path):

    m = _map_with(tmp_path, _materials(_wall_tpl("rock1"), _MESH_SET))
    findings = _run(m, "wall_template_mesh_set_undefined")
    assert len(findings) == 1 and "后面" in findings[0].message
    assert "挪到" in findings[0].fix


def test_mesh_set写在前面就不报(tmp_path: Path):
    m = _map_with(tmp_path, _materials(_MESH_SET, _wall_tpl("rock1")))
    assert _run(m, "wall_template_mesh_set_undefined") == []


def test_mesh_set靠label识别也算(tmp_path: Path):
    ms = _def("r9", "name = rock1; mesh_template = rock_b1;", "#mesh_set_template")
    m = _map_with(tmp_path, _materials(ms, _wall_tpl("rock1")))
    assert _run(m, "wall_template_mesh_set_undefined") == []


def test_rock_config引用不存在的mesh_set不归这条管(tmp_path: Path):

    rc = _def("rock_config1", "name = r; rock_mesh_set_template = NoSuchSet;")
    m = _map_with(tmp_path, _materials(_MESH_SET, rc))
    assert _run(m, "wall_template_mesh_set_undefined") == []


def _map_raw(tmp_path: Path, svg_body: str) -> MapDirectory:
    """自己决定顶层图层顺序（SVG_HEAD 固定先开 layer1，测不了"materials 在前"）。"""
    root = _packages(tmp_path)
    d = root / "mymod" / "maps" / "m1"
    d.mkdir(parents=True)
    head = SVG_HEAD.split("<g ", 1)[0]
    (d / "objects.svg").write_text(head + svg_body + "</svg>\n", encoding="utf-8")
    (d / "terrain.cfg").write_text(TERRAIN_CFG)
    return MapDirectory.load(d)


def test_materials排在物件层后面要报(tmp_path: Path):

    m = _map_with(tmp_path, _path("wall1", "template = MyWall1;") + _materials(_MESH_SET))
    findings = _run(m, "materials_layer_order")
    assert len(findings) == 1 and findings[0].severity == "error"
    assert "layer1" in findings[0].message and findings[0].element_id == "gm"


def test_materials排序的严重级看前面有什么(tmp_path: Path):

    m = _map_with(tmp_path / "a", _rect("r", 100, "template = bush5;") + _materials(_MESH_SET))
    findings = _run(m, "materials_layer_order")
    assert len(findings) == 1 and findings[0].severity == "warning"
    assert _run(_map_with(tmp_path / "b", _materials(_MESH_SET)), "materials_layer_order") == []


def test_增量模式下材质规则只报范围内的物件(tmp_path: Path):

    bad = _mat(_MAT_OK.replace("detail_texture = wall_atlas1.png; ", ""), element_id="mat_bad")
    m = _map_with(tmp_path, _materials(bad))
    assert len(_run(m, "material_incomplete", scope_ids={"mat_bad"})) == 1
    assert _run(m, "material_incomplete", scope_ids={"someone_else"}) == []


def test_materials在前就不报_非物件层在前也不算(tmp_path: Path):

    body = (
        _layer("grid", "gg", "") + "</g>"
        + _layer("materials", "gm", _MESH_SET) + "</g>"
        + _layer("layer1", "g1", _path("wall1", "template = x;")) + "</g>"
    )
    assert _run(_map_raw(tmp_path, body), "materials_layer_order") == []


def _wall_d(element_id: str, d: str, desc: str) -> str:
    return f'<path id="{element_id}" d="{d}"><desc>{desc}</desc></path>'


def test_merge墙多段要报(tmp_path: Path):

    body = _wall_d("wall1", "M 100,100 L 120,100 M 130,100 L 150,100", "template = x; merge = 1;")
    findings = _run(_map_with(tmp_path, body), "wall_merge_disconnected")
    assert len(findings) == 1 and "2 段" in findings[0].message


def test_merge墙单段或多段不merge都不报(tmp_path: Path):

    cases = [
        ("M 100,100 L 120,100 L 140,110", "merge = 1;"),
        ("M 100,100 L 120,100 M 130,100 L 150,100", ""),
        ("M 100,100 L 120,100 M 130,100 L 150,100", "merge = 0;"),
    ]
    for i, (d, extra) in enumerate(cases):
        m = _map_with(tmp_path / str(i), _wall_d("wall1", d, f"template = x; {extra}"))
        assert _run(m, "wall_merge_disconnected") == [], (d, extra)


def test_merge按parseBool读_01是假_yes是真(tmp_path: Path):

    pieces = "M 100,100 L 120,100 M 130,100 L 150,100"
    for i, (value, expected) in enumerate((("01", 0), ("yes", 1), ("True", 1), ("no", 0), ("2", 0))):
        body = _wall_d("wall1", pieces, f"template = x; merge = {value};")
        assert len(_run(_map_with(tmp_path / str(i), body), "wall_merge_disconnected")) == expected, value


def test_merge墙两段首尾相接也要报(tmp_path: Path):

    body = _wall_d("wall1", "M 100,100 L 120,100 M 120,100 L 140,110", "template = x; merge = 1;")
    assert len(_run(_map_with(tmp_path, body), "wall_merge_disconnected")) == 1


def test_parse_bool():
    from rwrmap.core.rules import parse_bool

    assert parse_bool("1") and parse_bool("yes") and parse_bool("TRUE") and parse_bool("1x")
    assert not parse_bool("01") and not parse_bool("no") and not parse_bool("false")
    assert not parse_bool(None) and not parse_bool("abc") and parse_bool("abc", default=True)


def test_平台wall_template不存在要报_不和template_undefined重复(tmp_path: Path):

    for i, name in enumerate(("NoSuchFence", "bush5")):
        edge = _path("p1", f"type = deck_end; wall_template = {name};", label="#p1_platform")
        m = _map_with(tmp_path / str(i), edge)
        findings = _run(m, "platform_wall_template_undefined")
        assert len(findings) == 1 and "崩溃" in findings[0].message, name
        assert _run(m, "template_undefined") == [], name


def test_平台wall_template在墙模板表里就不报(tmp_path: Path):
    edge = _path("p1", "type = deck_end; wall_template = MyWall1;", label="#p1_platform")
    m = _map_with(tmp_path, edge + _wall_template_def("MyWall1"))
    assert _run(m, "platform_wall_template_undefined") == []


def test_平台base_wall_template写错不归这条管(tmp_path: Path):

    edge = _path("p1", "type = deck_end; wall_template = MyWall1; base_wall_template = Nope;",
                 label="#p1_platform")
    m = _map_with(tmp_path, edge + _wall_template_def("MyWall1"))
    assert _run(m, "platform_wall_template_undefined") == []


_STYLE = ' style="fill:#958585;stroke:#dcd2c5"'
_MAT_OK = "name = M; color = stroke; detail_texture = wall_atlas1.png; 1st_floor_1 = empty;"


def _mat(desc: str, style: bool = True, element_id: str = "rect9344") -> str:
    s = _STYLE if style else ""
    return (
        f'<rect id="{element_id}" inkscape:label="#material"{s} x="-999" y="-80" width="4" height="4">'
        f"<desc>{desc}</desc></rect>"
    )


def test_建筑材质完整就不报(tmp_path: Path):
    m = _map_with(tmp_path, _materials(_mat(_MAT_OK)))
    assert _run(m, "material_incomplete") == []
    assert _run(m, "material_color_needs_style") == []


def test_建筑材质缺detail_texture或1st_floor_1要报(tmp_path: Path):

    for i, drop in enumerate(("detail_texture = wall_atlas1.png; ", "1st_floor_1 = empty;")):
        m = _map_with(tmp_path / str(i), _materials(_mat(_MAT_OK.replace(drop, ""))))
        findings = _run(m, "material_incomplete")
        assert len(findings) == 1 and findings[0].severity == "error", drop
        assert drop.split(" =")[0] in findings[0].message


def test_树材质只要detail_texture(tmp_path: Path):
    tree = _mat("name = T; type = tree; foliage_index = 0;")
    assert len(_run(_map_with(tmp_path, _materials(tree)), "material_incomplete")) == 1
    ok = _mat("name = T; type = tree; detail_texture = leaves.png;")
    assert _run(_map_with(tmp_path / "ok", _materials(ok)), "material_incomplete") == []


def test_树材质缺键经CLI给出源位置与修复建议(tmp_path: Path, capsys):

    import json
    from rwrmap.cli.main import main

    for name, texture in [('missing', ''), ('valid', 'detail_texture = world_atlas1.png;')]:
        m = _map_with(tmp_path / name, _materials(_mat(
            'type = tree; name = RwrmapTreeProbe; ' + texture,
            element_id='rwrmap_tree_material')))
        main(['check', str(m.path), '--json'])
        report = json.loads(capsys.readouterr().out)
        hits = [f for f in report['findings'] if f['rule'] == 'material_incomplete']
        if name == 'missing':
            assert len(hits) == 1
            hit = hits[0]
            assert hit['severity'] == 'error' and hit['element_id'] == 'rwrmap_tree_material'
            assert hit['line'] and hit['file'] and hit['fix']
            assert 'detail_texture' in hit['message'] and '停机' in hit['message']
        else:
            assert not hits


def test_颜色取自style却没写style要报(tmp_path: Path):

    for i, desc in enumerate((_MAT_OK, _MAT_OK.replace("color = stroke", "roof_color = fill"))):
        m = _map_with(tmp_path / str(i), _materials(_mat(desc, style=False)))
        findings = _run(m, "material_color_needs_style")
        assert len(findings) == 1 and "崩溃" in findings[0].message, desc


def test_没写style但颜色是显式值不报(tmp_path: Path):

    desc = _MAT_OK.replace("color = stroke", "color = 0.5 0.5 0.5")
    m = _map_with(tmp_path, _materials(_mat(desc, style=False)))
    assert _run(m, "material_color_needs_style") == []


def test_墙模板表按引擎分类顺序(tmp_path: Path):
    """id 同时含 general 与 wall_template 时引擎归为 general，不算墙模板。"""
    body = _path("wall1", "template = MyWall1;") + _materials(
        _def("general_wall_template", "name = MyWall1; height = 2;")
    )
    assert len(_run(_map_with(tmp_path, body), "wall_template_undefined")) == 1


def test_顶层图层名不分大小写也不管后缀(tmp_path: Path):
    """startsWith(label, "layer", true) 先转小写；layer1.default 这类模式层同样加载。"""
    for i, label in enumerate(("Layer2", "layer1.default", "layer")):
        body = "</g>" + _layer(label, f"gx{i}", _path("wall1", "template = NoSuchWall1;"))
        m = _map_with(tmp_path / str(i), body)
        assert len(_run(m, "wall_template_undefined")) == 1, label


# -- vehicle_key_unresolved -------------------------------------------------


def test_载具key存在就不报(tmp_path: Path):
    m = _map_with(tmp_path, _rect("v", 100, "type = vehicle; key = humvee.vehicle;"))
    assert _run(m, "vehicle_key_unresolved") == []


def test_载具key省略后缀也认(tmp_path: Path):
    m = _map_with(tmp_path, _rect("v", 100, "type = vehicle; key = humvee;"))
    assert _run(m, "vehicle_key_unresolved") == []


def test_载具key多写一层后缀要报(tmp_path: Path):
    """语料里真实存在 sdkfz251.vehicle.vehicle。"""
    m = _map_with(
        tmp_path, _rect("v", 100, "type = vehicle; key = humvee.vehicle.vehicle;")
    )
    findings = _run(m, "vehicle_key_unresolved")
    assert len(findings) == 1 and findings[0].severity == "error"


# -- 索引不完整 -------------------------------------------------------------


def test_索引不完整时只报一条info(tmp_path: Path):

    d = tmp_path / "workshop" / "mymod" / "maps" / "m1"
    d.mkdir(parents=True)
    (d / "objects.svg").write_text(
        SVG_HEAD + _rect("a", 100, "template = whatever;") + "</g></svg>\n",
        encoding="utf-8",
    )
    (d / "terrain.cfg").write_text(TERRAIN_CFG)
    findings = _run(MapDirectory.load(d), "template_undefined")
    assert len(findings) == 1
    assert findings[0].severity == "info" and "--packages" in findings[0].fix


def test_补上包根目录后恢复判定(tmp_path: Path):
    """--packages 指向游戏本体后，同一张图就能正常判定了。"""
    root = _packages(tmp_path)
    d = tmp_path / "workshop" / "mymod" / "maps" / "m1"
    d.mkdir(parents=True)
    (d / "objects.svg").write_text(
        SVG_HEAD + _rect("a", 100, "template = bush5;") + "</g></svg>\n",
        encoding="utf-8",
    )
    (d / "terrain.cfg").write_text(TERRAIN_CFG)
    assert _run(MapDirectory.load(d), "template_undefined", extra_package_roots=[root]) == []


# -- splat_combined_fallback ------------------------------------------------


def _map_with_materials(tmp_path: Path, declarations: str, alpha_files) -> MapDirectory:
    """造一张带 materials 声明 + 若干 alpha 文件的图。"""
    root = _packages(tmp_path)
    d = root / "mymod" / "maps" / "m1"
    d.mkdir(parents=True)
    (d / "objects.svg").write_text(
        SVG_HEAD.replace('inkscape:label="layer1" id="g1"', 'inkscape:label="materials" id="m"')
        + declarations
        + "</g></svg>\n",
        encoding="utf-8",
    )
    (d / "terrain.cfg").write_text(TERRAIN_CFG)
    for name in alpha_files:
        Image.new("L", (8, 8)).save(d / f"terrain5_alpha_{name}.png")
    return MapDirectory.load(d)


def _declare(index: int, material: str, with_alpha: bool = True) -> str:
    alpha = f" alpha = terrain5_alpha_{material}.png;" if with_alpha else ""
    return (
        f'<rect id="mat{index}" x="3000" y="{10 + index * 10}" width="4" height="4">'
        f"<desc>index = {index}; texture = {material}.png;{alpha}</desc></rect>"
    )


def test_splat层数按声明算不按文件算(tmp_path: Path):

    declarations = _declare(0, "dirt", with_alpha=False) + "".join(
        _declare(i, m) for i, m in enumerate(["grass", "wheat", "burned_ground", "road"], 1)
    )
    # 磁盘上多出两个没人引用的
    m = _map_with_materials(tmp_path, declarations,
                            ["grass", "wheat", "burned_ground", "road", "asphalt", "sand"])
    assert _run(m, "splat_combined_fallback") == []


def test_声明超过四个alpha层才报(tmp_path: Path):
    declarations = _declare(0, "dirt", with_alpha=False) + "".join(
        _declare(i, m)
        for i, m in enumerate(["grass", "wheat", "burned_ground", "road", "sand"], 1)
    )
    m = _map_with_materials(
        tmp_path, declarations,
        ["grass", "wheat", "burned_ground", "road", "sand"],
    )
    findings = _run(m, "splat_combined_fallback")
    assert len(findings) == 1 and findings[0].severity == "info"
    assert "5 个" in findings[0].message


def test_没人引用的alpha文件报info(tmp_path: Path):
    """map11 的 asphalt/sand、map7 的 asphalt 都是这种烘焙残留。"""
    declarations = _declare(0, "dirt", with_alpha=False) + _declare(1, "grass")
    m = _map_with_materials(tmp_path, declarations, ["grass", "asphalt", "sand"])
    findings = _run(m, "splat_alpha_unused")
    assert {f.file.name for f in findings} == {
        "terrain5_alpha_asphalt.png",
        "terrain5_alpha_sand.png",
    }
    assert all(f.severity == "info" for f in findings)


def test_三条规则均启用且有说明():
    for rule_id in (
        "template_undefined",
        "vehicle_key_unresolved",
        "splat_combined_fallback",
        "splat_alpha_unused",
    ):
        rule = RULES_BY_ID[rule_id]
        assert rule.enabled, rule_id
        assert rule.calibration, f"{rule_id} 缺少校验说明"
    assert "splat_layer_limit" not in RULES_BY_ID


def test_墙末尾的孤立点要报(tmp_path: Path):

    body = _wall_d("wall1", "M 100,100 L 120,100 M 160,160", "template = x;")
    findings = _run(_map_with(tmp_path, body), "wall_zero_segment_subpath")
    assert len(findings) == 1
    assert "孤立点" in findings[0].message and "第 2 段" in findings[0].message


def test_整条墙只有一个节点要报(tmp_path: Path):
    body = _wall_d("wall1", "M 100,100", "template = x;")
    findings = _run(_map_with(tmp_path, body), "wall_zero_segment_subpath")
    assert len(findings) == 1


def test_墙没有d也要报(tmp_path: Path):
    body = '<path id="wall1" d=""><desc>template = x;</desc></path>'
    findings = _run(_map_with(tmp_path, body), "wall_zero_segment_subpath")
    assert len(findings) == 1 and "没有任何线段" in findings[0].message


def test_正常的多段墙不报(tmp_path: Path):

    body = _wall_d("wall1", "M 100,100 L 120,100 M 160,160 L 180,160", "template = x;")
    assert _run(_map_with(tmp_path, body), "wall_zero_segment_subpath") == []


def test_孤立点在非墙元素上不报(tmp_path: Path):
    """判据跟着引擎的墙分支走：不含 wall 的 path 不走那段代码。"""
    body = '<path id="road7" d="M 100,100 L 120,100 M 160,160"><desc>template = x;</desc></path>'
    assert _run(_map_with(tmp_path, body), "wall_zero_segment_subpath") == []


def test_引擎不加载的层里孤立点不报(tmp_path: Path):

    body = (
        "</g>"
        + _layer("library", "lib1", _wall_d("wall1", "M 100,100 L 120,100 M 160,160", "template = x;"))
        + "</g>"
        + _layer("layer1", "l1b", "")
    )
    assert _run(_map_with(tmp_path, body), "wall_zero_segment_subpath") == []


def _plat(element_id: str, kind: str, d: str, extra: str = "") -> str:
    return (
        f'<path id="{element_id}" inkscape:label="#{element_id}_platform" d="{d}">'
        f"<desc>type = {kind};{extra}</desc></path>"
    )


def _group(group_id: str, inner: str) -> str:
    return f'<g id="{group_id}">{inner}</g>'


def test_平台起止节点数不等要报(tmp_path: Path):
    body = _group("gp1", _plat("p1s", "deck_start", "M 100,100 L 120,100 L 140,100")
                  + _plat("p1e", "deck_end", "M 100,140 L 140,140"))
    findings = _run(_map_with(tmp_path, body), "platform_group_shape")
    assert len(findings) == 1
    assert "3 个节点" in findings[0].message and "2 个" in findings[0].message


def test_一个分组里两对平台要报(tmp_path: Path):
    body = _group(
        "gp2",
        _plat("p2s", "deck_start", "M 100,100 L 140,100")
        + _plat("p2e", "deck_end", "M 100,140 L 140,140")
        + _plat("p3s", "deck_start", "M 200,100 L 240,100")
        + _plat("p3e", "deck_end", "M 200,140 L 240,140"),
    )
    findings = _run(_map_with(tmp_path, body), "platform_group_shape")
    assert len(findings) == 1 and "2 条起始边" in findings[0].message


def test_各自成组的平台不报(tmp_path: Path):
    body = (
        _group("gp3", _plat("p4s", "deck_start", "M 100,100 L 140,100")
               + _plat("p4e", "deck_end", "M 100,140 L 140,140"))
        + _group("gp4", _plat("p5s", "deck_start", "M 200,100 L 240,100")
                 + _plat("p5e", "deck_end", "M 200,140 L 240,140"))
    )
    assert _run(_map_with(tmp_path, body), "platform_group_shape") == []


def test_只有单边的分组不报(tmp_path: Path):
    """官方图里有 5 个这样的残留，照常加载——报了就是误报。"""
    body = _group("gp5", _plat("p6s", "deck_start", "M 100,100 L 140,100"))
    assert _run(_map_with(tmp_path, body), "platform_group_shape") == []


def _base_rect(element_id: str, x: float, y: float, w: float, h: float, name: str) -> str:
    """bases 顶层图层里的一个据点矩形（svg 单位；世界米 = svg ÷ 2）。"""
    return (
        "</g>"
        + _layer("bases.default", f"{element_id}_layer",
                 f'<rect id="{element_id}" inkscape:label="#{element_id}_base" '
                 f'x="{x}" y="{y}" width="{w}" height="{h}">'
                 f"<desc>name = {name};</desc></rect>")
        + "</g>"
        + _layer("layer1", f"{element_id}_l1", "")
    )


def test_据点跨5块要报(tmp_path: Path):

    body = _base_rect("basebig", 400, 400, 288, 100, "RwrmapBig")
    findings = _run(_map_with(tmp_path, body), "base_zone_block_span")
    assert len(findings) == 1 and "RwrmapBig" in findings[0].message


def test_据点跨4块不报(tmp_path: Path):

    body = _base_rect("baseok", 400, 400, 256, 100, "RwrmapOk")
    assert _run(_map_with(tmp_path, body), "base_zone_block_span") == []


def test_没名字的矩形不当据点(tmp_path: Path):
    body = (
        "</g>"
        + _layer("bases.default", "nb_layer",
                 '<rect id="noname" x="400" y="400" width="800" height="100"/>')
        + "</g>"
        + _layer("layer1", "nb_l1", "")
    )
    assert _run(_map_with(tmp_path, body), "base_zone_block_span") == []
