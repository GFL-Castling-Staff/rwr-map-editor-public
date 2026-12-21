import difflib
import os
from pathlib import Path

import pytest

from rwrmap.core.asset_index import AssetIndex
from rwrmap.core.edit_controller import EditController
from rwrmap.core.editing import EditSession
from rwrmap.core.objects_svg import ObjectsSvg
from tests.test_placement import SVG
from tests.test_ui_preview import qapp, map_dir


@pytest.fixture
def controller(tmp_path):
    path = tmp_path / "objects.svg"
    path.write_text(SVG, encoding="utf-8")
    return EditController(EditSession(ObjectsSvg.load(path)))


def test_创建连续模板撤销回原字节(controller):
    session = controller.session
    before = session.objects.document.to_bytes()
    first = controller.create_mesh_template("MyBush", "bush5.mesh")
    second = controller.create_mesh_template("MyBush2", "bush0.mesh")
    assert first != second
    after = session.objects.document.to_bytes()
    diff = list(difflib.unified_diff(before.decode().splitlines(), after.decode().splitlines()))
    assert not any(line.startswith("-") and not line.startswith("---") for line in diff)
    assert {"MyBush", "MyBush2"} <= {item.name for item in controller.palette()}
    session.undo()
    assert "MyBush2" not in {item.name for item in controller.palette()}
    session.undo()
    assert session.objects.document.to_bytes() == before
    session.redo()
    session.redo()
    assert session.objects.document.to_bytes() == after


@pytest.mark.parametrize("name,mesh", [
    ("", "bush5.mesh"), ("x;name=y", "bush5.mesh"),
    ("Valid", "bush5.mesh;name=x"), ("Valid", "../bush5.mesh"),
    ("Valid", ".mesh"), ("Valid", "bush5"),
])
def test_非法输入不污染文档(controller, name, mesh):
    before = controller.session.objects.document.to_bytes()
    with pytest.raises(ValueError):
        controller.create_mesh_template(name, mesh)
    assert controller.session.objects.document.to_bytes() == before
    assert not controller.session.can_undo


def test_重名给出原因且不覆盖(controller):
    controller.create_mesh_template("MyBush", "bush5.mesh")
    before = controller.session.objects.document.to_bytes()
    with pytest.raises(ValueError, match="已有"):
        controller.create_mesh_template("mybush", "bush0.mesh")
    assert controller.session.objects.document.to_bytes() == before


def test_新定义不接管已有实例(controller):
    with pytest.raises(ValueError, match="已有物件引用"):
        controller.create_mesh_template("bush0", "bush5.mesh")
    assert not controller.session.dirty


def test_模板名不能遮盖不同内容的同名标题(controller):
    from rwrmap.core.svg_document import SvgDocument
    text = SVG.replace('<desc>template = bush0;</desc>',
                       '<title>MyBush</title><desc>template = bush0;</desc>')
    other = EditController(EditSession(ObjectsSvg(SvgDocument(text.encode()))))
    with pytest.raises(ValueError, match="已有物件引用"):
        other.create_mesh_template("MyBush", "bush5.mesh")


def test_新建地图模板连续放置不进入据点或出生点层(tmp_path):
    from rwrmap.core.new_map import NewMapSpec, _objects_svg
    from rwrmap.core.svg_document import SvgDocument
    session = EditSession(ObjectsSvg(SvgDocument(_objects_svg(NewMapSpec()).encode())))
    controller = EditController(session)
    before = session.objects.document.to_bytes()
    template_id = controller.create_mesh_template("MyBush", "bush5.mesh")
    ids = []
    for x in (100, 200):
        item = next(item for item in controller.palette() if item.name == "MyBush")
        assert item.source_id == template_id
        oid = controller.place_at(item, x, 300, mode="default")
        ids.append(oid)
        obj = session.objects.object_by_id(oid)
        assert obj.layer.path == ("layer1.default",)
        assert obj.element.getparent() is obj.layer.element
        assert obj.world_center == pytest.approx((x, 300))
    after = session.objects.document.to_bytes()
    for _ in range(3):
        session.undo()
    assert session.objects.document.to_bytes() == before
    for _ in range(3):
        session.redo()
    assert session.objects.document.to_bytes() == after
    reloaded = ObjectsSvg(SvgDocument(after))
    assert all(reloaded.object_by_id(oid).layer.path == ("layer1.default",) for oid in ids)


