"""地图目录模型、配置解析与完整性扫描测试。"""

import json
import shutil
from pathlib import Path

import pytest
from PIL import Image

from rwrmap.core.map_config import load_init_match, load_map_config
from rwrmap.core.map_dir import MapDirectory, scan_package
from rwrmap.core.resources import ResourceIndex
from rwrmap.core.terrain_cfg import load_terrain_config, parse_terrain_cfg
from tests.conftest import add_gama

MINI_SVG = Path(__file__).parent / "fixtures" / "mini_objects.svg"

TERRAIN_CFG = """DetailTile=1
PageSource=Heightmap
Heightmap.image=terrain5_heightmap.png
PageSize=1025
TileSize=33
MaxPixelError=3
PageWorldX=1024
PageWorldZ=1024
MaxHeight=25
VertexNormals=yes
"""

MAP_CONFIG = """<?xml version="1.0" encoding="utf-8"?>
<map_config min_factions="2" max_factions="2">
\t<include_layer name="layer1.default" />
\t<include_layer name="bases.default" />
\t<faction file="green.xml" />
\t<faction file="grey.xml" />
\t<weapon file="all_weapons.xml" />
\t<vehicle file="all_vehicles.xml" />
\t<自定义标签 file="mod.xml" />
</map_config>
"""

INIT_MATCH = """<commands>
  <command class="start_game" vehicles="1" max_soldiers="60" xp_multiplier="1.0"
           base_capture_system="any">
    <faction initial_over_capacity="0" ai_accuracy="0.94" />
    <faction initial_over_capacity="0" ai_accuracy="0.94" />
  </command>
  <command class="add_vehicle" faction="0" />
</commands>
"""


@pytest.fixture
def map_dir(tmp_path: Path) -> Path:
    """造一张结构完整的小地图。"""
    pkg = tmp_path / "testpkg"
    d = pkg / "maps" / "minimap"
    d.mkdir(parents=True)
    shutil.copy(MINI_SVG, d / "objects.svg")
    (d / "terrain.cfg").write_text(TERRAIN_CFG, encoding="utf-8")
    (d / "map_config.xml").write_text(MAP_CONFIG, encoding="utf-8")
    (d / "init_match.xml").write_text(INIT_MATCH, encoding="utf-8")
    Image.new("L", (1025, 1025)).save(d / "terrain5_heightmap.png")
    Image.new("RGBA", (2048, 2048)).save(d / "map.png")
    Image.new("RGBA", (256, 256)).save(d / "terrain5_alpha_grass.png")
    Image.new("RGBA", (256, 256)).save(d / "terrain5_alpha_sand.png")
    return d


# terrain.cfg


def test_terrain_cfg_解析与尾随空格():
    values = parse_terrain_cfg(TERRAIN_CFG)
    assert values["PageWorldX"] == "1024"  # 原文有两个尾随空格
    assert values["MaxHeight"] == "25"


def test_terrain_cfg_忽略注释与空行():
    values = parse_terrain_cfg("# 注释\n\nA=1\n; 也是注释\nB = 2 \n没有等号的行\n")
    assert values == {"A": "1", "B": "2"}


def test_terrain_cfg_高度换算(map_dir: Path):
    cfg = load_terrain_config(map_dir)
    assert cfg.source == "map"
    assert cfg.page_size == 1025
    assert cfg.max_height == 25.0
    assert cfg.world_size == (1024.0, 1024.0)
    # 1025 个格点覆盖 1024m ⇒ 1m/px
    assert cfg.meters_per_heightmap_pixel == pytest.approx(1.0)

    assert cfg.height_of(255) == pytest.approx(25.0)
    assert cfg.height_of(120) == pytest.approx(120 * 25 / 255)
    assert cfg.gray_of(cfg.height_of(160)) == pytest.approx(160)


def test_terrain_cfg_包级回退(map_dir: Path):
    """vanilla 靠这个给 5 张老图供默认值。"""
    pkg = map_dir.parent.parent
    (pkg / "terrain.cfg").write_text("PageSize=513\nPageWorldX=1024\nMaxHeight=25\n", encoding="utf-8")
    (map_dir / "terrain.cfg").unlink()

    cfg = load_terrain_config(map_dir, pkg)
    assert cfg.source == "package"
    assert cfg.page_size == 513
    # 513 个格点覆盖 1024m ⇒ 2m/px
    assert cfg.meters_per_heightmap_pixel == pytest.approx(2.0)


def test_terrain_cfg_完全缺失(tmp_path: Path):
    cfg = load_terrain_config(tmp_path, tmp_path)
    assert not cfg.exists
    assert cfg.max_height is None
    assert cfg.meters_per_heightmap_pixel is None


# map_config.xml / init_match.xml


def test_map_config_解析(map_dir: Path):
    cfg = load_map_config(map_dir / "map_config.xml")
    assert cfg.min_factions == 2 and cfg.max_factions == 2
    assert cfg.include_layers == ["layer1.default", "bases.default"]
    assert cfg.faction_files == ["green.xml", "grey.xml"]
    assert cfg.referenced_files["weapon"] == ["all_weapons.xml"]


