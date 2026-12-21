import difflib
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QComboBox, QLineEdit  # noqa: E402

from rwrmap.core.edit_controller import EditController  # noqa: E402
from rwrmap.core.editing import EditSession  # noqa: E402
from rwrmap.core.object_schema import (  # noqa: E402
    DEFAULT_FIELDS,
    SCHEMAS,
    FieldSpec,
    fields_for,
    validate_field,
)
from rwrmap.core.objects_svg import ObjectsSvg  # noqa: E402
from rwrmap.ui.property_panel import PropertyPanel, entry_kind  # noqa: E402

# 四种 desc 形态齐活：键值 / 无值标志 / 注释 / 自由文本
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
tag = truck;
no_collision_side1;
# 别动我;
这是一段注记</desc></rect>
  </g>
  <g
     inkscape:groupmode="layer"
     inkscape:label="bases.default"
     id="layer-bases">
    <rect x="400" y="200" width="20" height="20" id="hq"
       inkscape:label="#rect_base"><desc>name = 总部;
faction_index = 1;</desc></rect>
  </g>
</svg>
"""


@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def panel(qapp, tmp_path: Path) -> PropertyPanel:
    path = tmp_path / "objects.svg"
    path.write_text(SVG, encoding="utf-8")
    session = EditSession(objects=ObjectsSvg.load(path))
    controller = EditController(session=session)
    return PropertyPanel(controller)


def _select(panel: PropertyPanel, object_id: str) -> None:
    panel._controller.select([object_id])
    panel.refresh()


def _rows(panel: PropertyPanel) -> list[tuple[str, str, str]]:
    table = panel.table
    return [
        (
            table.item(r, 0).text(),
            table.item(r, 1).text(),
            table.item(r, 2).text(),
        )
        for r in range(table.rowCount())
    ]


def _field(panel: PropertyPanel, label: str):
    from PySide6.QtWidgets import QFormLayout

    for row in range(panel.form_layout.rowCount()):
        item = panel.form_layout.itemAt(row, QFormLayout.LabelRole)
        if item and item.widget().text() == label:
            return panel.form_layout.itemAt(row, QFormLayout.FieldRole).widget()
    raise AssertionError(f"表单里没有「{label}」")


# ※ 字段清单是数据


def test_字段清单是数据不写死在UI里():
    source = Path("src/rwrmap/ui/property_panel.py").read_text(encoding="utf-8")
    for key in ("faction_index", "roof_elevation", "separator_at_start"):
        assert key not in source, f"{key} 属于 schema，不该硬编码在 UI 里"
    assert "fields_for" in source


def test_按类别取字段清单():
    assert any(f.key == "faction_index" for f in fields_for("base"))
    assert any(f.key == "tag" for f in fields_for("vehicle"))
    # 别名：隐形墙沿用墙的清单
    assert fields_for("wall_invisible") == SCHEMAS["wall"]
    assert fields_for("没这个类别") == DEFAULT_FIELDS


def test_朝向不是desc键():

    heading = next(f for f in fields_for("vehicle") if f.key == "heading")
    assert heading.source == "transform"


# 四种 desc 形态


def test_四种形态都列出来(panel: PropertyPanel):
    _select(panel, "car")
    kinds = [row[2] for row in _rows(panel)]
    assert kinds == ["键值", "键值", "标志", "注释", "自由文本"]


def test_注释与自由文本不可编辑(panel: PropertyPanel):
    from PySide6.QtCore import Qt

    _select(panel, "car")
    for row in range(panel.table.rowCount()):
        if panel.table.item(row, 2).text() in ("注释", "自由文本"):
            assert not (panel.table.item(row, 0).flags() & Qt.ItemIsEditable)


def test_编辑后四种形态一个不少(panel: PropertyPanel):

    _select(panel, "car")
    _field(panel, "载具标签").setText("tank")
    _field(panel, "载具标签").editingFinished.emit()

    text = panel._object().desc.to_text()
    assert "tag = tank" in text
    assert "no_collision_side1" in text
    assert "# 别动我" in text
    assert "这是一段注记" in text


def test_删除条目不碰注释(panel: PropertyPanel):
    _select(panel, "car")
    _field(panel, "载具标签").setText("")
    _field(panel, "载具标签").editingFinished.emit()
    text = panel._object().desc.to_text()
    assert "tag" not in text.split("\n")[1]
    assert "# 别动我" in text and "这是一段注记" in text


# 表单 ↔ 条目表 双向同步


def test_改表单条目表跟着变(panel: PropertyPanel):
    _select(panel, "hq")
    _field(panel, "基地名").setText("前哨")
    _field(panel, "基地名").editingFinished.emit()
    assert ("name", "前哨", "键值") in _rows(panel)


def test_改条目表表单跟着变(panel: PropertyPanel):
    _select(panel, "hq")
    row = next(r for r, item in enumerate(_rows(panel)) if item[0] == "name")
    panel.table.item(row, 1).setText("哨站")
    assert _field(panel, "基地名").text() == "哨站"


def test_下拉字段(panel: PropertyPanel):
    _select(panel, "hq")
    widget = _field(panel, "可占领")
    assert isinstance(widget, QComboBox)
    widget.setCurrentText("0")
    assert panel._object().desc.get("capturable") == "0"


def test_改朝向走旋转命令(panel: PropertyPanel):
    _select(panel, "car")
    widget = _field(panel, "朝向（度）")
    assert isinstance(widget, QLineEdit)
    widget.setText("90")
    widget.editingFinished.emit()
    assert panel._controller.session.undo_label == "旋转物件"
    from rwrmap.core.edit_controller import effective_heading

    assert effective_heading(panel._object()) == pytest.approx(90)


def test_朝向填非数字要提示(panel: PropertyPanel):
    _select(panel, "car")
    seen = []
    panel.edited.connect(seen.append)
    widget = _field(panel, "朝向（度）")
    widget.setText("往东")
    widget.editingFinished.emit()
    assert seen and "数字" in seen[-1]
    assert not panel._controller.session.can_undo


# 最小 diff 与撤销


def test_改faction_index的diff最小(panel: PropertyPanel, tmp_path: Path):

    original = panel._controller.session.objects.document.raw
    _select(panel, "hq")
    _field(panel, "归属阵营").setText("2")
    _field(panel, "归属阵营").editingFinished.emit()

    after = panel._controller.session.objects.document.to_bytes()
    diff = [
        line
        for line in difflib.unified_diff(
            original.decode().splitlines(), after.decode().splitlines(), lineterm="", n=0
        )
        if line[:1] in "+-" and line[:3] not in ("+++", "---")
    ]
    assert len(diff) == 2, diff
    assert "faction_index = 2" in diff[1]


def test_属性编辑可撤销(panel: PropertyPanel):
    original = panel._controller.session.objects.document.raw
    _select(panel, "hq")
    _field(panel, "基地名").setText("改过了")
    _field(panel, "基地名").editingFinished.emit()
    panel._controller.session.undo()
    assert panel._controller.session.objects.document.to_bytes() == original


def test_多选时不给编辑(panel: PropertyPanel):
    panel._controller.select(["car", "hq"])
    panel.refresh()
    assert panel.object_id is None
    assert not panel.form_box.isEnabled()
    assert "2 个" in panel.header.text()


def _assets(tmp_path: Path):
    from rwrmap.core.asset_index import AssetIndex

    root = tmp_path / "packages"
    (root / "vanilla" / "vehicles").mkdir(parents=True)
    (root / "vanilla" / "vehicles" / "humvee.vehicle").write_text("<x/>")
    return AssetIndex.from_roots([root])


def test_key存在时提示来自哪个包(tmp_path: Path):
    spec = next(f for f in fields_for("vehicle") if f.key == "key")
    issue = validate_field(spec, "humvee.vehicle", _assets(tmp_path))
    assert issue.level == "info" and "vanilla" in issue.message


def test_key不存在时报错(tmp_path: Path):
    spec = next(f for f in fields_for("vehicle") if f.key == "key")
    issue = validate_field(spec, "没这个.vehicle", _assets(tmp_path))
    assert issue.level == "error"


def test_索引不完整时不下结论(tmp_path: Path):

    from rwrmap.core.asset_index import AssetIndex

    root = tmp_path / "workshop"
    (root / "mod" / "vehicles").mkdir(parents=True)
    (root / "mod" / "vehicles" / "own.vehicle").write_text("<x/>")
    spec = next(f for f in fields_for("vehicle") if f.key == "key")
    issue = validate_field(spec, "humvee.vehicle", AssetIndex.from_roots([root]))
    assert issue.level == "info" and "--packages" in issue.message


def test_只有需要校验的字段才查(tmp_path: Path):
    assert validate_field(FieldSpec("tag", "标签"), "truck", _assets(tmp_path)) is None


def test_条目形态判定():
    from rwrmap.core.desc import parse_desc

    entries = parse_desc("a = 1; flag_x; # 注释; 一段 中文 注记").entries
    assert [entry_kind(e) for e in entries] == ["pair", "flag", "comment", "note"]
