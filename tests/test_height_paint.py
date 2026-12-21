from tests.test_terrain_ux import window, select_shape, POINTS
from tests.test_ui_preview import qapp, map_dir
from rwrmap.core.height_paint import paint, import_png
from rwrmap.core.terrain_shapes import create_shape
from rwrmap.ui.edit_tool import world_to_scene
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PIL import Image
import pytest


def test_笔刷像素及保存重开撤销(window, map_dir):
    p = window.terrain_shapes
    before = map_dir.heightmap.path.read_bytes()
    doc = window.session.objects.document
    original = doc.to_bytes()
    paint(window.session, map_dir, [(200, 200), (600, 200)], 20, 244)
    assert p.timer.isActive()
    assert p.refresh_preview(), p.message.text()
    assert window._live_heightmap.getpixel((100, 50)) == 244
    p.save_bake()
    with Image.open(map_dir.heightmap.path) as img:
        assert img.getpixel((100, 50)) == 244
    from rwrmap.ui.preview_window import PreviewWindow
    from rwrmap.core.map_dir import MapDirectory
    other = PreviewWindow(MapDirectory.load(map_dir.path), size=64)
    try:
        assert other.terrain_shapes.refresh_preview()
        assert other._live_heightmap.tobytes() == window._live_heightmap.tobytes()
    finally:
        other.close()
    window.session.undo()
    assert doc.to_bytes() == original
    p.save_bake()
    assert map_dir.heightmap.path.read_bytes() == before


def test_高度导入在前后矢量之间按顺序合成(window, tmp_path):
    p = window.terrain_shapes
    select_shape(window)
    path = tmp_path / "height.png"
    Image.new("L", (257, 257), 54).save(path)
    p.import_height(path)
    assert p.refresh_preview(), p.message.text()
    assert window._live_heightmap.getextrema() == (54, 54)
    create_shape(window.session, window.map_dir, "height", POINTS, 180)
    assert p.refresh_preview(), p.message.text()
    assert window._live_heightmap.getpixel((100, 100)) == 180
    assert window._live_heightmap.getpixel((0, 0)) == 54
    window.session.undo()
    window.session.undo()
    assert p.refresh_preview()
    assert window._live_heightmap.getpixel((100, 100)) == 240


def test_导入十六位与异常格式(tmp_path):
    path = tmp_path / "height.png"
    Image.new("I;16", (9, 9), 32768).save(path)
    assert import_png(path, 257).getpixel((123, 123))[0] == 128
    for mode, size in [("RGB", (8, 8)), ("L", (8, 9))]:
        Image.new(mode, size).save(path)
        with pytest.raises(ValueError):
            import_png(path, 257)


def test_2D拖动笔刷单步撤销(window):
    p = window.terrain_shapes
    window.reset_view()
    p.brush_button.click()
    assert p.brushing
    p.value.setValue(197)
    a, b = [window.view.mapFromScene(world_to_scene(*point)) for point in POINTS[:2]]
    QTest.mousePress(window.view.viewport(), Qt.LeftButton, pos=a)
    QTest.mouseMove(window.view.viewport(), b)
    QTest.mouseRelease(window.view.viewport(), Qt.LeftButton, pos=b)
    assert p.refresh_preview()
    assert window._live_heightmap.getpixel((100, 50)) == 197
    window.session.undo()
    assert not window.session.dirty
    QTest.keyClick(window.view, Qt.Key_Escape)
    assert not p.brushing


def test_3D地形落笔与相机恢复(window, qapp):
    window.view_box.setCurrentIndex(1)
    qapp.processEvents()
    p = window.terrain_shapes
    p.brush_button.click()
    v = window._view3d
    p.value.setValue(228)
    assert window._begin_3d_drag(v.width()/2, v.height()/2, 0) == 3
    window._update_3d_drag(v.width()*0.6, v.height()/2)
    window._end_3d_drag(True)
    assert p.refresh_preview(), p.message.text()
    assert window._live_heightmap.getpixel((132, 128)) == 228
    assert window.stack.currentWidget() is window._view3d
    window._on_3d_key(Qt.Key_Escape, 0)
    assert not p.brushing
    p.begin_draw()
    qapp.processEvents()
    v = window._view3d
    for x, y in [(0.3, 0.3), (0.6, 0.3), (0.6, 0.6)]:
        assert window._begin_3d_drag(v.width()*x, v.height()*y, 0) == 3
        window._end_3d_drag(False)
    window._on_3d_key(Qt.Key_Return, 0)
    assert not p.drawing and p.selected_id()
    assert window.stack.currentWidget() is window._view3d
    assert not window._view3d.errors()


def test_3D快速连画不跨笔连线(window, qapp):
    window.view_box.setCurrentIndex(1)
    qapp.processEvents()
    panel = window.terrain_shapes
    panel.brush_button.click()
    view = window._view3d
    panel.value.setValue(237)
    for frac in [0.2, 0.3]:
        window._begin_3d_drag(view.width()*frac, view.height()/2, 0)
        if frac == 0.2:
            window._end_3d_drag(False)
    QTest.qWait(310)
    assert window._view3d is view and panel.timer.isActive()
    view.bridge.strokeCanceled.emit()
    assert not panel.points
    window._begin_3d_drag(view.width()*0.8, view.height()/2, 0)
    window._end_3d_drag(False)
    assert panel.refresh_preview()
    assert window._live_heightmap.getpixel((128, 128)) != 237
