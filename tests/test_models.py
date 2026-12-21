import json
from pathlib import Path

import pytest
from PIL import Image

from tests.test_ui_preview import qapp, map_dir
from rwrmap.core.asset_index import AssetIndex
from rwrmap.core.models import (MeshLibrary, cache_key, discover_roots, packages_dir,
                                 read_parts, resolve_template)
from rwrmap.core.scene3d import BoxInstance
from rwrmap.ui.model_batches import ModelBatches
from rwrmap.ui.preview_window import PreviewWindow


@pytest.fixture
def resources(tmp_path):
    game = tmp_path / "game"
    pkg = game / "media/packages/vanilla"
    (pkg / "models").mkdir(parents=True)
    (pkg / "textures").mkdir()
    mesh = pkg / "models/test.mesh"
    mesh.write_bytes(b"fixture")
    image = Image.new("RGBA", (8, 4), "red")
    image.paste("blue", (4, 0, 8, 4))
    image.save(pkg / "textures/test.png")
    lib = MeshLibrary(AssetIndex.from_roots([pkg.parent]), tmp_path / "cache")
    lib.cache.mkdir()
    vertices = [(x, y, 0, 0, 0, 1, x, y) for x, y in [(0, 0), (1, 0), (0, 1)]]
    (lib.cache / (cache_key(mesh) + ".json")).write_text(json.dumps([[vertices, [0, 1, 2]]]))
    return lib, mesh, game


def test_自动发现与图集(resources, monkeypatch):
    lib, mesh, game = resources
    monkeypatch.setenv("RWR_ROOT", str(game))
    assert discover_roots() == [packages_dir(game)]
    assert packages_dir(mesh.parent.parent) == packages_dir(game / "media")
    assert lib.texture("TEST.png", "1 0 2 1").getpixel((1, 0)) == (0, 0, 255, 255)
    assert lib.texture("../test.png") is None
    with pytest.raises(ValueError):
        lib.texture("test.png", "9 0 2 1")
    key = cache_key(mesh)
    mesh.write_bytes(b"changed input")
    assert cache_key(mesh) != key


def test_继承与循环处理():
    t = {"x": {"base_template": "y", "mesh_name": "x"},
         "y": {"base_template": "x", "mesh_name": "y", "texture0": "y.png"}}
    assert resolve_template("x", t)["texture0"] == "y.png"
    assert resolve_template("x", t)["mesh_name"] == "x"


def test_非法索引不可提交给渲染器(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text(json.dumps([[[[1]*8], [1, 2, 3]]]))
    with pytest.raises(ValueError):
        read_parts(path)


def test_实例复用选择移动与回退(qapp, resources):
    lib, mesh, game = resources
    batch = ModelBatches(lib)
    boxes = [BoxInstance("prop", (i, 4, 5), (3, 2, 1), object_id=str(i)) for i in range(3)]
    desc = {str(i): {"template": "test" if i < 2 else "missing"} for i in range(3)}
    batch.build(boxes, desc, {"test": {"texture0": "test.png"}})
    assert batch.count == 2 and batch.fallback.count == 1
    assert batch.missing.keys() == {"2"}
    assert len(batch.draws) == 1 and batch.draws[0]["texture"]
    table = batch.draws[0]["instances"]
    assert table.boxes[0].center == (0, 3, 5)
    batch.select({"1"})
    assert table._highlight == {1}
    before = bytes(table._raw)
    batch.offset({"1"}, 3, 2)
    assert bytes(table._raw) != before
    batch.offset({"1"}, 0, 0)
    assert bytes(table._raw) == before
    batch.build(boxes[:1], desc, {})
    assert batch.count == 1 and not batch.missing


def test_切换资源根不改变地图(qapp, map_dir, resources, monkeypatch):
    lib, mesh, game = resources
    monkeypatch.setenv("RWRMAP_MODEL_CACHE", str(lib.cache))
    w = PreviewWindow(map_dir, size=64)
    try:
        w.set_package_roots([packages_dir(game)])
        w.view_box.setCurrentIndex(1)
        assert w.model_library.assets.mesh_file("test") == mesh
        assert not w._view3d.errors()
        w.show_models.setChecked(False)
        assert not w._view3d.bridge.modelDraws
        assert not w.session.dirty
    finally:
        w.close()


def test_转换进程异常不会中断窗口(resources, monkeypatch):
    import subprocess
    lib, mesh, _ = resources
    mesh.write_bytes(b"new version")
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess([], 1, b"", b""))
    lib.prepare([mesh])
    assert mesh in lib.errors and mesh not in lib.parts


def test_异常贴图只影响自己的材质(qapp, resources, monkeypatch):
    lib, _, _ = resources
    original = lib.texture

    def texture(name, cell):
        if name == "bad.png":
            raise Image.DecompressionBombError("oversize")
        return original(name, cell)

    monkeypatch.setattr(lib, "texture", texture)
    batch = ModelBatches(lib)
    boxes = [BoxInstance("prop", (i, 4, 5), (3, 2, 1), object_id=k)
             for i, k in enumerate(["bad", "test"])]
    batch.build(boxes, {k: {"template": k} for k in ("bad", "test")},
                {k: {"mesh_name": "test", "texture0": k + ".png"} for k in ("bad", "test")})
    assert batch.count == 2 and len(batch.draws) == 2
    assert batch.draws[0]["texture"] is None and batch.draws[1]["texture"] is not None
