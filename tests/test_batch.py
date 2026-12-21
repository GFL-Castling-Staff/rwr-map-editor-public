import json

import pytest
from PIL import Image
from tests.test_ui_preview import qapp, map_dir
from rwrmap.core.batch import execute, BatchError
from rwrmap.cli.main import main
from rwrmap.ui.rasterize import QtSvgRasterizer


def run(m, *ops, **kw):
    return execute(m, {"version": 1, "operations": list(ops)}, **kw)


def test_查询修改撤销重做与幂等(map_dir):
    ops = [{"op": "query", "ids": ["bld"]}, {"op": "select", "ids": ["bld"]},
           {"op": "move", "dx": 1, "dy": 2}, {"op": "undo"}, {"op": "redo"},
           {"op": "query", "ids": ["bld"]}, {"op": "status"}, {"op": "check"}]
    reply = run(map_dir, *ops)
    original = reply["results"][0]["items"][0]["center"]
    assert reply["results"][5]["items"][0]["center"] == pytest.approx([original[0]+1, original[1]+2])
    assert reply["results"][6]["dirty"] and reply["dry_run"]
    assert "report" in reply["results"][7]
    again = run(map_dir, *ops)
    assert again["result_sha256"] == reply["result_sha256"] != reply["source_sha256"]


def test_批放置和导出(map_dir, tmp_path):
    palette = run(map_dir, {"op": "palette"})["results"][0]["items"]
    item = next(p for p in palette if p["kind"] == "vehicle")
    out = tmp_path / "result"
    reply = run(map_dir, {"op": "place", "source": item["source"], "points": [[120, 120], [150, 150]]},
                {"op": "status"}, out=out)
    ids = reply["results"][0]["created"]
    assert len(set(ids)) == 2 and reply["results"][1]["selection"] == sorted(ids)
    assert (out / "objects.svg").is_file() and not reply["dry_run"]
    assert all(not map_dir.load_objects().object_by_id(oid) for oid in ids)
    with pytest.raises(BatchError, match="输出"):
        run(map_dir, out=out)


def test_操作失败整批丢弃(map_dir, tmp_path):
    out = tmp_path / "result"
    before = map_dir.objects_svg_path.read_bytes()
    with pytest.raises(BatchError) as error:
        run(map_dir, {"op": "select", "ids": ["bld"]}, {"op": "move", "dx": 1, "dy": 1},
            {"op": "select", "ids": ["not_an_id"]}, out=out)
    assert error.value.index == 2 and not out.exists()
    assert before == map_dir.objects_svg_path.read_bytes()
    with pytest.raises(BatchError):
        run(map_dir, out=map_dir.path / "forbidden")


def test_批量烘焙原图不变(qapp, map_dir, tmp_path):
    out = tmp_path / "result"
    before = map_dir.heightmap.path.read_bytes()
    req = {"version": 1, "bake": True, "operations": [
        {"op": "polygon", "layer": "height", "points": [[20,20],[20,600],[600,600]], "value": 110},
        {"op": "brush", "points": [[512,512]], "radius": 10, "value": 254}]}
    reply = execute(map_dir, req, out=out, rasterizer=QtSvgRasterizer())
    assert "terrain5_heightmap.png" in reply["images"]
    with Image.open(out / "terrain5_heightmap.png") as image:
        assert image.getpixel((128, 128)) == 254
    assert map_dir.heightmap.path.read_bytes() == before


@pytest.mark.parametrize("req", [
    {"version": 2, "operations": []},
    {"version": 1, "operations": [], "source_sha256": "stale"},
    {"version": 1, "operations": [{"op": "move", "dx": 4, "dy": 1}]},
    {"version": 1, "operations": [{"op": "query", "typo": 0}]},
    {"version": 1, "operations": [{"op": "select", "ids": ["bld","bld"]}]},
    {"version": 1, "operations": [{"op": "brush", "points": [[0,1]], "radius": 1, "value": 999}]},
])
def test_错误始终有机器可读结果(map_dir, tmp_path, capsys, req):
    path = tmp_path / "job.json"
    path.write_text(json.dumps(req))
    assert main(["batch", str(map_dir.path), str(path)]) == 2
    reply = json.loads(capsys.readouterr().out)
    assert not reply["ok"] and reply["error"]["code"]


def test_重复字段不得静默覆盖选择(map_dir, tmp_path, capsys):
    request = tmp_path / "job.json"
    request.write_text('{"version":1,"operations":[{"op":"select","ids":["missing"],"ids":["bld"]},{"op":"delete"}]}')
    out = tmp_path / "out"
    assert main(["batch", str(map_dir.path), str(request), "--out", str(out)]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "duplicate_key"
    assert not out.exists()
