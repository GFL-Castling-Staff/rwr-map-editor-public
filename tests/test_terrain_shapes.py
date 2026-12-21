import pytest
from PIL import Image

from rwrmap.core.bake import bake, bake_splat
from rwrmap.core.editing import EditSession
from rwrmap.core.commands import RemoveObject
from rwrmap.core.objects_svg import ObjectsSvg
from rwrmap.core.terrain_shapes import create_shape, SetShapeValue
from rwrmap.core.svg_document import SvgDocument
from rwrmap.ui.rasterize import QtSvgRasterizer
from tests.test_ui_preview import qapp, map_dir

POINTS = [(200, 200), (600, 200), (600, 600), (200, 600)]


def test_缺高度源烘焙不覆盖原PNG(qapp, map_dir, tmp_path):
    before = map_dir.heightmap.path.read_bytes()
    result = bake(map_dir, QtSvgRasterizer(), size=64)
    assert map_dir.heightmap.path.read_bytes() == before
    assert not any(p.name == "terrain5_heightmap.png" for p in result.written)
    assert any("保留原高度图" in s for s in result.warnings)


def test_新height层保留底图和纯插入并可多次撤销重做(qapp, map_dir):
    session = EditSession(map_dir.load_objects())
    before = session.objects.document.to_bytes()
    first = create_shape(session, map_dir, "height", POINTS, 200)
    one = session.objects.document.to_bytes()
    second = create_shape(session, map_dir, "height", [(700,700),(900,700),(900,900)], 100)
    two = session.objects.document.to_bytes()
    session.execute(SetShapeValue(first, 180))
    session.execute(RemoveObject(second))
    assert ObjectsSvg.from_bytes(session.objects.document.to_bytes()).object_by_id(second) is None
    session.undo()
    session.undo()
    assert session.objects.document.to_bytes() == two
    session.undo()
    assert session.objects.document.to_bytes() == one
    session.undo()
    assert session.objects.document.to_bytes() == before
    assert session.objects.layer_by_path(("height",)) is None
    assert not session.objects.document.root.xpath('//*[@data-rwrmap-terrain]')
    for _ in range(4):
        session.redo()
    reloaded = ObjectsSvg.from_bytes(session.objects.document.to_bytes())
    assert reloaded.object_by_id(first).element.get("data-rwrmap-value") == "180"
    assert reloaded.object_by_id(second) is None
    assert not session.objects.document.root.xpath(f'//*[@id="{second}"]')


def test_未保存预览与正式烘焙像素一致且外部保留原高程(qapp, map_dir, tmp_path):
    session = EditSession(map_dir.load_objects())
    original_svg = map_dir.objects_svg_path.read_bytes()
    create_shape(session, map_dir, "height", POINTS, 200)
    raw = session.objects.document.to_bytes()
    preview = bake(map_dir, QtSvgRasterizer(), svg_bytes=raw, dry_run=True,
                   keep_intermediates=True).intermediates["terrain5_heightmap.png"]
    assert map_dir.objects_svg_path.read_bytes() == original_svg
    assert preview.getpixel((100,100)) == 200
    with Image.open(map_dir.heightmap.path) as original:
        assert preview.getpixel((20,20)) == original.getpixel((20,20))
    session.save()
    result = bake(map_dir, QtSvgRasterizer(), out_dir=tmp_path / "baked")
    with Image.open(next(p for p in result.written if "heightmap" in p.name)) as saved:
        assert saved.tobytes() == preview.tobytes()
    from rwrmap.core.terrain_mesh import make_height_sampler, build_terrain_mesh
    sample = make_height_sampler(map_dir, heightmap=preview)
    assert sample(400, 400) == pytest.approx(200 * map_dir.terrain.max_height / 255)
    assert build_terrain_mesh(map_dir, heightmap=preview) is not None


def test_撤销后新分支不带幽灵形状(map_dir):
    session = EditSession(map_dir.load_objects())
    create_shape(session, map_dir, "height", POINTS, 200)
    session.undo()
    create_shape(session, map_dir, "height", POINTS, 80)
    assert len(session.objects.document.root.xpath('//*[@data-rwrmap-terrain]')) == 1
    assert b'data-rwrmap-value="200"' not in session.objects.document.to_bytes()


@pytest.mark.parametrize("points,value", [([],128), ([(1,1),(2,2),(3,3)],128),
    ([(-1,20),(30,20),(30,40)],128), (POINTS,256)])
def test_非法形状不改文件(map_dir, points, value):
    session = EditSession(map_dir.load_objects())
    before = session.objects.document.to_bytes()
    with pytest.raises(ValueError):
        create_shape(session, map_dir, "height", points, value)
    assert session.objects.document.to_bytes() == before


