# -*- coding: utf-8 -*-


from pathlib import Path

import pytest
from PIL import Image

from rwrmap.core.map_dir import MapDirectory
from rwrmap.core.new_map import NewMapSpec, create_new_map
from rwrmap.core.rules import check_map
from rwrmap.core.terrain_materials import terrain_layers


def _gen(tmp_path: Path, **kw) -> MapDirectory:
    d = tmp_path / kw.pop("dirname", "m")
    create_new_map(d, NewMapSpec(name=d.name, **kw))
    return MapDirectory.load(d)


def test_生成物零校验错误(tmp_path: Path):

    report = check_map(_gen(tmp_path))
    assert report.errors == [], [f.rule_id for f in report.errors]
    assert report.ok


def test_默认图无error无warning(tmp_path: Path):
    """更强：默认图（含 init_match、faction 数对齐）连 warning 都没有。

    隔离 tmp 目录看不到 vanilla，跨包存在性检查会发两条 **info**（'索引不完整、跳过'）——
    那是测试沙盒环境所致、不是地图缺陷，故只断言无 error / 无 warning，允许 info。
    """
    report = check_map(_gen(tmp_path))
    bad = [(f.severity, f.rule_id) for f in report.findings if f.severity != "info"]
    assert bad == [], bad


@pytest.mark.parametrize("factions", [2, 3, 4])
@pytest.mark.parametrize("world,page", [(1024, 513), (512, 513), (2048, 1025)])
def test_各参数组合都零错误(tmp_path: Path, factions, world, page):
    report = check_map(
        _gen(tmp_path, dirname=f"m{factions}_{world}_{page}",
             factions=factions, world_size_m=world, page_size=page)
    )
    assert report.errors == [], [f.rule_id for f in report.errors]


def test_文件集齐全(tmp_path: Path):
    d = tmp_path / "m"
    files = {p.name for p in create_new_map(d, NewMapSpec(name="m"))}
    assert files == {
        "objects.svg", "map_config.xml", "init_match.xml",
        "terrain.cfg", "terrain5_heightmap.png", "terrain5_combined_alpha.png",
    }


def test_heightmap_是8bit灰度方图且边长等于PageSize(tmp_path: Path):
    md = _gen(tmp_path, page_size=513)
    with Image.open(md.path / "terrain5_heightmap.png") as im:
        assert im.mode == "L"           # 8bit 灰度
        assert im.size == (513, 513)    # 方形、= PageSize
        assert im.getpixel((0, 0)) > 0  # 平地在水面之上
    assert md.heightmap is not None and not md.heightmap.has_gama  # 无 gAMA


def test_svg宽等于世界米两倍(tmp_path: Path):
    """svg_scale_mismatch 硬约束：2 px/m。"""
    md = _gen(tmp_path, world_size_m=1024)
    import re
    w = float(re.search(r'width="([\d.]+)"', (md.path / "objects.svg").read_text()).group(1))
    assert w == 1024 * 2


def test_每个阵营一个带faction_index的基地(tmp_path: Path):
    md = _gen(tmp_path, factions=3)
    objs = md.load_objects()
    idx = sorted(o.desc.get("faction_index") for o in objs.objects
                 if o.desc.get("faction_index") is not None)
    assert idx == ["0", "1", "2"]  # 每阵营恰一个基地，可出生的前提


def test_有基底地形层(tmp_path: Path):
    md = _gen(tmp_path)
    tls = terrain_layers(md.load_objects())
    assert len(tls) == 1
    assert tls[0].index == 0 and tls[0].texture == "dirt.png" and tls[0].alpha is None


def test_spawnrect写进了原始svg(tmp_path: Path):
    """spawnrect 是无 desc 裸元素、会被解析器丢弃（已知 gap），但必须在原始文件里
    供引擎读取——按 raw 文本核对。"""
    d = tmp_path / "m"
    create_new_map(d, NewMapSpec(name="m", factions=2))
    raw = (d / "objects.svg").read_text(encoding="utf-8")
    assert raw.count('inkscape:label="#spawnrect"') == 8  # 2 基地 × 4


def test_目标目录非空则拒绝(tmp_path: Path):
    d = tmp_path / "m"
    d.mkdir()
    (d / "keep.txt").write_text("x", encoding="utf-8")
    with pytest.raises(FileExistsError):
        create_new_map(d, NewMapSpec(name="m"))


def test_至少两阵营(tmp_path: Path):
    with pytest.raises(ValueError):
        NewMapSpec(factions=1)


def test_CLI_new_端到端(tmp_path: Path, capsys):
    """rwrmap new <dir> 生成 + 自检零错误，退出码 0。"""
    from rwrmap.cli.main import main

    d = tmp_path / "my_map"
    code = main(["new", str(d), "--factions", "2", "--size", "1024"])
    out = capsys.readouterr().out
    assert code == 0
    assert "自检通过" in out
    assert {p.name for p in d.iterdir()} >= {
        "objects.svg", "map_config.xml", "terrain.cfg", "terrain5_heightmap.png",
    }


def test_CLI_new_拒绝非空目录(tmp_path: Path):
    from rwrmap.cli.main import main

    d = tmp_path / "occupied"
    d.mkdir()
    (d / "x.txt").write_text("x", encoding="utf-8")
    with pytest.raises(SystemExit):
        main(["new", str(d)])
