"""地形编辑器跨视图选择、输入和反馈回归，全部写入临时地图。"""

import pytest

from tests.test_ui_preview import qapp, map_dir, _click_on
from PySide6.QtCore import Qt
from PySide6.QtGui import QAccessible, QVector3D
from PySide6.QtTest import QTest

from rwrmap.ui.preview_window import PreviewWindow
from rwrmap.core.terrain_shapes import create_shape

POINTS = [(200, 200), (600, 200), (600, 600), (200, 600)]


@pytest.fixture
def window(qapp, map_dir):
    w = PreviewWindow(map_dir, size=64)
    w.resize(1100, 680)
    w.show()
    w.terrain_shapes.parentWidget().show()
    qapp.processEvents()
    yield w
    w.terrain_shapes.timer.stop()
    w.close()
    w.deleteLater()
    qapp.processEvents()


def select_shape(w):
    oid = create_shape(w.session, w.map_dir, "height", POINTS, 240)
    w.terrain_shapes.list.setCurrentRow(0)
    assert w.controller.selection == {oid}
    return oid


def test_跨视图更换对象不能误改旧形状(window, qapp):
    p = window.terrain_shapes
    oid = select_shape(window)
    window.view_box.setCurrentIndex(1)
    qapp.processEvents()
    _click_on(window, window._view3d.rootObject(), "bld")
    window.view_box.setCurrentIndex(0)
    assert window.controller.selection == {"bld"}
    assert p.list.currentRow() == -1 and p.selected_id() is None
    assert not p.apply_button.isEnabled() and not p.delete_button.isEnabled()
    before = window.session.objects.document.to_bytes()
    p.apply_value()
    p.delete_shape()
    assert window.session.objects.document.to_bytes() == before
    QTest.mouseClick(p.list.viewport(), Qt.LeftButton, pos=p.list.visualItemRect(p.list.item(0)).center())
    assert window.controller.selection == {oid}
    window.controller.select([oid, "bld"])
    assert p.selected_id() is None
    window.controller.select([oid])
    assert p.list.currentRow() == 0 and p.delete_button.isEnabled()


def test_越界保留完整输入且阻止提交(window):
    p = window.terrain_shapes
    select_shape(window)
    before = window.session.objects.document.to_bytes()
    p.value.selectAll()
    QTest.keyClicks(p.value, "999")
    assert p.value.text() == "999" and "255" in p.description.text()
    assert not p.apply_button.isEnabled()
    p.apply_value()
    assert window.session.objects.document.to_bytes() == before
    p.value.selectAll()
    QTest.keyClicks(p.value, "0")
    p.apply_button.click()
    assert p.value.text() == "0"
    window.session.undo()
    assert p.value.text() == "240"
    window.session.redo()
    assert p.value.text() == "0"


def test_按ID定位保留视角且不写图(window, qapp):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QInputDialog, QLineEdit

    def locate(text):
        found = []
        def submit():
            dialog = qapp.activeModalWidget()
            if isinstance(dialog, QInputDialog):
                found.append(dialog.findChild(QLineEdit, "editor.find.id") is not None)
                dialog.setTextValue(text)
                dialog.accept()
        QTimer.singleShot(0, submit)
        window._find_object()
        assert found == [True]

    before = window.session.objects.document.to_bytes()
    locate(" bld ")
    assert window.controller.selection == {"bld"}
    locate("missing")
    assert window.controller.selection == {"bld"} and "找不到" in window.statusBar().currentMessage()
    window.view_box.setCurrentIndex(1)
    window.camera_box.setCurrentIndex(2)
    locate("")
    root = window._view3d.rootObject()
    x, y = window.session.objects.object_by_id("bld").world_center
    assert root.property("pivotCenter") == QVector3D(x, window._height_sampler(x, y), y)
    assert root.property("orbitDistance") == 80.0
    assert before == window.session.objects.document.to_bytes()


def test_视角保留缩放和平移并可重置(window):
    window.view_box.setCurrentIndex(1)
    window.camera_box.setCurrentIndex(1)
    root = window._view3d.rootObject()
    pivot = QVector3D(134, 0, 270)
    root.setProperty("pivotCenter", pivot)
    root.setProperty("orbitDistance", 81.0)
    window.camera_box.setCurrentIndex(2)
    assert root.property("pivotCenter") == pivot
    root.setProperty("orbitYaw", 17.0)
    window.camera_box.setCurrentIndex(1)
    assert root.property("orbitDistance") == 81.0
    window.view_box.setCurrentIndex(0)
    window._view3d_stale = True
    window.view_box.setCurrentIndex(1)
    root = window._view3d.rootObject()
    assert root.property("pivotCenter") == pivot
    assert root.property("orbitDistance") == 81.0
    window.camera_box.setCurrentIndex(2)
    assert root.property("orbitYaw") == 17.0
    window.reset_view()
    assert root.property("pivotCenter") != pivot