def test_Qt逐点绘制Enter完成Esc取消与预览(qapp, map_dir):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from rwrmap.ui.preview_window import PreviewWindow
    from rwrmap.ui.edit_tool import world_to_scene
    window = PreviewWindow(map_dir, size=64)
    window.show()
    qapp.processEvents()
    panel = window.terrain_shapes
    try:
        panel.begin_draw()
        panel.value.setValue(200)
        for point in POINTS:
            pixel = window.view.mapFromScene(world_to_scene(*point))
            QTest.mouseClick(window.view.viewport(), Qt.LeftButton, pos=pixel)
        assert len(panel.points) == 4
        QTest.keyClick(window.view, Qt.Key_Return)
        assert panel.list.count() == 1
        panel.refresh_preview()
        assert window._live_heightmap.getpixel((100,100)) == 200
        assert window._height_sampler(400,400) == pytest.approx(200 * map_dir.terrain.max_height / 255)
        before_node = window.session.objects.document.to_bytes()
        start = window.view.mapFromScene(world_to_scene(200, 200))
        end = window.view.mapFromScene(world_to_scene(250, 250))
        QTest.mousePress(window.view.viewport(), Qt.LeftButton, pos=start)
        QTest.mouseMove(window.view.viewport(), end)
        QTest.mouseRelease(window.view.viewport(), Qt.LeftButton, pos=end)
        assert window.session.objects.document.to_bytes() != before_node
        assert panel.timer.isActive()
        window.session.undo()
        assert window.session.objects.document.to_bytes() == before_node
        panel.begin_draw()
        QTest.keyClick(window.view, Qt.Key_Escape)
        assert not panel.drawing and panel.list.count() == 1
        window.session.undo()
        panel.refresh_preview()
        assert panel.list.count() == 0
        with Image.open(map_dir.heightmap.path) as original:
            assert window._live_heightmap.tobytes() == original.tobytes()
    finally:
        panel.timer.stop()
        window.close()

@pytest.mark.parametrize('negate', [False, True])
def test_alpha底图不重复模糊且按配方反相(qapp, map_dir, negate):
    from rwrmap.core.map_dir import MapDirectory
    raw = map_dir.objects_svg_path.read_text(encoding='utf-8')
    declaration = '''<g inkscape:groupmode="layer" inkscape:label="materials" id="m">
      <rect id="mat" x="3000" y="0" width="2" height="2"><desc>index=1; texture=grass.png; alpha=terrain5_alpha_grass.png;</desc></rect></g>'''
    map_dir.objects_svg_path.write_text(raw.replace('</svg>', declaration + '</svg>'), encoding='utf-8')
    mask = Image.new('L', (256,256), 40)
    mask.paste(210, (20, 0, 21, 256))  # 远离形状的窄线不能被再次模糊。
    mask.save(map_dir.path / 'terrain5_alpha_grass.png')
    (map_dir.path / 'process.bat').write_text('convert _rwr_alpha_grass.png -alpha extract -gaussian-blur 2x2 ' + ('-negate ' if negate else '') + 'terrain5_alpha_grass.png\n', encoding='utf-8')
    map_dir = MapDirectory.load(map_dir.path)
    session = EditSession(map_dir.load_objects())
    oid = create_shape(session, map_dir, 'alpha_grass', POINTS, 128)
    result = bake(map_dir, QtSvgRasterizer(), size=256, dry_run=True, keep_intermediates=True, svg_bytes=session.objects.document.to_bytes())
    output = result.intermediates['terrain5_alpha_grass.png']
    assert output.getpixel((20,20)) == 210
    assert output.getpixel((19,20)) == 40
    expected = 20 if negate else 148
    assert abs(output.getpixel((100,100)) - expected) <= 1
    session.execute(RemoveObject(oid))
    restored = bake(map_dir, QtSvgRasterizer(), size=256, dry_run=True, keep_intermediates=True, svg_bytes=session.objects.document.to_bytes())
    assert restored.intermediates['terrain5_alpha_grass.png'].tobytes() == mask.tobytes()


def test_现有变换height图层只插入形状可撤销(qapp, map_dir):
    raw = map_dir.objects_svg_path.read_bytes().replace(b'</svg>', b'<g inkscape:groupmode="layer" inkscape:label="height" id="height" transform="translate(20,40)"><rect x="-20" y="-40" width="2048" height="2048" fill="#333333"/></g></svg>')
    map_dir.objects_svg_path.write_bytes(raw)
    session = EditSession(map_dir.load_objects())
    create_shape(session, map_dir, 'height', POINTS, 200)
    result = bake(map_dir, QtSvgRasterizer(), dry_run=True, keep_intermediates=True, svg_bytes=session.objects.document.to_bytes())
    image = result.intermediates['terrain5_heightmap.png']
    assert image.getpixel((100,100)) == 200
    assert image.getpixel((20,20)) == 51
    session.undo()
    assert session.objects.document.to_bytes() == raw