def test_无有效物件层时放置报错不写入(controller):
    controller.create_mesh_template("MyBush", "bush5.mesh")
    before = controller.session.objects.document.to_bytes()
    item = next(i for i in controller.palette() if i.name == "MyBush")
    with pytest.raises(ValueError, match="layer"):
        controller.place_at(item, 100, 100)
    assert controller.session.objects.document.to_bytes() == before


def test_缺少材料层失败不创建(controller):
    from rwrmap.core.svg_document import SvgDocument
    session = EditSession(ObjectsSvg(SvgDocument(SVG.replace('inkscape:label="materials"',
                                                             'inkscape:label="other"').encode())))
    with pytest.raises(ValueError, match="materials"):
        EditController(session).create_mesh_template("MyBush", "bush5.mesh")
    assert not session.dirty


def test_普通分组包裹的材料层不是引擎顶层():
    from rwrmap.core.svg_document import SvgDocument
    text = SVG.replace('<g inkscape:groupmode="layer" inkscape:label="materials"',
                       '<g><g inkscape:groupmode="layer" inkscape:label="materials"')
    text = text.replace('</svg>', '</g></svg>')
    session = EditSession(ObjectsSvg(SvgDocument(text.encode())))
    with pytest.raises(ValueError, match="materials"):
        EditController(session).create_mesh_template("MyBush", "bush5.mesh")
    assert not session.dirty


def test_真实按钮失败后修正创建(controller):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox
    from rwrmap.ui.mesh_template_dialog import MeshTemplateDialog

    app = QApplication.instance() or QApplication([])
    dialog = MeshTemplateDialog(controller, AssetIndex(mesh_files={"bush5": Path("bush5.mesh")}))
    dialog.show()
    button = dialog.buttons.button(QDialogButtonBox.Ok)
    QTest.mouseClick(button, Qt.LeftButton)
    assert "模板名" in dialog.error_label.text()
    assert not controller.session.dirty
    QTest.keyClicks(dialog.name_edit, "MyBush")
    QTest.mouseClick(button, Qt.LeftButton)
    assert dialog.result() == QDialog.Accepted
    assert controller.session.objects.object_by_id(dialog.created_id).name == "MyBush"
    dialog.close()
    app.processEvents()


@pytest.mark.parametrize("typed", ["", "My;Bush", "a=b", "MyBush"])
def test_非法名红框脉冲并在修改后清除(controller, typed):

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QDialogButtonBox
    from rwrmap.ui.mesh_template_dialog import ERROR_COLOR, MeshTemplateDialog

    app = QApplication.instance() or QApplication([])
    controller.create_mesh_template("MyBush", "bush5.mesh")  # 制造重名
    dialog = MeshTemplateDialog(controller, AssetIndex(mesh_files={"bush5": Path("bush5.mesh")}))
    dialog.show()
    QTest.keyClicks(dialog.name_edit, typed)
    QTest.mouseClick(dialog.buttons.button(QDialogButtonBox.Ok), Qt.LeftButton)
    assert dialog.isVisible()
    assert dialog.error_row.isVisible() and dialog.error_label.text()
    assert ERROR_COLOR in dialog.error_label.styleSheet()
    assert dialog.error_field == "name"
    assert ERROR_COLOR in dialog.name_edit.styleSheet()
    assert dialog.mesh_combo.styleSheet() == ""
    assert dialog.pulse_active
    QTest.qWait(1100)
    assert not dialog.pulse_active          # 脉冲是一次性的，不持续闪烁
    assert dialog.error_row.isVisible()     # 提示本身保留到用户修改
    QTest.keyClicks(dialog.name_edit, "X")
    assert not dialog.error_row.isVisible()
    assert dialog.name_edit.styleSheet() == ""
    dialog.close()
    app.processEvents()


