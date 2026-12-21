"""校验规则引擎测试。"""

from pathlib import Path

import pytest
from PIL import Image

from rwrmap.core.map_dir import MapDirectory
from rwrmap.core.resources import ResourceIndex
from rwrmap.core.rules import (
    ERROR,
    INFO,
    RULES,
    RULES_BY_ID,
    WARNING,
    Report,
    RuleConfig,
    check_map,
)
from tests.conftest import add_gama

TERRAIN_CFG = "PageSize=1025\nPageWorldX=1024\nPageWorldZ=1024\nMaxHeight=25\n"

MAP_CONFIG = """<?xml version="1.0" encoding="utf-8"?>
<map_config>
\t<include_layer name="layer1.default" />
</map_config>
"""

INIT_MATCH = """<commands>
  <command class="start_game" max_soldiers="60">
    <faction ai_accuracy="0.9" />
  </command>
</commands>
"""

#: 一条弧长足够长的贝塞尔（约 120px = 60m ⇒ 约 60 段），触发 wall_curve_heavy
LONG_CURVE = "M 100,1000 C 100,880 220,880 220,1000"

BROKEN_SVG = f"""<?xml version="1.0" encoding="UTF-8" standalone="no"?>
<svg
   xmlns:svg="http://www.w3.org/2000/svg"
   xmlns="http://www.w3.org/2000/svg"
   xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"
   width="2048"
   height="2048"
   id="svg2"
   version="1.1">
  <g
     inkscape:groupmode="layer"
     inkscape:label="layer0"
     id="layer0_before_materials">
    <rect
       width="8"
       height="8"
       x="700"
       y="700"
       id="bush_before_materials"><desc
   id="d_l0">template = placeholder;</desc></rect>
  </g>
  <g
     inkscape:groupmode="layer"
     inkscape:label="materials"
     id="layer-materials">
    <rect
       width="8"
       height="8"
       x="400"
       y="400"
       id="palette_sample_in_world"><desc
   id="d_mat">template = bush0;</desc></rect>
    <rect
       width="8"
       height="8"
       x="5200"
       y="400"
       id="palette_sample_offcanvas"><desc
   id="d_mat2">template = bush0;</desc></rect>
    <rect
       width="8"
       height="8"
       x="5200"
       y="500"
       id="terrain_mat_0"><desc
   id="d_terrain_0">index = 0; texture = dirt.png;</desc></rect>
    <rect
       width="8"
       height="8"
       x="5200"
       y="520"
       id="terrain_mat_1"><desc
   id="d_terrain_1">index = 1; texture = grass.png; alpha = terrain5_alpha_grass.png;</desc></rect>
    <rect
       width="8"
       height="8"
       x="5200"
       y="540"
       id="terrain_mat_2"><desc
   id="d_terrain_2">index = 2; texture = road.png; alpha = terrain5_alpha_road.png;</desc></rect>
    <rect
       width="8"
       height="8"
       x="5200"
       y="560"
       id="terrain_mat_3"><desc
   id="d_terrain_3">index = 3; texture = sand.png; alpha = terrain5_alpha_sand.png;</desc></rect>
    <rect
       width="8"
       height="8"
       x="5200"
       y="580"
       id="terrain_mat_4"><desc
   id="d_terrain_4">index = 4; texture = wheat.png; alpha = terrain5_alpha_wheat.png;</desc></rect>
    <rect
       width="8"
       height="8"
       x="5200"
       y="600"
       id="terrain_mat_5"><desc
   id="d_terrain_5">index = 5; texture = asphalt.png; alpha = terrain5_alpha_asphalt.png;</desc></rect>
    <rect
       width="8"
       height="8"
       x="5200"
       y="620"
       inkscape:label="#wall_template"
       id="wall_template_bad_mesh_set"><desc
   id="d_wt_bad">name = BrokenWallTpl; height = 2; mesh_set_template = no_such_set;</desc></rect>
    <rect
       width="8"
       height="8"
       x="5200"
       y="640"
       style="fill:#ffffff;stroke:#000000"
       inkscape:label="#material"
       id="material_bad_incomplete"><desc
   id="d_mat_bad1">name = BrokenMat; color = stroke;</desc></rect>
    <rect
       width="8"
       height="8"
       x="5200"
       y="660"
       inkscape:label="#material"
       id="material_bad_nostyle"><desc
   id="d_mat_bad2">name = NoStyleMat; color = stroke; detail_texture = wall_atlas1.png; 1st_floor_1 = empty;</desc></rect>
  </g>
  <g
     inkscape:groupmode="layer"
     inkscape:label="bases.default"
     id="layer-bases">
    <rect
       id="base_too_wide"
       inkscape:label="#base_too_wide_base"
       x="400" y="400" width="400" height="100"><desc
   id="d_base1">name = RwrmapWideZone;</desc></rect>
  </g>
  <g
     inkscape:groupmode="layer"
     inkscape:label="layer1"
     id="layer1">
    <rect id="crate_outside" x="-6" y="398" width="4" height="4" />
    <g
       inkscape:groupmode="layer"
       inkscape:label="vehicles"
       id="layer-vehicles">
      <rect
         width="7"
         height="7"
         x="1000"
         y="1000"
         id="car_without_marker"><desc
   id="d_v1">type = vehicle;
tag = truck;</desc></rect>
      <rect
         width="7"
         height="7"
         x="500"
         y="500"
         id="spawn_scaled"
         transform="matrix(2,0,0,2,0,0)"><desc
   id="d_v2">type = vehicle;
tag = tank;</desc></rect>
      <rect
         width="7"
         height="7"
         x="4000"
         y="300"
         id="spawn_far_away"
         transform="matrix(1,0,0,1,0,0)"><desc
   id="d_v3">type = vehicle;
tag = jeep;</desc></rect>
      <rect
         width="7"
         height="7"
         x="600"
         y="600"
         id="spawn_bad_key"
         transform="matrix(1,0,0,1,0,0)"><desc
   id="d_v4">type = vehicle;
key = no_such_vehicle_xyz.vehicle;</desc></rect>
    </g>
    <g
       inkscape:groupmode="layer"
       inkscape:label="walls"
       id="layer-walls">
      <path
         id="wall_with_arc"
         d="M 200,300 A 30,30 0 0 1 260,300"><desc
   id="d_w1">template = SandbagWall1;</desc></path>
      <path
         id="wall_long_curve"
         d="{LONG_CURVE}"><desc
   id="d_w2">template = SandbagWall1;</desc></path>
      <path
         id="wall_ok"
         d="M 300,300 L 400,300"><desc
   id="d_w3">template = SandbagWall1; no_collision_side1;</desc></path>
      <path
         id="wall_stray_node"
         d="M 300,360 L 340,360 M 360,380"><desc
   id="d_w5">template = SandbagWall1;</desc></path>
      <path
         id="wall_merge_pieces"
         d="M 300,320 L 340,320 M 350,320 L 390,320"><desc
   id="d_w4">template = SandbagWall1; merge = 1;</desc></path>
      <path
         id="path_platform_odd_start"
         inkscape:label="#p1_platform"
         d="M 300,350 L 320,350 L 340,350"><desc
   id="d_p0">type = deck_start;</desc></path>
      <path
         id="path_platform_bad"
         inkscape:label="#p1_platform"
         d="M 300,340 L 340,340"><desc
   id="d_p1">type = deck_end; height = 2.0; wall_template = NoSuchFence;</desc></path>
    </g>
    <g
       inkscape:groupmode="layer"
       inkscape:label="objects"
       id="layer-objects">
      <rect
         width="8"
         height="8"
         x="600"
         y="600"
         id="mesh_typo"><desc
   id="d_o1">template = grave1; texture0_rect = 0 0.03 0.09 0.125; 0.125;</desc></rect>
      <rect
         width="8"
         height="8"
         x="620"
         y="600"
         id="mesh_free_text"><desc
   id="d_o2">rock</desc></rect>
      <rect
         width="8"
         height="8"
         x="640"
         y="600"
         id="dup_id"><desc
   id="d_o3">template = bush0;</desc></rect>
      <rect
         width="8"
         height="8"
         x="660"
         y="600"
         id="dup_id"><desc
   id="d_o4">template = bush0;</desc></rect>
      <rect
         inkscape:label="#ladder"
         width="1"
         height="0.3"
         x="680"
         y="600"
         id="ladder_tiny"/>
      <rect
         inkscape:label="#ladder"
         width="6"
         height="2.25"
         x="1600"
         y="1600"
         id="ladder_isolated"/>
    </g>
  </g>
</svg>
"""