def test_烘焙后撤销可恢复原PNG并在新分支保留原基线(qapp, map_dir):
    from rwrmap.ui.preview_window import PreviewWindow
    window = PreviewWindow(map_dir, size=64)
    panel = window.terrain_shapes
    before = map_dir.heightmap.path.read_bytes()
    try:
        create_shape(window.session, map_dir, 'height', POINTS, 200)
        panel.save_bake()
        assert map_dir.heightmap.path.read_bytes() != before
        window.session.undo()
        panel.save_bake()
        assert map_dir.heightmap.path.read_bytes() == before
        create_shape(window.session, map_dir, 'height', [(700,700),(900,700),(900,900)], 80, baseline_pngs=panel.original_pngs)
        panel.refresh_preview()
        with Image.open(map_dir.heightmap.path) as original:
            assert window._live_heightmap.getpixel((100,100)) == original.getpixel((100,100))
    finally:
        panel.timer.stop()
        window.close()


def test_原生无title地形路径修改触发预览(qapp, map_dir):
    from rwrmap.ui.preview_window import PreviewWindow
    from rwrmap.core.commands import MoveObject
    raw = map_dir.objects_svg_path.read_bytes().replace(b'</svg>', b'<g inkscape:groupmode="layer" inkscape:label="height" id="h"><path id="native" d="M 400,400 L 1200,400 L 1200,1200 L 400,1200 Z" fill="#cccccc"/></g></svg>')
    map_dir.objects_svg_path.write_bytes(raw)
    window = PreviewWindow(map_dir, size=64)
    panel = window.terrain_shapes
    try:
        assert panel.list.count() == 1
        panel.refresh_preview()
        assert window._live_heightmap.getpixel((100,100)) == 204
        window.session.execute(MoveObject('native', 600, 0))
        assert panel.timer.isActive()
        panel.refresh_preview()
        assert window._live_heightmap.getpixel((100,100)) == 0
    finally:
        panel.timer.stop()
        window.close()


def test_仅新增一层源仍重打包四通道(qapp, map_dir):
    from rwrmap.core.map_dir import MapDirectory
    raw = map_dir.objects_svg_path.read_bytes().replace(b'</svg>', b'<g inkscape:groupmode="layer" inkscape:label="alpha_grass" id="a"><rect width="2048" height="2048" fill="white"/></g></svg>')
    map_dir.objects_svg_path.write_bytes(raw)
    for name, value in [('grass',10),('sand',20),('asphalt',30),('road',40)]:
        Image.new('L', (64,64), value).save(map_dir.path / f'terrain5_alpha_{name}.png')
    map_dir = MapDirectory.load(map_dir.path)
    result = bake(map_dir, QtSvgRasterizer(), size=64, dry_run=True, keep_intermediates=True)
    assert result.intermediates['terrain5_combined_alpha.png'].getpixel((32,32)) == (255,20,30,215)


def test_已编辑源缺配方会阻断保存(qapp, map_dir):
    from rwrmap.ui.preview_window import PreviewWindow
    from rwrmap.core.commands import MoveObject
    raw = map_dir.objects_svg_path.read_bytes().replace(b'</svg>', b'<g inkscape:groupmode="layer" inkscape:label="alpha_custom" id="a"><path id="native" d="M 400,400 L 1200,400 L 1200,1200 Z" fill="white"/></g></svg>')
    map_dir.objects_svg_path.write_bytes(raw)
    (map_dir.path / 'process.bat').write_text('convert _rwr_height.png -resize 257x257 terrain5_heightmap.png\n', encoding='utf-8')
    window = PreviewWindow(map_dir, size=64)
    panel = window.terrain_shapes
    try:
        window.session.execute(MoveObject('native', 10, 0))
        panel.save_bake()
        assert '未配置本次修改的遮罩' in panel.message.text()
        assert map_dir.objects_svg_path.read_bytes() == raw
    finally:
        panel.timer.stop()
        window.close()


def test_默认combined按声明顺序忽略死文件(qapp, map_dir):
    from rwrmap.core.map_dir import MapDirectory
    from rwrmap.core.bake import load_recipe
    names = ['grass', 'wheat', 'burned_ground', 'road']
    declaration = '<g inkscape:groupmode="layer" inkscape:label="materials" id="m">'
    for index, name in enumerate(names, 1):
        declaration += f'<rect id="m{index}" x="3000" width="2" height="2"><desc>index={index};texture={name}.png;alpha=terrain5_alpha_{name}.png;</desc></rect>'
        Image.new('L', (64,64), index * 20).save(map_dir.path / f'terrain5_alpha_{name}.png')
    declaration += '</g>'
    raw = map_dir.objects_svg_path.read_text(encoding='utf-8')
    map_dir.objects_svg_path.write_text(raw.replace('</svg>', declaration + '</svg>'), encoding='utf-8')
    for dead in ['sand', 'asphalt']:
        Image.new('L', (64,64), 250).save(map_dir.path / f'terrain5_alpha_{dead}.png')
    map_dir = MapDirectory.load(map_dir.path)
    assert load_recipe(map_dir).combines[0].inputs == [f'terrain5_alpha_{name}.png' for name in names]
    result = bake(map_dir, QtSvgRasterizer(), size=64, dry_run=True, keep_intermediates=True)
    assert result.intermediates['terrain5_combined_alpha.png'].getpixel((32,32)) == (20,40,60,175)