def test_map_config_不写死白名单(map_dir: Path):
    """mod 自定义的标签必须原样收下。"""
    cfg = load_map_config(map_dir / "map_config.xml")
    assert cfg.entries["自定义标签"] == [{"file": "mod.xml"}]
    assert cfg.referenced_files["自定义标签"] == ["mod.xml"]


def test_map_config_不存在(tmp_path: Path):
    cfg = load_map_config(tmp_path / "nope.xml")
    assert not cfg.exists
    assert cfg.include_layers == []


def test_init_match_解析(map_dir: Path):
    m = load_init_match(map_dir / "init_match.xml")
    assert m.exists
    assert [c.class_name for c in m.commands] == ["start_game", "add_vehicle"]
    assert m.max_soldiers == 60
    assert m.faction_count == 2
    assert m.start_game.get("base_capture_system") == "any"
    assert m.command("add_vehicle").get("faction") == "0"
    assert m.command("不存在") is None


def test_init_match_不存在(tmp_path: Path):
    m = load_init_match(tmp_path / "nope.xml")
    assert not m.exists and m.max_soldiers is None and m.faction_count == 0


# MapDirectory


def test_加载与基本属性(map_dir: Path):
    m = MapDirectory.load(map_dir)
    assert m.name == "minimap"
    assert m.package_name == "testpkg"  # 由 <包>/maps/<图> 推断
    assert m.world_size == (1024.0, 1024.0)
    assert m.heightmap.size == (1025, 1025)
    assert m.map_view.size == (2048, 2048)
    assert sorted(m.splat_alphas) == ["grass", "sand"]
    assert m.missing_files() == []


def test_objects_svg_惰性加载(map_dir: Path):
    m = MapDirectory.load(map_dir)
    objects = m.load_objects()
    assert objects.object_by_id("spawn_tank") is not None


def test_完整地图零error(map_dir: Path):
    issues = MapDirectory.load(map_dir).scan()
    assert [i for i in issues if i.severity == "error"] == []


def test_缺必需文件(map_dir: Path):
    (map_dir / "objects.svg").unlink()
    codes = [i.code for i in MapDirectory.load(map_dir).scan() if i.severity == "error"]
    assert "missing_required_file" in codes


def test_缺terrain_cfg报error(map_dir: Path):
    (map_dir / "terrain.cfg").unlink()
    issues = MapDirectory.load(map_dir).scan()
    assert "missing_terrain_cfg" in [i.code for i in issues if i.severity == "error"]


def test_包级回退报info(map_dir: Path):
    pkg = map_dir.parent.parent
    (pkg / "terrain.cfg").write_text(TERRAIN_CFG, encoding="utf-8")
    (map_dir / "terrain.cfg").unlink()
    issues = MapDirectory.load(map_dir).scan()
    assert [i.severity for i in issues if i.code == "terrain_cfg_from_package"] == ["info"]
    assert [i for i in issues if i.severity == "error"] == []


def test_高度图尺寸与PageSize不符(map_dir: Path):
    Image.new("L", (513, 513)).save(map_dir / "terrain5_heightmap.png")
    issues = MapDirectory.load(map_dir).scan()
    bad = [i for i in issues if i.code == "heightmap_size_mismatch"]
    assert bad and bad[0].severity == "error"
    assert "1025" in bad[0].message


def test_高度图非灰度与位深(map_dir: Path):
    Image.new("RGB", (1025, 1025)).save(map_dir / "terrain5_heightmap.png")
    codes = [i.code for i in MapDirectory.load(map_dir).scan()]
    assert "heightmap_not_grayscale" in codes


def test_高度图带gAMA报警(map_dir: Path):
    add_gama(Path(str(map_dir / "terrain5_heightmap.png")))
    issues = [i for i in MapDirectory.load(map_dir).scan() if i.code == "heightmap_has_gama"]
    assert issues and issues[0].severity == "warning"


def test_高度图缺失(map_dir: Path):
    (map_dir / "terrain5_heightmap.png").unlink()
    codes = [i.code for i in MapDirectory.load(map_dir).scan() if i.severity == "error"]
    assert "missing_heightmap" in codes


def test_svg尺寸与世界尺寸不符(map_dir: Path):
    """PageWorldX 改成 1536 而 SVG 还是 2048px ⇒ 坐标整体错位。"""
    (map_dir / "terrain.cfg").write_text(
        TERRAIN_CFG.replace("PageWorldX=1024", "PageWorldX=1536"), encoding="utf-8"
    )
    issues = [i for i in MapDirectory.load(map_dir).scan() if i.code == "svg_scale_mismatch"]
    assert issues and issues[0].severity == "error"
    assert "3072" in issues[0].message