@pytest.fixture
def broken_map(tmp_path: Path) -> MapDirectory:
    """每类已知错误各来一份的地图。"""
    d = tmp_path / "pkg" / "maps" / "broken"
    d.mkdir(parents=True)
    _fake_vanilla(tmp_path)
    (d / "objects.svg").write_text(BROKEN_SVG, encoding="utf-8")
    (d / "terrain.cfg").write_text(TERRAIN_CFG, encoding="utf-8")
    (d / "map_config.xml").write_text(MAP_CONFIG, encoding="utf-8")
    Image.new("L", (1025, 1025)).save(d / "terrain5_heightmap.png")
    add_gama(d / "terrain5_heightmap.png")  # 触发 heightmap_has_gama
    # 声明 5 个 alpha 层（超 combined_alpha 的 4 通道）+ 一个没人引用的死文件
    for layer in ("asphalt", "grass", "road", "sand", "wheat", "snow"):
        Image.new("L", (8, 8)).save(d / f"terrain5_alpha_{layer}.png")
    # 故意不放 init_match.xml，触发 missing_init_match
    return MapDirectory.load(d)


def _fake_vanilla(tmp_path: Path) -> None:
    """在 packages 根目录里放一个 vanilla 包。

    没有它，跨包存在性规则会判定"索引不完整"并报一条 info 说明跳过原因——
    真实安装里 vanilla 总是在的，测试夹具也该照着来。
    """
    models = tmp_path / "vanilla" / "models"
    if not models.is_dir():
        models.mkdir(parents=True)
        (models / "placeholder.mesh").write_bytes(b"x")