def test_自闭合空height层可连续追加删除与撤销(map_dir):
    raw = map_dir.objects_svg_path.read_bytes().replace(b'</svg>', b'<g inkscape:groupmode="layer" inkscape:label="height" id="h" /></svg>')
    map_dir.objects_svg_path.write_bytes(raw)
    session = EditSession(map_dir.load_objects())
    first = create_shape(session, map_dir, 'height', POINTS, 100)
    second = create_shape(session, map_dir, 'height', POINTS, 200)
    parsed = ObjectsSvg.from_bytes(session.objects.document.to_bytes())
    assert parsed.object_by_id(first) is not None and parsed.object_by_id(second) is not None
    session.execute(RemoveObject(first))
    assert ObjectsSvg.from_bytes(session.objects.document.to_bytes()).object_by_id(first) is None
    for _ in range(3): session.undo()
    assert session.objects.document.to_bytes() == raw
    for _ in range(3): session.redo()
    assert ObjectsSvg.from_bytes(session.objects.document.to_bytes()).object_by_id(second) is not None

@pytest.mark.parametrize('metadata', ['<title>native arc</title>', '<desc>height=2;</desc>'])
def test_带元数据原生圆弧不可降级节点但可无损移动(qapp, map_dir, metadata):
    from rwrmap.core.commands import MoveObject, EditPathNodes, CommandError
    from rwrmap.core.edit_controller import EditController
    d = 'M 400,400 A 100,100 0 0 1 600,600 L 400,600 Z'
    layer = f'<g inkscape:groupmode="layer" inkscape:label="height" id="h"><path id="arc" d="{d}">{metadata}</path></g>'
    raw = map_dir.objects_svg_path.read_text(encoding='utf-8').replace('</svg>', layer + '</svg>')
    map_dir.objects_svg_path.write_text(raw, encoding='utf-8')
    session = EditSession(map_dir.load_objects())
    controller = EditController(session)
    assert controller.path_nodes('arc') == []
    assert controller.path_handles('arc') == []
    before = session.objects.document.to_bytes()
    with pytest.raises(CommandError, match='不能无损编辑节点'):
        session.execute(EditPathNodes('arc', []))
    assert session.objects.document.to_bytes() == before
    session.execute(MoveObject('arc', 10, 20))
    obj = session.objects.object_by_id('arc')
    assert obj.element.get('d') == d
    assert obj.local_transform.e == 20 and obj.local_transform.f == 40
    session.undo()
    assert session.objects.document.to_bytes() == before


def test_关闭自动更新后拖节点不触发预览且可手动刷新(qapp, map_dir):

    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from rwrmap.ui.preview_window import PreviewWindow
    from rwrmap.ui.edit_tool import world_to_scene
    window = PreviewWindow(map_dir, size=64)
    window.show()
    qapp.processEvents()
    panel = window.terrain_shapes
    try:
        panel.begin_draw()
        panel.value.setValue(200)
        for point in POINTS:
            QTest.mouseClick(window.view.viewport(), Qt.LeftButton,
                             pos=window.view.mapFromScene(world_to_scene(*point)))
        QTest.keyClick(window.view, Qt.Key_Return)
        assert panel.refresh_preview()
        panel.auto_preview.setChecked(False)
        assert panel.refresh_button.isVisibleTo(panel)
        start = window.view.mapFromScene(world_to_scene(200, 200))
        end = window.view.mapFromScene(world_to_scene(250, 250))
        QTest.mousePress(window.view.viewport(), Qt.LeftButton, pos=start)
        QTest.mouseMove(window.view.viewport(), end)
        QTest.mouseRelease(window.view.viewport(), Qt.LeftButton, pos=end)
        assert not panel.timer.isActive() and panel.preview_stale
        QTest.mouseClick(panel.refresh_button, Qt.LeftButton)
        assert not panel.preview_stale
        cached = len(panel._raster_cache)
        assert cached >= 1
        panel.auto_preview.setChecked(True)
        assert not panel.refresh_button.isVisibleTo(panel)
    finally:
        panel.timer.stop()
        window.close()