def test_缺init_match报警(map_dir: Path):

    (map_dir / "init_match.xml").unlink()
    issues = [i for i in MapDirectory.load(map_dir).scan() if i.code == "missing_init_match"]
    assert issues and issues[0].severity == "warning"


def test_faction数量对不上(map_dir: Path):
    (map_dir / "map_config.xml").write_text(
        MAP_CONFIG.replace('min_factions="2"', 'min_factions="3"'), encoding="utf-8"
    )
    codes = [i.code for i in MapDirectory.load(map_dir).scan()]
    assert "faction_count_mismatch" in codes


@pytest.mark.parametrize("count", [0, 1, 2, 4])
def test_阵营设置不足含零条只提示默认补齐(map_dir: Path, count):

    (map_dir / "init_match.xml").write_text(
        '<commands><command class="start_game">' + '<faction/>' * count +
        '</command></commands>', encoding="utf-8")
    issues = [i for i in MapDirectory.load(map_dir).scan() if i.code == "faction_count_mismatch"]
    if count < 2:
        assert len(issues) == 1 and issues[0].severity == "warning"
        assert "补默认设置" in issues[0].message
    else:
        assert not issues  # 过多设置可被裁掉，不能因此误报致命不匹配。


def test_没有开局命令不当作零阵营设置(map_dir: Path):
    (map_dir / "init_match.xml").write_text('<commands/>', encoding="utf-8")
    codes = [i.code for i in MapDirectory.load(map_dir).scan()]
    assert "init_match_no_start_game" in codes
    assert "faction_count_mismatch" not in codes


def test_坏png报error(map_dir: Path):
    (map_dir / "broken.png").write_bytes(b"\x89PNG\r\n\x1a\n garbage")
    issues = [i for i in MapDirectory.load(map_dir).scan() if i.code == "bad_png"]
    assert issues and issues[0].severity == "error"


# 引用解析


def test_默认不检查引用(map_dir: Path):
    """"哪些包是激活的"取决于游戏模式，不给包集合就不猜。"""
    codes = [i.code for i in MapDirectory.load(map_dir).scan()]
    assert "reference_unresolved" not in codes


def test_给了包集合才检查引用(map_dir: Path):
    pkg = map_dir.parent.parent
    m = MapDirectory.load(map_dir)
    index = ResourceIndex([pkg])
    assert {name for _, name in m.unresolved_references(index)} == {
        "green.xml", "grey.xml", "all_weapons.xml", "all_vehicles.xml", "mod.xml",
    }
    assert [i.code for i in m.scan(index) if i.code == "reference_unresolved"]


def test_按种类走包内约定目录(map_dir: Path):
    pkg = map_dir.parent.parent
    (pkg / "factions").mkdir()
    (pkg / "factions" / "green.xml").write_text("<f/>", encoding="utf-8")
    (pkg / "weapons").mkdir()
    (pkg / "weapons" / "all_weapons.xml").write_text("<w/>", encoding="utf-8")

    m = MapDirectory.load(map_dir)
    unresolved = {name for _, name in m.unresolved_references(ResourceIndex([pkg]))}
    assert "green.xml" not in unresolved
    assert "all_weapons.xml" not in unresolved
    assert "grey.xml" in unresolved


def test_跨包解析(map_dir: Path, tmp_path: Path):

    other = tmp_path / "otherpkg"
    (other / "factions").mkdir(parents=True)
    (other / "factions" / "grey.xml").write_text("<f/>", encoding="utf-8")

    m = MapDirectory.load(map_dir)
    own_only = {n for _, n in m.unresolved_references(ResourceIndex([m.package_dir]))}
    with_other = {n for _, n in m.unresolved_references(ResourceIndex([m.package_dir, other]))}
    assert "grey.xml" in own_only
    assert "grey.xml" not in with_other


def test_地图目录内的文件优先(map_dir: Path):
    (map_dir / "green.xml").write_text("<f/>", encoding="utf-8")
    m = MapDirectory.load(map_dir)
    assert "green.xml" not in {n for _, n in m.unresolved_references(ResourceIndex([]))}


# 清单与批量


def test_清单可json序列化(map_dir: Path):
    inv = MapDirectory.load(map_dir).inventory()
    assert json.loads(json.dumps(inv, ensure_ascii=False))["name"] == "minimap"
    assert inv["terrain"]["max_height"] == 25.0
    assert inv["splat_layers"] == ["grass", "sand"]
    assert inv["init_match"]["max_soldiers"] == 60
    assert inv["issues"]["error"] == []


def test_批量扫包(map_dir: Path):
    pkg = map_dir.parent.parent
    (pkg / "maps" / "另一张图").mkdir()
    maps = scan_package(pkg)
    assert [m.name for m in maps] == sorted(["minimap", "另一张图"])
    # 空目录应当报出缺文件
    empty = next(m for m in maps if m.name == "另一张图")
    assert "missing_required_file" in [i.code for i in empty.scan()]


def test_扫不存在的包(tmp_path: Path):
    assert scan_package(tmp_path / "nope") == []