@pytest.fixture
def clean_map(tmp_path: Path) -> MapDirectory:
    """一张挑不出毛病的地图，用来验证零误报。"""
    d = tmp_path / "pkg" / "maps" / "clean"
    d.mkdir(parents=True)
    _fake_vanilla(tmp_path)
    (d / "objects.svg").write_text(
        BROKEN_SVG.split('  <g\n     inkscape:groupmode="layer"\n     inkscape:label="materials"')[0]
        + "</svg>\n",
        encoding="utf-8",
    )
    (d / "terrain.cfg").write_text(TERRAIN_CFG, encoding="utf-8")
    (d / "map_config.xml").write_text(MAP_CONFIG, encoding="utf-8")
    (d / "init_match.xml").write_text(INIT_MATCH, encoding="utf-8")
    Image.new("L", (1025, 1025)).save(d / "terrain5_heightmap.png")
    return MapDirectory.load(d)


# 规则表本身


def test_规则id唯一():
    ids = [r.id for r in RULES]
    assert len(ids) == len(set(ids))


def test_每条规则都写明依据与修复建议():
    for rule in RULES:
        assert rule.evidence, rule.id
        assert rule.title, rule.id
        if rule.status == "active":
            assert rule.check is not None, rule.id
            assert rule.calibration, f"{rule.id} 缺少校验说明"
        else:
            assert rule.note, f"{rule.id} 未说明为何不启用"


