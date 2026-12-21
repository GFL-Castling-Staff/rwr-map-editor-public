from pathlib import Path

import pytest

from rwrmap.core.asset_index import AssetIndex, normalize_vehicle_key


def _packages(tmp_path: Path) -> Path:
    """造一个两包的 media/packages：vanilla 提供资源，mymod 只有地图。"""
    root = tmp_path / "packages"
    vanilla = root / "vanilla"
    (vanilla / "models").mkdir(parents=True)
    (vanilla / "models" / "bush5.mesh").write_bytes(b"x")
    (vanilla / "static_objects").mkdir()
    (vanilla / "static_objects" / "security_fence.static_object").write_text("<x/>")
    (vanilla / "vehicles").mkdir()
    (vanilla / "vehicles" / "humvee.vehicle").write_text("<x/>")
    (vanilla / "factions").mkdir()
    (vanilla / "factions" / "common.resources").write_text(
        '<resources><vehicle key="special_cargo_vehicle1.vehicle" /></resources>',
        encoding="utf-8",
    )
    (root / "mymod" / "maps" / "m1").mkdir(parents=True)
    return root


def test_索引收齐三类来源(tmp_path: Path):
    index = AssetIndex.from_roots([_packages(tmp_path)])
    assert index.mesh_package("bush5") == "vanilla"
    assert index.mesh_package("security_fence") == "vanilla"  # static_object 也算
    assert index.vehicle_package("humvee.vehicle") == "vanilla"


def test_阵营资源里声明的载具也算数(tmp_path: Path):
    """漏掉 factions/*.resources 会把 special_cargo_vehicle1 这类误判为不存在"""
    index = AssetIndex.from_roots([_packages(tmp_path)])
    assert index.vehicle_package("special_cargo_vehicle1.vehicle") == "vanilla"


@pytest.mark.parametrize(
    "raw,want",
    [
        ("humvee", "humvee.vehicle"),
        ("humvee.vehicle", "humvee.vehicle"),
        ("vehicles/Humvee.vehicle", "humvee.vehicle"),
        # 多写一层后缀是真错误，规范化时不能顺手"修好"，否则就漏报了
        ("sdkfz251.vehicle.vehicle", "sdkfz251.vehicle.vehicle"),
    ],
)
def test_载具key规范化(raw: str, want: str):
    assert normalize_vehicle_key(raw) == want


def test_没有vanilla的根目录判为不完整(tmp_path: Path):
    """创意工坊的 mod 根目录里只有 mod 自己，据此下"资源不存在"的结论全是误报。"""
    root = _packages(tmp_path)
    only_mod = tmp_path / "workshop"
    (only_mod / "mymod" / "models").mkdir(parents=True)
    (only_mod / "mymod" / "models" / "own.mesh").write_bytes(b"x")

    assert AssetIndex.from_roots([root]).complete
    partial = AssetIndex.from_roots([only_mod])
    assert not partial.complete and not partial.empty
    assert AssetIndex.from_roots([only_mod, root]).complete


def test_按地图反推包根目录(tmp_path: Path):
    root = _packages(tmp_path)
    index = AssetIndex.for_map(root / "mymod")
    assert index.roots == (root,)
    assert index.mesh_package("bush5") == "vanilla"
