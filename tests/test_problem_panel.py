import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from rwrmap.core.commands import RemoveDescEntry, SetDescEntry  # noqa: E402
from rwrmap.core.edit_controller import EditController  # noqa: E402
from rwrmap.core.editing import EditSession  # noqa: E402
from rwrmap.core.map_dir import MapDirectory  # noqa: E402
from rwrmap.core.rules import ERROR, check_map  # noqa: E402
from rwrmap.ui.problem_panel import ProblemPanel  # noqa: E402

SVG = """<?xml version="1.0" encoding="UTF-8" standalone="no"?>
<svg
   xmlns="http://www.w3.org/2000/svg"
   xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"
   width="2048"
   height="2048"
   id="root">
  <g
     inkscape:groupmode="layer"
     inkscape:label="layer1"
     id="layer-1">
    <rect x="200" y="200" width="20" height="20" id="car"
       transform="matrix(1,0,0,1,0,0)"><desc>type = vehicle;
tag = truck;</desc></rect>
    <rect x="400" y="200" width="20" height="20" id="bush"><desc>template = bush0;</desc></rect>
  </g>
</svg>
"""
TERRAIN_CFG = "MaxHeight 25\nPageWorldX 1024\nPageWorldZ 1024\n"


@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def panel(qapp, tmp_path: Path) -> ProblemPanel:
    root = tmp_path / "packages"
    (root / "vanilla" / "models").mkdir(parents=True)
    (root / "vanilla" / "models" / "bush0.mesh").write_bytes(b"x")
    (root / "vanilla" / "vehicles").mkdir(parents=True)
    (root / "vanilla" / "vehicles" / "humvee.vehicle").write_text("<x/>")

    d = root / "mymod" / "maps" / "m1"
    d.mkdir(parents=True)
    (d / "objects.svg").write_text(SVG, encoding="utf-8")
    (d / "terrain.cfg").write_text(TERRAIN_CFG)

    map_dir = MapDirectory.load(d)
    controller = EditController(session=EditSession(objects=map_dir.load_objects()))
    return ProblemPanel(controller, map_dir)


def _flush(panel: ProblemPanel) -> None:
    """跳过去抖，立刻跑增量校验。"""
    panel._timer.stop()
    panel._run_incremental()


def _rules(panel: ProblemPanel) -> set[str]:
    return {f.rule_id for f in panel.findings}


# 即时出现 / 即时消失


def test_编辑引入错误后即时出现(panel: ProblemPanel):
    panel.run_full()
    assert "vehicle_key_unresolved" not in _rules(panel)

    panel._controller.session.execute(
        SetDescEntry("car", "key", "根本没有这个.vehicle")
    )
    _flush(panel)
    assert "vehicle_key_unresolved" in _rules(panel)
    assert panel.counts()[ERROR] >= 1


def test_修好之后即时消失(panel: ProblemPanel):
    session = panel._controller.session
    session.execute(SetDescEntry("car", "key", "根本没有这个.vehicle"))
    _flush(panel)
    assert "vehicle_key_unresolved" in _rules(panel)

    session.execute(SetDescEntry("car", "key", "humvee.vehicle"))
    _flush(panel)
    assert "vehicle_key_unresolved" not in _rules(panel)


def test_撤销也会让问题消失(panel: ProblemPanel):
    session = panel._controller.session
    session.execute(SetDescEntry("car", "key", "不存在.vehicle"))
    _flush(panel)
    assert "vehicle_key_unresolved" in _rules(panel)

    session.undo()
    _flush(panel)
    assert "vehicle_key_unresolved" not in _rules(panel)


def test_增量校验用内存里的未保存改动(panel: ProblemPanel):
    """**不能让规则引擎自己去读磁盘**——那样改完问题不会消失，因为查的是旧文件。"""
    session = panel._controller.session
    session.execute(SetDescEntry("bush", "template", "哪儿都没有的模板"))
    _flush(panel)
    assert "template_undefined" in _rules(panel)
    # 磁盘上的文件还是原样
    assert "哪儿都没有的模板" not in panel._map_dir.objects_svg_path.read_text("utf-8")


def test_删除物件会带走它的问题(panel: ProblemPanel):
    from rwrmap.core.commands import RemoveObject

    session = panel._controller.session
    session.execute(SetDescEntry("bush", "template", "不存在的东西"))
    _flush(panel)
    assert "template_undefined" in _rules(panel)

    session.execute(RemoveObject("bush"))
    _flush(panel)
    assert "template_undefined" not in _rules(panel)


# 增量的范围


def test_增量只查受影响的物件(panel: ProblemPanel):
    """两个物件各有问题，改其中一个不该动到另一个的结论。"""
    session = panel._controller.session
    session.execute(SetDescEntry("car", "key", "缺的甲.vehicle"))
    session.execute(SetDescEntry("bush", "template", "缺的乙"))
    _flush(panel)
    assert {"vehicle_key_unresolved", "template_undefined"} <= _rules(panel)

    session.execute(SetDescEntry("car", "key", "humvee.vehicle"))
    _flush(panel)
    # 只修好了 car，bush 的问题必须还在
    assert "vehicle_key_unresolved" not in _rules(panel)
    assert "template_undefined" in _rules(panel)


def test_文件级规则不参与增量(panel: ProblemPanel):
    """缺文件、splat 层数、id 重复这些跟单个物件无关，增量模式整条跳过。"""
    # map_directory 规则产出的 finding 用的是各自的 issue.code
    file_level = {"missing_required_file", "missing_heightmap", "missing_init_match"}
    report = check_map(
        panel._map_dir,
        scope_ids={"car"},
        objects=panel._controller.session.objects,
    )
    assert not (file_level & {f.rule_id for f in report.findings})

    full = check_map(panel._map_dir, objects=panel._controller.session.objects)
    assert file_level & {f.rule_id for f in full.findings}


def test_全量校验会带上文件级问题(panel: ProblemPanel):
    panel.run_full()
    assert "missing_required_file" in _rules(panel)
    assert any(f.element_id is None for f in panel.findings)


def test_增量不会丢掉全量发现的文件级问题(panel: ProblemPanel):
    panel.run_full()
    before = {f.rule_id for f in panel.findings if not f.element_id}
    panel._controller.session.execute(RemoveDescEntry("car", "tag"))
    _flush(panel)
    assert {f.rule_id for f in panel.findings if not f.element_id} == before


# 定位


def test_点一条问题会请求定位(panel: ProblemPanel):
    seen: list[str] = []
    panel.locate_requested.connect(seen.append)
    panel._controller.session.execute(SetDescEntry("bush", "template", "缺失"))
    _flush(panel)

    item = next(
        panel.tree.topLevelItem(i)
        for i in range(panel.tree.topLevelItemCount())
        if panel.tree.topLevelItem(i).data(0, __import__("PySide6.QtCore",
            fromlist=["Qt"]).Qt.UserRole)
    )
    panel._on_activated(item)
    assert seen == ["bush"]


def test_编辑会去抖不立即跑(panel: ProblemPanel):
    """连续拖拽会连着提交多条命令，每条都查一遍纯属浪费。"""
    panel._controller.session.execute(SetDescEntry("car", "key", "缺的.vehicle"))
    assert panel._timer.isActive()
    assert "vehicle_key_unresolved" not in _rules(panel)  # 还没跑
    _flush(panel)
    assert "vehicle_key_unresolved" in _rules(panel)