def test_绘制错误可见且取消清除状态(window, qapp):
    p = window.terrain_shapes
    p.begin_draw()
    p.add_point(POINTS[0])
    QTest.keyClick(window.view, Qt.Key_Return)
    qapp.processEvents()
    assert p.drawing and "三个不同" in p.message.text()
    assert "1 点" in p.mode.text() and "Esc" in p.mode.text()
    assert p.message.visibleRegion().boundingRect() == p.message.rect()
    assert p.value.accessibleName() and p.list.objectName()
    for widget in (p.mode, p.message, p.preview_status):
        interface = QAccessible.queryAccessibleInterface(widget)
        assert interface.text(QAccessible.Name) == widget.text()
    assert not p.bake_button.isEnabled()
    QTest.keyClick(window.view, Qt.Key_Escape)
    assert not p.drawing and "三个不同" not in p.message.text()


def test_形状定位与节点数值输入可撤销(window):
    from rwrmap.ui.terrain_node_dialog import TerrainNodeDialog

    p = window.terrain_shapes
    oid = select_shape(window)
    window.controller.select(["bld"])
    p.search.setText(oid)
    QTest.keyClick(p.search, Qt.Key_Return)
    assert p.selected_id() == oid and p.nodes_button.isEnabled()
    assert oid in QAccessible.queryAccessibleInterface(window.selection_status).text(QAccessible.Name)
    before = window.session.objects.document.to_bytes()
    dialog = TerrainNodeDialog(p, oid)
    dialog.show()
    window.controller.snap.grid_enabled = True
    for bad in ("", "nan", "inf", "-1", "9999", "280.5"):
        dialog.x.setText(bad)
        dialog.accept()
        assert dialog.error.text() and dialog.isVisible()
        assert window.session.objects.document.to_bytes() == before
    dialog.x.setText("280")
    dialog.y.setText("340")
    dialog.accept()
    assert dialog.result() == TerrainNodeDialog.Accepted
    assert window.controller.path_nodes(oid)[0][1] == pytest.approx((280, 340))
    window.session.undo()
    assert window.session.objects.document.to_bytes() == before
    window.session.redo()
    assert window.controller.path_nodes(oid)[0][1] == pytest.approx((280, 340))


def test_保存重开与未保存标记(window):
    from PIL import Image
    from rwrmap.core.map_dir import MapDirectory

    p = window.terrain_shapes
    oid = select_shape(window)
    assert window.isWindowModified()
    assert p.refresh_preview()
    pixels = window._live_heightmap.tobytes()
    p.save_bake()
    assert not window.isWindowModified()
    reopened = MapDirectory.load(window.map_dir.path)
    assert reopened.load_objects().object_by_id(oid).element.get("data-rwrmap-value") == "240"
    with Image.open(reopened.heightmap.path) as image:
        assert pixels == image.tobytes()
    window.session.undo()
    assert window.isWindowModified()
    window.session.redo()
    assert not window.isWindowModified()


def test_绘制中越界无法生成形状或误保存(window):
    p = window.terrain_shapes
    p.begin_draw()
    for point in POINTS:
        p.add_point(point)
    p.value.setText("999")
    QTest.keyClick(window.view, Qt.Key_Return)
    assert p.drawing and not p.list.count() and not window.isWindowModified()
    window.edit_check.setChecked(False)
    assert not p.drawing and not p.points
    assert p.bake_button.isEnabled()


def test_节点弹窗过期后拒绝移动(window, qapp):
    from rwrmap.ui.terrain_node_dialog import TerrainNodeDialog

    oid = select_shape(window)
    qapp.processEvents()
    label = window.selection_status
    assert label.visibleRegion().boundingRect() == label.rect()
    dialog = TerrainNodeDialog(window.terrain_shapes, oid)
    dialog.x.setText("260")
    window.controller.select(["bld"])
    before = window.session.objects.document.to_bytes()
    dialog.accept()
    assert "已改变" in dialog.error.text()
    assert before == window.session.objects.document.to_bytes()
    window.controller.select([oid])
    window.controller.move_path_node(oid, dialog.nodes[0][0], 5, 0)
    before = window.session.objects.document.to_bytes()
    dialog.accept()
    assert before == window.session.objects.document.to_bytes()
    dialog.reject()
