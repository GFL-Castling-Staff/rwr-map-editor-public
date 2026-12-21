from __future__ import annotations

from PySide6.QtCore import QMimeData, Qt, Signal
from PySide6.QtGui import QDrag
from PySide6.QtWidgets import QLineEdit, QListWidget, QListWidgetItem, QPushButton, QVBoxLayout, QWidget

#: 拖拽负载：只放面板索引（放置端回查 PaletteItem），别塞对象
PALETTE_MIME = "application/x-rwrmap-palette-index"

_KIND_LABEL = {"vehicle": "载具", "mesh": "静态物", "wall": "墙", "other": "其它"}
_KIND_ORDER = {"vehicle": 0, "mesh": 1, "wall": 2, "other": 3}


class _DragList(QListWidget):
    """QListWidget，拖拽时把选中项的面板索引写进自定义 MIME。"""

    def startDrag(self, _actions) -> None:  # noqa: N802 —— Qt 虚函数
        item = self.currentItem()
        if item is None:
            return
        index = item.data(Qt.UserRole)
        if index is None:
            return
        mime = QMimeData()
        mime.setData(PALETTE_MIME, str(int(index)).encode())
        mime.setText(item.text())  # 拖拽时的文字提示
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.CopyAction)


class PalettePanel(QWidget):
    """搜索框 + 可拖拽的样品列表。"""

    create_template_requested = Signal()

    def __init__(self, items: list, parent=None) -> None:
        super().__init__(parent)
        self._items: list = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索物件（名字）…")
        self.search.setClearButtonEnabled(True)
        layout.addWidget(self.search)
        self.create_template_button = QPushButton("新建模型模板…")
        self.create_template_button.clicked.connect(self.create_template_requested.emit)
        layout.addWidget(self.create_template_button)

        self.list = _DragList()
        self.list.setDragEnabled(True)
        self.list.setSelectionMode(QListWidget.SingleSelection)
        self.list.setUniformItemSizes(True)
        layout.addWidget(self.list, 1)

        self.search.textChanged.connect(self._apply_filter)
        self.set_items(items)

    def set_items(self, items: list) -> None:
        """整表替换（换图/重扫时用）。原始索引存进 UserRole，过滤不影响回查。"""
        self._items = sorted(
            items, key=lambda it: (_KIND_ORDER.get(it.kind, 9), it.name.lower())
        )
        self._apply_filter(self.search.text())

    def item_at(self, index: int):
        """按面板索引回查 PaletteItem（放置端用）。"""
        return self._items[index]

    def _apply_filter(self, text: str) -> None:
        needle = (text or "").strip().lower()
        self.list.clear()
        for index, item in enumerate(self._items):
            if needle and needle not in item.name.lower():
                continue
            label = f"[{_KIND_LABEL.get(item.kind, item.kind)}] {item.name}"
            row = QListWidgetItem()
            row.setData(Qt.UserRole, index)
            if item.mode_dependent:

                label += "  ⚠仅特定模式"
                row.setForeground(Qt.gray)
                row.setToolTip(
                    "该载具用 key= 引用，只在把它列入载具集的游戏模式里生成；"
                    "换 tag= 的同类载具可无视模式。"
                )
            row.setText(label)
            self.list.addItem(row)