def test_每条有判定的规则都声明隐性过滤器():

    for rule in RULES:
        if rule.check is not None:
            assert rule.filters, f"{rule.id} 未声明隐性过滤器（过滤条件）"


def test_无规则处于disabled(broken_map: MapDirectory):

    disabled = {r.id for r in RULES if r.status != "active"}
    assert disabled == set()
    assert {r.id for r in check_map(broken_map).skipped} == set()


def test_splat规则重定义为性能提示():

    rule = RULES_BY_ID["splat_combined_fallback"]
    assert rule.status == "active" and rule.severity == INFO
    assert "splat_layer_limit" not in RULES_BY_ID


# 每类错误都能报出


def test_每条启用的规则都被触发(broken_map: MapDirectory):

    fired = {f.rule_id for f in check_map(broken_map).findings}
    # 文件级规则的 finding 用的是各自的问题码，单独核对
    for rule in RULES:
        if rule.status != "active" or rule.id == "map_directory":
            continue
        assert rule.id in fired, f"规则 {rule.id} 没有被这张坏图触发"
    assert {"missing_init_match", "heightmap_has_gama"} <= fired


def test_载具缺spawn标记(broken_map: MapDirectory):
    hits = [f for f in check_map(broken_map).findings
            if f.rule_id == "vehicle_spawn_missing_marker"]
    assert [f.element_id for f in hits] == ["car_without_marker"]
    assert hits[0].severity == WARNING
    assert hits[0].line and hits[0].file.name == "objects.svg"


def test_载具带缩放(broken_map: MapDirectory):
    hits = [f for f in check_map(broken_map).findings if f.rule_id == "vehicle_spawn_scaled"]
    assert [f.element_id for f in hits] == ["spawn_scaled"]
    assert "2.000×2.000" in hits[0].message


def test_载具越界(broken_map: MapDirectory):
    hits = [f for f in check_map(broken_map).findings if f.rule_id == "vehicle_out_of_world"]
    assert [f.element_id for f in hits] == ["spawn_far_away"]
    assert hits[0].severity == ERROR


def test_越界判定用逐图世界尺寸(broken_map: MapDirectory):

    (broken_map.path / "terrain.cfg").write_text(
        TERRAIN_CFG.replace("PageWorldX=1024", "PageWorldX=2048").replace(
            "PageWorldZ=1024", "PageWorldZ=2048"
        ),
        encoding="utf-8",
    )
    reloaded = MapDirectory.load(broken_map.path)
    assert reloaded.world_size == (2048.0, 2048.0)
    hits = [f for f in check_map(reloaded).findings if f.rule_id == "vehicle_out_of_world"]
    assert hits == []


def test_素材层物件落在地图内(broken_map: MapDirectory):
    hits = [f for f in check_map(broken_map).findings if f.rule_id == "materials_object_in_world"]
    # 画布外的那份样品不该被报
    assert [f.element_id for f in hits] == ["palette_sample_in_world"]


def test_desc可疑片段(broken_map: MapDirectory):
    hits = [f for f in check_map(broken_map).findings if f.rule_id == "desc_suspicious_entry"]
    assert [f.element_id for f in hits] == ["mesh_typo"]
    assert "'0.125'" in hits[0].message


def test_desc纯文本注记与无值标志不报(broken_map: MapDirectory):

    ids = {f.element_id for f in check_map(broken_map).findings
           if f.rule_id == "desc_suspicious_entry"}
    assert "mesh_free_text" not in ids
    assert "wall_ok" not in ids


def test_圆弧命令报error(broken_map: MapDirectory):
    hits = [f for f in check_map(broken_map).findings if f.rule_id == "path_arc_command"]
    assert [f.element_id for f in hits] == ["wall_with_arc"]
    assert hits[0].severity == ERROR
    assert "对象转为路径" in hits[0].fix


