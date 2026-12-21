from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)


class TerrainPanel(QWidget):
    """地形层表格 + 增删/上下移。"""

    changed = Signal()

    def __init__(self, controller, map_dir, parent=None) -> None:
        super().__init__(parent)
        self.controller = controller
        self._loading = False
        #: alpha 下拉选项：空（基底层）+ 磁盘上现有的 terrain5_alpha_*.png
        self._alpha_options = [""] + [
            f"terrain5_alpha_{name}.png" for name in sorted(map_dir.splat_alphas)
        ]

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["层 index", "贴图 texture", "遮罩 alpha（空=基底）"])
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        layout.addWidget(self.table)

        buttons = QHBoxLayout()
        self.btn_add = QPushButton("加层")
        self.btn_del = QPushButton("删层")
        self.btn_up = QPushButton("上移")
        self.btn_down = QPushButton("下移")
        for b in (self.btn_add, self.btn_del, self.btn_up, self.btn_down):
            buttons.addWidget(b)
        layout.addLayout(buttons)

        self.btn_add.clicked.connect(self._add)
        self.btn_del.clicked.connect(self._remove)
        self.btn_up.clicked.connect(lambda: self._move(-1))
        self.btn_down.clicked.connect(lambda: self._move(+1))

        self.reload()

    # -- 数据 -> 表格 -----------------------------------------------------

    def reload(self) -> None:
        """从控制器重新拉层、重建表格。"""
        self._loading = True
        try:
            self._layers = self.controller.terrain_layers()
            self.table.setRowCount(len(self._layers))
            for row, layer in enumerate(self._layers):
                idx = QTableWidgetItem(str(layer.index))
                idx.setFlags(idx.flags() & ~Qt.ItemIsEditable)  # 改序用上下移按钮
                self.table.setItem(row, 0, idx)
                self.table.setCellWidget(row, 1, self._texture_combo(layer))
                self.table.setCellWidget(row, 2, self._alpha_combo(layer))
        finally:
            self._loading = False

    def _texture_combo(self, layer) -> QComboBox:
        combo = QComboBox()
        combo.setEditable(True)  # 贴图名允许自由填
        seen = {L.texture for L in self._layers}
        for value in sorted(seen):
            combo.addItem(value)
        combo.setCurrentText(layer.texture)
        oid = layer.object_id
        combo.currentTextChanged.connect(
            lambda text, oid=oid: self._commit(oid, texture=text)
        )
        return combo

    def _alpha_combo(self, layer) -> QComboBox:
        combo = QComboBox()
        combo.setEditable(True)
        options = list(self._alpha_options)
        if layer.alpha and layer.alpha not in options:
            options.append(layer.alpha)
        for value in options:
            combo.addItem(value)
        combo.setCurrentText(layer.alpha or "")
        oid = layer.object_id
        combo.currentTextChanged.connect(
            lambda text, oid=oid: self._commit(oid, alpha=text)
        )
        return combo

    # -- 编辑动作 ---------------------------------------------------------

    def _commit(self, object_id, **fields) -> None:
        if self._loading or object_id is None:
            return
        self.controller.set_terrain_layer(object_id, **fields)
        self.changed.emit()

    def _selected_row(self) -> int:
        rows = self.table.selectionModel().selectedRows()
        return rows[0].row() if rows else -1

    def _add(self) -> None:
        index = (max((L.index for L in self._layers), default=-1)) + 1
        try:
            self.controller.add_terrain_layer(index, "dirt.png", None)
        except ValueError as error:
            window = self.window()
            if hasattr(window, "statusBar"):
                window.statusBar().showMessage(f"加层失败：{error}", 4000)
            return
        self.reload()
        self.changed.emit()

    def _remove(self) -> None:
        row = self._selected_row()
        if row < 0 or row >= len(self._layers):
            return
        self.controller.remove_terrain_layer(self._layers[row].object_id)
        self.reload()
        self.changed.emit()

    def _move(self, delta: int) -> None:
        """上/下移选中层：与相邻层交换 index。"""
        row = self._selected_row()
        other = row + delta
        if row < 0 or not (0 <= other < len(self._layers)):
            return
        a, b = self._layers[row], self._layers[other]
        self.controller.set_terrain_layer(a.object_id, index=b.index)
        self.controller.set_terrain_layer(b.object_id, index=a.index)
        self.reload()
        self.table.selectRow(other)
        self.changed.emit()


class MaterialsBrowser(QWidget):
    """materials 层其余定义的**只读**浏览器（问题 A：v1 只读，编辑回 Inkscape）。"""

    def __init__(self, controller, parent=None) -> None:
        super().__init__(parent)
        self.controller = controller

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["materials 配置（只读）"])
        layout.addWidget(self.tree, 2)

        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setPlaceholderText("选一条看它的 desc 原文（只读，编辑回 Inkscape）")
        layout.addWidget(self.detail, 1)

        self.tree.currentItemChanged.connect(self._show_detail)
        self.reload()

    def reload(self) -> None:
        self.tree.clear()
        groups: dict[str, QTreeWidgetItem] = {}
        for entry in self.controller.materials_entries():
            group = groups.get(entry.label)
            if group is None:
                group = QTreeWidgetItem([entry.label])
                self.tree.addTopLevelItem(group)
                groups[entry.label] = group
            leaf = QTreeWidgetItem([entry.name])
            leaf.setData(0, Qt.UserRole, entry.desc_text)
            leaf.setToolTip(0, entry.object_id)
            group.addChild(leaf)
        for group in groups.values():
            group.setText(0, f"{group.text(0)}（{group.childCount()}）")

    def _show_detail(self, current, _previous) -> None:
        text = current.data(0, Qt.UserRole) if current is not None else None
        self.detail.setPlainText(text or "")
