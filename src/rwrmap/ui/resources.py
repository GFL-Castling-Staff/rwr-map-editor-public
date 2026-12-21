"""资源配置与当前地图的模型覆盖率。手动设置仅保存在本机。"""

from pathlib import Path

from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QPushButton, QVBoxLayout,
)

from rwrmap.core.asset_index import AssetIndex
from rwrmap.core.models import discover_roots, packages_dir
from rwrmap.ui.accessibility import identify


def settings():
    return QSettings("rwrmap", "editor")


def default_roots():
    stored = settings().value("packages", [], type=list)
    if settings().contains("packages"):
        return [Path(x) for x in stored if Path(x).is_dir()]
    return discover_roots()


class ResourceDialog(QDialog):
    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor
        self.resize(640, 580)
        self.setWindowTitle("模型与资源包")
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("当前地图所在包优先。下列额外资源根按顺序查找，同名文件取首项。"))
        self.roots = QListWidget()
        identify(self.roots, "resources.roots", "额外资源根目录")
        self.roots.addItems([str(r) for r in editor._package_roots])
        self.roots.setMaximumHeight(96)
        layout.addWidget(self.roots)
        actions = QHBoxLayout()
        for title, callback in (("添加目录…", self.add), ("上移", self.up),
                                ("移出列表", self.remove), ("自动发现原版", self.detect)):
            button = QPushButton(title)
            button.clicked.connect(callback)
            actions.addWidget(button)
        layout.addLayout(actions)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setTextFormat(Qt.PlainText)
        layout.addWidget(self.summary)
        self.search = QLineEdit()
        self.search.setPlaceholderText("按模型名或所属包搜索")
        identify(self.search, "resources.filter", "搜索模型")
        self.search.textChanged.connect(self.filter)
        layout.addWidget(self.search)
        self.files = QListWidget()
        identify(self.files, "resources.models", "模型资源列表")
        layout.addWidget(self.files)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.PlainText)
        layout.addWidget(self.status)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("保存并刷新资源")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.refresh()

    def paths(self):
        return [Path(self.roots.item(i).text()) for i in range(self.roots.count())]

    def insert(self, folder):
        try:
            path = packages_dir(folder)
        except (OSError, ValueError) as error:
            self.status.setText(str(error))
            return
        if path not in self.paths():
            self.roots.addItem(str(path))
        self.refresh()

    def add(self):
        folder = QFileDialog.getExistingDirectory(self, "游戏安装目录或 Mod 的 media/packages")
        if folder:
            self.insert(folder)

    def detect(self):
        roots = discover_roots()
        for path in roots:
            self.insert(path)
        if not roots:
            self.status.setText("没有发现原版安装，请手动添加目录。")

    def remove(self):
        self.roots.takeItem(self.roots.currentRow())
        self.refresh()

    def up(self):
        i = self.roots.currentRow()
        if i > 0:
            self.roots.insertItem(i-1, self.roots.takeItem(i))
            self.roots.setCurrentRow(i-1)
            self.refresh()

    def refresh(self):
        index = AssetIndex.for_map(self.editor.map_dir.package_dir, self.paths())
        self.summary.setText(f"已索引 {len(index.mesh_files)} 个模型 · 当前地图 {self.editor.map_dir.path}")
        self.entries = sorted(f"{p.name}    ·    {p.parent.parent.name}" for p in index.mesh_files.values())
        self.filter()
        self.status.setText("资源只读。保存后在当前窗口生效，不改地图文件。")

    def filter(self):
        key = self.search.text().casefold()
        self.files.clear()
        self.files.addItems([entry for entry in self.entries if key in entry.casefold()])

    def accept(self):
        self.editor.set_package_roots(self.paths())
        settings().setValue("packages", [str(p) for p in self.paths()])
        super().accept()