def test_长曲线墙给提示(broken_map: MapDirectory):
    hits = [f for f in check_map(broken_map).findings if f.rule_id == "wall_curve_heavy"]
    assert [f.element_id for f in hits] == ["wall_long_curve"]
    assert hits[0].severity == INFO
    assert "段折线" in hits[0].message


def test_重复id(broken_map: MapDirectory):
    hits = [f for f in check_map(broken_map).findings if f.rule_id == "duplicate_element_id"]
    assert [f.element_id for f in hits] == ["dup_id"]
    assert "2 次" in hits[0].message


# 零误报 / 报告 / 配置


def test_干净的地图零发现(clean_map: MapDirectory):
    assert check_map(clean_map).findings == []


def test_报告结构(broken_map: MapDirectory):
    report = check_map(broken_map)
    assert isinstance(report, Report)
    assert not report.ok and report.errors
    counts = report.counts()
    assert counts[ERROR] + counts[WARNING] + counts[INFO] == len(report.findings)
    # 按严重级排序：error 在最前
    assert [f.severity for f in report.findings][0] == ERROR


def test_报告可序列化(broken_map: MapDirectory):
    import json

    data = check_map(broken_map).to_dict()
    json.dumps(data, ensure_ascii=False)
    assert data["counts"][ERROR] >= 1
    # ③ 已删、② 已启用——不再有暂缓规则
    assert data["skipped_rules"] == []
    entry = next(f for f in data["findings"] if f["rule"] == "path_arc_command")
    assert entry["line"] and entry["fix"] and entry["layer"] == "layer1/walls"


def test_报告文本含文件行号与修复建议(broken_map: MapDirectory):
    text = check_map(broken_map).to_text(show_skipped=True)
    assert "objects.svg:" in text
    assert "修复：" in text
    # ③ 已删、② 已启用——没有暂缓规则，show_skipped 也不该冒出"未执行的规则"段
    assert "未执行的规则" not in text


def test_配置可覆盖严重级与启停(broken_map: MapDirectory):
    config = RuleConfig(
        severity={"vehicle_spawn_missing_marker": ERROR},
        enabled={"wall_curve_heavy": False},
    )
    report = check_map(broken_map, config=config)
    marker = next(f for f in report.findings if f.rule_id == "vehicle_spawn_missing_marker")
    assert marker.severity == ERROR
    assert "wall_curve_heavy" not in {f.rule_id for f in report.findings}
    assert "wall_curve_heavy" in {r.id for r in report.skipped}


def test_引用检查要显式给包集合(broken_map: MapDirectory):
    assert "reference_unresolved" not in {f.rule_id for f in check_map(broken_map).findings}
    with_index = check_map(broken_map, resources=ResourceIndex([broken_map.package_dir]))
    assert isinstance(with_index.findings, list)


def test_只跑指定规则(broken_map: MapDirectory):
    only = [RULES_BY_ID["duplicate_element_id"]]
    report = check_map(broken_map, rules=only)
    assert {f.rule_id for f in report.findings} == {"duplicate_element_id"}


