import pytest

from tests.test_models import qapp, resources
from tests.test_render_model import layer, make, rect
from rwrmap.core.asset_index import AssetIndex
from rwrmap.core.models import MeshLibrary, atlas_bounds, resolve_template
from rwrmap.core.render_model import build_scene, rebuild_shapes, template_index
from rwrmap.core.scene3d import BoxInstance, build_scene3d
from rwrmap.ui.model_batches import ModelBatches
from rwrmap.ui.scenery_batches import SceneryBatches
from rwrmap.ui.view3d import DrawList


def test_图集矩形与格内留边(resources):
    lib, *_ = resources
    assert atlas_bounds((2048, 2048), rect="0.125 0.125 0.25 0.3125") == (256, 256, 512, 640)
    assert atlas_bounds((1024, 1024), "0 4 8 8 0.0078125 0.03125") == (1, 516, 127, 636)
    assert atlas_bounds((1024, 1024), "1 0 2 2 0.015625") == (520, 8, 1016, 504)
    assert lib.texture("test.png", rect="0.5 0 1 1").getpixel((0, 0)) == (0, 0, 255, 255)
    for invalid in ("nan 0 1 1", "0 0 1.1 1", "1 0 .2 .2", "0 0 0 0"):
        with pytest.raises(ValueError):
            atlas_bounds((8, 4), rect=invalid)


def test_只从场景移除样品且不按界外位置误删():
    objects = make(layer("materials", rect("sample", "template = tree1;"),
                         rect("tree", "name = tree1; type = tree;")),
                   layer("layer1", rect("placed", "material = tree1;", x=-300)))
    scene = build_scene(objects)
    rebuild_shapes(scene, objects, ["sample", "tree", "placed"])
    assert [p.object_id for p in scene.shapes] == ["placed"]
    assert template_index(objects)["tree1"]["type"] == "tree"
    assert objects.object_by_id("sample") is not None


def test_间接引用和矩形单独合批(qapp, resources):
    lib, *_ = resources
    t = {"alias": {"mesh_template": "red"},
         "red": {"mesh_name": "test", "texture0": "test.png", "texture0_rect": "0 0 .5 1"},
         "blue": {"base_template": "red", "texture0_rect": ".5 0 1 1"}}
    assert resolve_template("alias", t)["mesh_name"] == "test"
    props = ModelBatches(lib)
    boxes = [BoxInstance("prop", (2, 1, 2), (1, 2, 1), object_id=i) for i in ("alias", "blue")]
    props.build(boxes, {i: {"template": i} for i in t}, t)
    assert len(props.draws) == 2 and props.count == 2
    assert props.draws[0]["texture"] != props.draws[1]["texture"]


def test_新增道具保留建筑树木实例与高亮(qapp, resources):
    lib, *_ = resources
    batches = {}
    draws = DrawList(None)
    for kind in ("tree", "building"):
        item = BoxInstance(kind, (10, 3, 5), (10, 6, 8), object_id=kind)
        sc = SceneryBatches(lib)
        sc.build([item], {kind: {"roof_type": "elevated"}}, {}, None)
        sc.select({kind})
        assert len(sc.draws) >= 2
        assert all(t._highlight for t in sc.tables.values())
        old_positions = {t: bytes(t._raw) for t in sc.tables.values()}
        sc.offset({kind}, 2, 3)
        assert all(bytes(t._raw) != original for t, original in old_positions.items())
        sc.offset({kind}, 0, 0)
        assert all(bytes(t._raw) == original for t, original in old_positions.items())
        batches[kind] = sc
    draws.sync(batches, {})
    old = list(draws.rows)
    removed = []
    draws.rowsRemoved.connect(lambda *args: removed.append(args))
    batches["prop"] = ModelBatches(lib)
    prop = BoxInstance("prop", (1, 1, 3), (1, 1, 1), object_id="id")
    batches["prop"].build([prop], {"id": {"template": "test"}}, {})
    draws.sync(batches, {})
    assert not removed and draws.rows[:-1] == old
    draws.sync(batches, {"tree": False})
    assert not removed and not draws.rows[0]["shown"]
    draws.sync(batches, {})
    assert draws.rows[0]["shown"]
    draws.sync({}, {})
    assert draws.rowCount() == 0


def test_同根资源按地图所属包优先(resources):
    lib, mesh, _ = resources
    other = mesh.parent.parent.parent / "zzz"
    (other / "models").mkdir(parents=True)
    (other / "textures").mkdir()
    (other / "models/test.mesh").write_bytes(b"mod")
    (other / "textures/test.png").write_bytes(b"mod")
    preferred = MeshLibrary(AssetIndex.for_map(other), lib.cache)
    assert preferred.textures["test.png"].parent.parent == other
    assert preferred.assets.mesh_file("test").parent.parent == other
    assert AssetIndex.for_map(mesh.parent.parent).mesh_file("test") == mesh


def test_地图外辅助点仍保留在平面图():
    scene = build_scene(make(layer("layer3", rect("marker", "height = 30;", x=-120))))
    assert scene.shapes[0].object_id == "marker"
    assert not build_scene3d(scene).solids
