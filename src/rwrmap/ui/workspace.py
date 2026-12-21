"""桌面入口：显式选图、快照恢复和关闭前确认。"""

from pathlib import Path

from PySide6.QtCore import QLockFile, QStandardPaths, Qt
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox, QDialog, QVBoxLayout, QLabel, QPushButton

from rwrmap.core.map_dir import MapDirectory
from rwrmap.core.recovery import Recovery
from rwrmap.ui.resources import default_roots, settings
from rwrmap.ui.accessibility import identify


def choose_map():
    roots = default_roots()
    prefs = settings()
    dialog = QDialog()
    dialog.setWindowTitle("RWR 地图编辑器")
    dialog.setMinimumWidth(500)
    layout = QVBoxLayout(dialog)
    layout.setSpacing(14)
    layout.setContentsMargins(24, 24, 24, 24)
    title = QLabel("打开地图")
    title.setStyleSheet("font-size: 22px; font-weight: bold")
    layout.addWidget(title)
    hint = QLabel("选择含 objects.svg 的地图文件夹。建议先打开工作副本。")
    layout.addWidget(hint)
    status = QLabel()
    status.setTextFormat(Qt.PlainText)
    status.setWordWrap(True)
    layout.addWidget(status)
    result = []
    last = prefs.value("lastMap", "")

    def refresh():
        status.setText("资源根目录\n" + ("\n".join(map(str, roots)) or "未找到原版，可添加目录或以占位体预览。"))

    def select(folder):
        if not folder:
            return
        path = Path(folder)
        if not (path / "objects.svg").is_file():
            QMessageBox.warning(dialog, "地图目录无效", "所选目录中没有 objects.svg。")
            return
        result.append(path)
        dialog.accept()

    def add_root():
        from rwrmap.core.models import packages_dir
        folder = QFileDialog.getExistingDirectory(dialog, "选择游戏安装目录或 media/packages")
        if folder:
            try:
                p = packages_dir(folder)
            except (ValueError, OSError) as error:
                QMessageBox.warning(dialog, "目录无效", str(error))
                return
            if p not in roots:
                roots.insert(0, p)
                prefs.setValue("packages", [str(r) for r in roots])
            refresh()

    def button(name, text, action):
        b = QPushButton(text)
        identify(b, "start." + name, text)
        b.setMinimumHeight(34)
        b.clicked.connect(action)
        layout.addWidget(b)
        return b

    refresh()
    button("resources", "添加资源目录…", add_root)
    if last and Path(last).is_dir():
        button("recent", f"最近打开 · {Path(last).name}", lambda: select(last)).setToolTip(last)
    button("open", "选择地图文件夹…", lambda: select(
        QFileDialog.getExistingDirectory(dialog, "打开地图", last))).setDefault(True)
    dialog.exec()
    return (result[0], roots) if result else (None, roots)


def start(path=None, roots=None, *, smoke=False):
    from rwrmap.ui.preview_window import PreviewWindow, force_d3d11
    force_d3d11()
    app = QApplication.instance() or QApplication([])
    if path is None:
        path, roots = choose_map()
        if not path:
            return 0
    if roots is None:
        roots = default_roots()
    try:
        m = MapDirectory.load(path)
        folder = Path(QStandardPaths.writableLocation(QStandardPaths.GenericDataLocation))
        recovery = Recovery(folder / "rwrmap/recovery", m.objects_svg_path)
        recovered = None
        if not smoke:
            recovery.path.parent.mkdir(parents=True, exist_ok=True)
            lock = QLockFile(str(recovery.path.with_suffix(".lock")))
            lock.setStaleLockTime(0)
            if not lock.tryLock(0):
                QMessageBox.warning(None, "地图已打开", "此地图已有编辑窗口，请回到该窗口或打开另一个副本。")
                return 2
            try:
                candidate = recovery.load()
            except (ValueError, OSError) as error:
                QMessageBox.warning(None, "快照与磁盘不一致", str(error))
                recovery = None
            else:
                if candidate is not None:
                    answer = QMessageBox.question(None, "恢复未保存编辑",
                        "发现上次未保存的 SVG 快照。是否在窗口中恢复？选否仅打开磁盘版本，保留原快照。",
                        QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel, QMessageBox.Yes)
                    if answer == QMessageBox.Cancel:
                        return 0
                    if answer == QMessageBox.Yes:
                        recovered = candidate
                    else:
                        recovery = None
        window = PreviewWindow(m, package_roots=roots, recovered=recovered)
        if recovered is not None:
            recovery.validate_base(window._saved_svg)
    except Exception as error:
        if smoke:
            raise
        QMessageBox.critical(None, "无法打开地图", str(error))
        return 2
    if smoke:
        import json
        window.view_box.setCurrentIndex(1)
        app.processEvents()
        errors = window._view3d.errors()
        print(json.dumps({"qml": errors, "models": window.model_status.text()}))
        window.close()
        return 2 if errors or (window.model_library and window.model_library.errors) else 0
    settings().setValue("lastMap", str(Path(path).resolve()))
    window.enable_recovery(recovery)
    window.show()
    return app.exec()