def test_模型名错误标红模型框(controller):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QDialogButtonBox
    from rwrmap.ui.mesh_template_dialog import ERROR_COLOR, MeshTemplateDialog

    app = QApplication.instance() or QApplication([])
    dialog = MeshTemplateDialog(controller, AssetIndex(mesh_files={"bush5": Path("bush5.mesh")}))
    dialog.show()
    QTest.keyClicks(dialog.name_edit, "MyBush")
    dialog.mesh_combo.setEditText("")
    QTest.keyClicks(dialog.mesh_combo.lineEdit(), "nope.mesh")
    QTest.mouseClick(dialog.buttons.button(QDialogButtonBox.Ok), Qt.LeftButton)
    assert dialog.error_field == "mesh"
    assert ERROR_COLOR in dialog.mesh_combo.styleSheet()
    assert dialog.name_edit.styleSheet() == ""
    QTest.keyClicks(dialog.mesh_combo.lineEdit(), "x")
    assert not dialog.error_row.isVisible()
    dialog.close()
    app.processEvents()


def test_主窗口按钮创建并随撤销刷新列表(qapp, map_dir):
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QDialogButtonBox
    from rwrmap.ui.preview_window import PreviewWindow

    path = map_dir.path / "objects.svg"
    original = path.read_text(encoding="utf-8")
    start = original.index(">", original.index("<svg")) + 1
    material = ('<g inkscape:groupmode="layer" inkscape:label="materials" id="p8mat">'
                '<rect id="p8ref" x="-200" y="0" width="40" height="40" '
                'inkscape:label="#terrain_layer"><desc>index = 0; texture = dirt.png;'
                '</desc></rect></g>')
    path.write_text(original[:start] + material + original[start:], encoding="utf-8")
    models = map_dir.package_dir / "models"
    models.mkdir()
    (models / "bush5.mesh").write_bytes(b"test filename only")
    from rwrmap.core.asset_index import clear_index_cache
    clear_index_cache()
    window = PreviewWindow(map_dir, size=64)
    observed = []

    def fill_dialog():
        dialog = QApplication.activeModalWidget()
        if dialog is None:
            observed.append("no dialog")
            return
        dialog.name_edit.setText("UiDemoBush")
        dialog.mesh_combo.setCurrentText("bush5.mesh")
        QTest.mouseClick(dialog.buttons.button(QDialogButtonBox.Ok), Qt.LeftButton)
        observed.append(dialog.result())
        dialog.reject()  # 失败时也结束模态循环，让断言报错。

    try:
        window.show()
        QTimer.singleShot(30, fill_dialog)
        QTest.mouseClick(window.palette_panel.create_template_button, Qt.LeftButton)
        assert observed == [1]
        names = lambda: {item.name for item in window.palette_panel._items}
        assert "UiDemoBush" in names()
        from PySide6.QtCore import QMimeData, QPoint, QPointF
        from PySide6.QtGui import QDragEnterEvent, QDropEvent
        from rwrmap.ui.palette_panel import PALETTE_MIME

        window.edit_check.setChecked(True)
        mime = QMimeData()
        index = next(i for i, item in enumerate(window.palette_panel._items)
                     if item.name == "UiDemoBush")
        mime.setData(PALETTE_MIME, str(index).encode())
        enter = QDragEnterEvent(QPoint(100, 100), Qt.CopyAction, mime,
                                Qt.LeftButton, Qt.NoModifier)
        QApplication.sendEvent(window.view.viewport(), enter)
        drop = QDropEvent(QPointF(100, 100), Qt.CopyAction, mime,
                         Qt.LeftButton, Qt.NoModifier)
        QApplication.sendEvent(window.view.viewport(), drop)
        placed = [o for o in window.session.objects.objects
                  if o.desc.get("template") == "UiDemoBush"]
        assert drop.isAccepted() and len(placed) == 1
        assert placed[0].layer.path[0].startswith("layer")
        window.session.undo()  # 先撤销放置，再验证模板本身撤销/重做。
        window.session.undo()
        assert "UiDemoBush" not in names()
        window.session.redo()
        assert "UiDemoBush" in names()
        window.session.undo()
    finally:
        window.close()
        clear_index_cache()