def test_梯子只报异常小_在册尺寸豁免(tmp_path):

    from rwrmap.core.map_dir import MapDirectory
    from rwrmap.core.rules import CheckContext, RULES_BY_ID, check_ladder_undersized

    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg"'
        ' xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"'
        ' width="2048" height="2048" id="s">'
        '<g inkscape:groupmode="layer" inkscape:label="other" id="o">'
        '<rect inkscape:label="#ladder" x="10" y="10" width="6" height="2.25" id="good"/>'
        '<rect inkscape:label="#ladder" x="30" y="10" width="7.2" height="2.7" id="over"/>'
        # 0.5×=3×1.125 现在在册(3.08×1.15±10%)→豁免
        '<rect inkscape:label="#ladder" x="50" y="10" width="3" height="1.125" id="registered_half"/>'
        # 异常小(比最小在册 1.65×0.48 还小、不在册)→报
        '<rect inkscape:label="#ladder" x="70" y="10" width="1" height="0.3" id="tiny"/>'
        "</g>"
        # materials 里的异常小梯子样品不报
        '<g inkscape:groupmode="layer" inkscape:label="materials" id="m">'
        '<rect inkscape:label="#ladder" x="2600" y="10" width="1" height="0.3" id="mat_tiny"/>'
        "</g></svg>"
    )
    d = tmp_path / "maps" / "m"
    d.mkdir(parents=True)
    (d / "objects.svg").write_text(svg, encoding="utf-8")
    (d / "terrain.cfg").write_text(
        "PageSize=257\nPageWorldX=1024\nPageWorldZ=1024\nMaxHeight=50\n", encoding="utf-8"
    )
    ctx = CheckContext(map_dir=MapDirectory.load(d))
    rule = RULES_BY_ID["ladder_undersized"]
    hit = [f.element_id for f in check_ladder_undersized(rule, ctx)]
    assert hit == ["tiny"]   # 只有异常小的 tiny；good/over/在册0.5×/materials 都不报


def test_梯子未贴附_全图层候选集(tmp_path):

    from rwrmap.core.map_dir import MapDirectory
    from rwrmap.core.rules import CheckContext, RULES_BY_ID, check_ladder_unattached

    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg"'
        ' xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"'
        ' width="2048" height="2048" id="s">'
        # 烘焙层 dirt 里画一个地形结构矩形（world 50–70 见方，带 height desc——真实
        # 烘焙层结构就这样，解析器才会收；裸矩形无 desc/title 会被丢弃）
        '<g inkscape:groupmode="layer" inkscape:label="dirt" id="d">'
        '<rect x="100" y="100" width="40" height="40" id="terrain_struct">'
        "<desc>height=5</desc></rect>"
        "</g>"
        '<g inkscape:groupmode="layer" inkscape:label="objects" id="o">'
        # 贴着 dirt 矩形南缘（world y≈72.5，距矩形 2.5m<8m）→ 不报
        '<rect inkscape:label="#ladder" x="130" y="145" width="6" height="2.25" id="attached"/>'
        # world (500,500) 空旷处，附近无任何形状 → 报
        '<rect inkscape:label="#ladder" x="1000" y="1000" width="6" height="2.25" id="isolated"/>'
        "</g></svg>"
    )
    d = tmp_path / "maps" / "m"
    d.mkdir(parents=True)
    (d / "objects.svg").write_text(svg, encoding="utf-8")
    (d / "terrain.cfg").write_text(
        "PageSize=257\nPageWorldX=1024\nPageWorldZ=1024\nMaxHeight=50\n", encoding="utf-8"
    )
    Image.new("L", (257, 257)).save(d / "terrain5_heightmap.png")  # 全平，地形辅助判据不触发
    ctx = CheckContext(map_dir=MapDirectory.load(d))
    rule = RULES_BY_ID["ladder_unattached"]
    hit = [f.element_id for f in check_ladder_unattached(rule, ctx)]
    assert hit == ["isolated"]  # 只有孤立的报；贴烘焙层矩形的不报

def test_墙里的孤立点被抓出来(broken_map):

    hits = [
        f for f in check_map(broken_map).findings
        if f.rule_id == "wall_zero_segment_subpath"
    ]
    assert [f.element_id for f in hits] == ["wall_stray_node"]

def test_平台起止节点数不等被抓出来(broken_map):

    hits = [
        f for f in check_map(broken_map).findings if f.rule_id == "platform_group_shape"
    ]
    assert len(hits) == 1 and "节点" in hits[0].message

def test_据点跨块超限被抓出来(broken_map):

    hits = [
        f for f in check_map(broken_map).findings if f.rule_id == "base_zone_block_span"
    ]
    assert [f.element_id for f in hits] == ["base_too_wide"]
