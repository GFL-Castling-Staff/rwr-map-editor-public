import pytest
from tests.test_ui_preview import qapp, map_dir
from rwrmap.core.recovery import Recovery, atomic_write
from rwrmap.ui.preview_window import PreviewWindow


def test_复制后粘贴一组可整组撤销(qapp, map_dir):
    w = PreviewWindow(map_dir, size=64)
    try:
        w.controller.select(["bld", "spawn_v"])
        before = w.session.objects.document.to_bytes()
        assert w._copy_objects()
        w._paste_objects()
        assert len(w.controller.selection) == 2 and "bld" not in w.controller.selection
        after = w.session.objects.document.to_bytes()
        assert after != before
        assert w.session.history_labels == (["粘贴物件"], [])
        w._history(undo=True)
        assert w.session.objects.document.to_bytes() == before
        w._history(undo=False)
        assert w.session.objects.document.to_bytes() == after
        assert w._save()
        assert map_dir.load_objects().object_by_id("copy_1") is not None
    finally:
        w.close()


def test_快照恢复不直接回写且支持保存(qapp, map_dir, tmp_path):
    recovery = Recovery(tmp_path / "state", map_dir.objects_svg_path)
    before = map_dir.objects_svg_path.read_bytes()
    w = PreviewWindow(map_dir, size=64)
    w.enable_recovery(recovery)
    w.controller.select(["bld"])
    w.controller.move_selection(3, 4)
    assert w._snapshot_timer.isActive()
    w._snapshot()
    saved = recovery.load()
    assert saved != before == map_dir.objects_svg_path.read_bytes()
    w._interactive = False
    w.recovery = None
    w.close()
    restored = PreviewWindow(map_dir, size=64, recovered=saved)
    restored.enable_recovery(recovery)
    assert restored.isWindowModified()
    assert restored._save() and not restored.isWindowModified()
    assert map_dir.objects_svg_path.read_bytes() == saved
    assert map_dir.objects_svg_path.with_suffix(".svg.bak").read_bytes() == before
    assert not recovery.path.exists()
    restored.close()


def test_外部改动不被覆盖(qapp, map_dir, tmp_path):
    w = PreviewWindow(map_dir, size=64)
    w.controller.select(["bld"])
    w.controller.move_selection(1, 1)
    recovery = Recovery(tmp_path / "state", map_dir.objects_svg_path)
    recovery.save(w._saved_svg, w.session.objects.document.to_bytes())
    disk = w._saved_svg + b"\n"
    atomic_write(map_dir.objects_svg_path, disk)
    assert not w._save()
    assert map_dir.objects_svg_path.read_bytes() == disk
    with pytest.raises(ValueError, match="保留快照"):
        recovery.load()
    assert recovery.path.exists()
    w.close()


def test_原子替换失败时保留旧版本(tmp_path, monkeypatch):
    from pathlib import Path
    dest = tmp_path / "objects.svg"
    dest.write_bytes(b"original")
    def fail(*args):
        raise OSError("busy")
    monkeypatch.setattr(Path, "replace", fail)
    with pytest.raises(OSError):
        atomic_write(dest, b"new")
    assert dest.read_bytes() == b"original"
    assert list(tmp_path.iterdir()) == [dest]


def test_其他窗口不能删除或覆盖快照(map_dir, tmp_path):
    first = Recovery(tmp_path, map_dir.objects_svg_path)
    second = Recovery(tmp_path, map_dir.objects_svg_path)
    disk = map_dir.objects_svg_path.read_bytes()
    first.save(disk, disk + b" ")
    second.clear()
    assert first.load() == disk + b" "
    with pytest.raises(ValueError):
        second.save(disk, disk + b"  ")
    assert first.load() == disk + b" "


def test_确认期间的外部变化不覆盖(qapp, map_dir, monkeypatch):
    w = PreviewWindow(map_dir, size=64)
    w.controller.select(["bld"])
    w.controller.move_selection(1, 1)
    external = w._saved_svg + b" "
    def confirmed():
        map_dir.objects_svg_path.write_bytes(external)
        return True
    monkeypatch.setattr(w, "_confirm_wall_overshoots", confirmed)
    assert not w._save()
    assert map_dir.objects_svg_path.read_bytes() == external
    assert w.isWindowModified()
    w.close()


def test_烘焙失败整批回滚且保留未保存状态(qapp, map_dir, monkeypatch):
    from rwrmap.core import recovery
    from rwrmap.core.height_paint import paint
    w = PreviewWindow(map_dir, size=64)
    before = map_dir.heightmap.path.read_bytes()
    svg = map_dir.objects_svg_path.read_bytes()
    paint(w.session, map_dir, [(200, 200)], 8, 234)
    original = recovery.atomic_write
    def fail(path, data):
        if path == map_dir.objects_svg_path:
            raise OSError("busy")
        original(path, data)
    monkeypatch.setattr(recovery, "atomic_write", fail)
    w.terrain_shapes.save_bake()
    assert w.isWindowModified() and "busy" in w.terrain_shapes.message.text()
    assert map_dir.heightmap.path.read_bytes() == before
    assert map_dir.objects_svg_path.read_bytes() == svg
    assert not map_dir.objects_svg_path.with_suffix(".svg.bak").exists()
    w.close()


def test_地形图外部冲突拒绝提交(qapp, map_dir):
    from rwrmap.core.height_paint import paint
    w = PreviewWindow(map_dir, size=64)
    paint(w.session, map_dir, [(200, 200)], 8, 234)
    from PIL import Image
    Image.new("L", (257, 257), 77).save(map_dir.heightmap.path)
    external = map_dir.heightmap.path.read_bytes()
    w.terrain_shapes.save_bake()
    assert w.isWindowModified() and "外部修改" in w.terrain_shapes.message.text()
    assert map_dir.heightmap.path.read_bytes() == external
    w.close()


def test_恢复确认期间外部变化拒绝新基线(map_dir, tmp_path):
    recovery = Recovery(tmp_path, map_dir.objects_svg_path)
    before = map_dir.objects_svg_path.read_bytes()
    recovery.save(before, before + b" ")
    restored = Recovery(tmp_path, map_dir.objects_svg_path)
    assert restored.load() == before + b" "
    map_dir.objects_svg_path.write_bytes(before + b"  ")
    with pytest.raises(ValueError, match="保留快照"):
        restored.validate_base(map_dir.load_objects().document.raw)
    assert restored.path.exists()
