"""在世界坐标中精确移动一个地形节点，复用拖动的命令和撤销记录。"""

import math

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit,
)

from rwrmap.ui.accessibility import identify


class TerrainNodeDialog(QDialog):
    def __init__(self, panel, oid):
        super().__init__(panel)
        self.panel = panel
        self.oid = oid
        self.controller = panel.editor.controller
        self.nodes = self.controller.path_nodes(oid)
        self.setWindowTitle(f"节点坐标 · {oid}")
        self.setMinimumWidth(360)
        layout = QFormLayout(self)
        self.node = QComboBox()
        identify(self.node, "terrain.node.index", "形状节点")
        for ref, (x, y), _ in self.nodes:
            self.node.addItem(f"{ref}   ({x:.3f}, {y:.3f})", ref)
        layout.addRow("节点", self.node)
        self.x = QLineEdit()
        self.y = QLineEdit()
        for axis, edit in (("X", self.x), ("Y", self.y)):
            identify(edit, "terrain.node." + axis.lower(), f"世界坐标 {axis}（米）")
            layout.addRow(f"{axis}（米）", edit)
        self.error = QLabel()
        self.error.setTextFormat(Qt.PlainText)
        self.error.setWordWrap(True)
        identify(self.error, "terrain.node.error", "节点坐标校验")
        layout.addRow(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        for role, key, label in ((QDialogButtonBox.Ok, "apply", "移动节点"), (QDialogButtonBox.Cancel, "cancel", "取消")):
            button = buttons.button(role)
            button.setText(label)
            identify(button, "terrain.node." + key, label)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)
        self.node.currentIndexChanged.connect(self._load)
        self._load()

    def _load(self):
        _, (x, y), _ = self.nodes[self.node.currentIndex()]
        self.x.setText(str(x))
        self.y.setText(str(y))
        self.error.clear()

    def accept(self):
        if self.panel.selected_id() != self.oid or self.nodes != self.controller.path_nodes(self.oid):
            self.error.setText("形状或选择已改变，请重新打开节点坐标。")
            return
        ref, (x, y), _ = self.nodes[self.node.currentIndex()]
        try:
            target = float(self.x.text()), float(self.y.text())
        except ValueError:
            self.error.setText("请输入两个有效的米数。")
            return
        bounds = self.panel.editor.model.world_size
        if not all(math.isfinite(v) and 0 <= v <= maximum for v, maximum in zip(target, bounds)):
            self.error.setText(f"坐标须在地图内，X 为 0–{bounds[0]:g}，Y 为 0–{bounds[1]:g}。")
            return
        if target != (x, y):
            snapped = self.controller.snap.snap_position(*target)
            if snapped != target:
                self.error.setText(f"网格吸附会改为 {snapped}。请按网格输入，或先关闭吸附。")
                return
            try:
                self.controller.move_path_node(self.oid, ref, target[0] - x, target[1] - y)
            except ValueError as error:
                self.error.setText(str(error))
                return
        super().accept()
