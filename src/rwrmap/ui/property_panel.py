from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from rwrmap.core.commands import RemoveDescEntry, RotateObject, SetDescEntry
from rwrmap.core.edit_controller import EditController, effective_heading
from rwrmap.core.object_schema import CHOICE, FLAG, fields_for, validate_field
from rwrmap.core.render_model import categorize, template_index

#: 条目类型在表格里的显示名
ENTRY_KINDS = {"pair": "键值", "flag": "标志", "note": "自由文本", "comment": "注释"}


def entry_kind(entry) -> str:
    """把一个 desc 条目归到四种形态之一。"""
    if entry.is_comment:
        return "comment"
    if entry.key is not None:
        return "pair"
    text = entry.raw.strip()
    # 必须限定 ASCII：中文注记 `isalnum()` 也是真，不加这条会被当成无值标志
    looks_like_identifier = (
        text.isascii() and text.replace("_", "").isalnum() and " " not in text
    )
    return "flag" if looks_like_identifier else "note"


class PropertyPanel(QWidget):
    """选中物件的属性编辑器。"""

    #: 用户改了什么（给状态栏用）
    edited = Signal(str)

    def __init__(self, controller: EditController, assets=None, parent=None) -> None:
        super().__init__(parent)
        self._controller = controller
        self._assets = assets
        self._object_id: str | None = None
        self._loading = False  # 刷新控件时屏蔽信号，免得自己触发自己

        layout = QVBoxLayout(self)
        self.header = QLabel("未选中物件")
        self.header.setStyleSheet("color:#888")
        layout.addWidget(self.header)

        self.form_box = QGroupBox("属性")
        self.form_layout = QFormLayout(self.form_box)
        layout.addWidget(self.form_box)

        self.table_box = QGroupBox("全部 desc 条目")
        table_layout = QVBoxLayout(self.table_box)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["键", "值", "形态"])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.itemChanged.connect(self._on_table_edited)
        # 最小高度压小：QTableWidget 默认的最小尺寸提示很大，会把整个窗口撑得收不回去
        self.table.setMinimumHeight(70)
        self.table.verticalHeader().setDefaultSectionSize(20)
        table_layout.addWidget(self.table)

        buttons = QHBoxLayout()
        self.add_button = QPushButton("新增条目")
        self.add_button.clicked.connect(self._add_entry)
        self.remove_button = QPushButton("删除条目")
        self.remove_button.clicked.connect(self._remove_entry)
        buttons.addWidget(self.add_button)
        buttons.addWidget(self.remove_button)
        table_layout.addLayout(buttons)
        layout.addWidget(self.table_box, 1)

        self.raw_view = QPlainTextEdit()
        self.raw_view.setReadOnly(True)
        self.raw_view.setMaximumHeight(90)
        self.raw_view.setMinimumHeight(40)
        layout.addWidget(QLabel("原文（只读）"))
        layout.addWidget(self.raw_view)

        controller.session.subscribe(lambda change: self.refresh())
        controller.subscribe_selection(lambda ids: self.refresh())
        self.refresh()

    # -- 状态 -------------------------------------------------------------

    @property
    def object_id(self) -> str | None:
        return self._object_id

    def refresh(self) -> None:
        """按当前选择重建界面。"""
        selection = self._controller.selection
        self._object_id = next(iter(selection)) if len(selection) == 1 else None
        self._loading = True
        try:
            self._rebuild()
        finally:
            self._loading = False

    def _object(self):
        if self._object_id is None:
            return None
        return self._controller.session.objects.object_by_id(self._object_id)

    def _rebuild(self) -> None:
        while self.form_layout.count():
            item = self.form_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self.table.setRowCount(0)
        self.raw_view.setPlainText("")

        obj = self._object()
        count = len(self._controller.selection)
        editable = obj is not None
        self.form_box.setEnabled(editable)
        self.table_box.setEnabled(editable)

        if obj is None:
            self.header.setText(
                f"选中 {count} 个物件（属性编辑一次只处理一个）"
                if count
                else "未选中物件"
            )
            return

        objects = self._controller.session.objects
        category = categorize(obj, template_index(objects))
        self.header.setText(f"{obj.id}　·　{category}　·　<{obj.tag}>")

        for spec in fields_for(category):
            widget = self._build_field(spec, obj)
            label = QLabel(spec.label)
            if spec.hint:
                label.setToolTip(spec.hint)
            self.form_layout.addRow(label, widget)

        for entry in obj.desc.entries:
            self._append_row(entry)
        self.raw_view.setPlainText(obj.desc.to_text())

    # -- 结构化表单 -------------------------------------------------------

    def _build_field(self, spec, obj) -> QWidget:
        if spec.source == "transform":
            heading = effective_heading(obj)
            widget = QLineEdit("" if heading is None else f"{heading:.1f}")
            widget.setPlaceholderText("未设定朝向")
            widget.editingFinished.connect(
                lambda w=widget: self._commit_heading(w.text())
            )
            return widget

        value = obj.desc.get(spec.key)
        if spec.kind == CHOICE and spec.choices:
            box = QComboBox()
            box.setEditable(True)
            box.addItems(spec.choices)
            box.setCurrentText(value or "")
            box.currentTextChanged.connect(
                lambda text, key=spec.key: self._commit_field(key, text)
            )
            return box

        line = QLineEdit(value or "")
        if spec.validate:
            # **边输入边校验**：等提交再提示的话，用户填完一个不存在的载具、

            line.textEdited.connect(lambda text, s=spec: self._live_validate(s, text))
        if spec.kind == FLAG:
            line.setPlaceholderText("留空 = 不设置；填任意值 = 作为无值标志写入")
        line.editingFinished.connect(
            lambda w=line, s=spec: self._commit_field(
                s.key, w.text(), flag=s.kind == FLAG, spec=s
            )
        )
        return line

    def _live_validate(self, spec, text: str) -> None:
        issue = validate_field(spec, text.strip(), self._assets)
        if issue is None:
            return
        prefix = {"error": "✗ ", "warning": "⚠ ", "info": "✓ "}.get(issue.level, "")
        self.edited.emit(prefix + issue.message)

    def _commit_field(self, key: str, text: str, *, flag: bool = False, spec=None) -> None:
        if self._loading or self._object_id is None:
            return
        obj = self._object()
        if obj is None:
            return
        text = text.strip()
        current = obj.desc.get(key)
        has_key = key in obj.desc or any(
            e.key is None and not e.is_comment and e.raw.strip() == key
            for e in obj.desc.entries
        )

        session = self._controller.session
        if not text:
            if has_key:
                session.execute(RemoveDescEntry(self._object_id, key))
                self.edited.emit(f"删除 {key}")
            return
        if current == text and has_key:
            return
        session.execute(
            SetDescEntry(self._object_id, key, None if flag else text)
        )
        message = f"{key} = {text}"
        if spec is not None and self._assets is not None:
            issue = validate_field(spec, text, self._assets)
            if issue is not None:
                message += f"　⚠ {issue.message}" if issue.level != "info" else (
                    f"　（{issue.message}）"
                )
        self.edited.emit(message)

    def _commit_heading(self, text: str) -> None:
        if self._loading or self._object_id is None:
            return
        text = text.strip()
        if not text:
            return
        try:
            degrees = float(text)
        except ValueError:
            self.edited.emit(f"朝向要填数字，不是 {text!r}")
            return
        self._controller.session.execute(RotateObject(self._object_id, degrees))
        self._controller.invalidate_index()
        self.edited.emit(f"朝向 {degrees:g}°")

    # -- 通用条目表 -------------------------------------------------------

    def _append_row(self, entry) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        kind = entry_kind(entry)
        key_item = QTableWidgetItem(entry.key or entry.raw.strip())
        value_item = QTableWidgetItem(entry.value or "")
        kind_item = QTableWidgetItem(ENTRY_KINDS[kind])
        kind_item.setFlags(kind_item.flags() & ~Qt.ItemIsEditable)
        if kind in ("comment", "note"):
            # 注释与自由文本按原样展示，不给编辑——它们没有键值结构可言
            for item in (key_item, value_item):
                item.setFlags(item.flags() & ~Qt.ItemIsEditable)
            key_item.setText(entry.raw.strip())
        self.table.setItem(row, 0, key_item)
        self.table.setItem(row, 1, value_item)
        self.table.setItem(row, 2, kind_item)

    def _on_table_edited(self, item: QTableWidgetItem) -> None:
        if self._loading or self._object_id is None:
            return
        row = item.row()
        key_item = self.table.item(row, 0)
        value_item = self.table.item(row, 1)
        if key_item is None or value_item is None:
            return
        key = key_item.text().strip()
        value = value_item.text().strip()
        if not key:
            return
        self._controller.session.execute(
            SetDescEntry(self._object_id, key, value or None)
        )
        self.edited.emit(f"{key} = {value}" if value else key)

    def _add_entry(self) -> None:
        if self._object_id is None:
            return
        self._controller.session.execute(
            SetDescEntry(self._object_id, "新键", "新值")
        )
        self.edited.emit("新增条目")

    def _remove_entry(self) -> None:
        if self._object_id is None:
            return
        row = self.table.currentRow()
        key_item = self.table.item(row, 0) if row >= 0 else None
        if key_item is None:
            return
        kind = self.table.item(row, 2).text()
        if kind in (ENTRY_KINDS["comment"], ENTRY_KINDS["note"]):
            self.edited.emit("注释与自由文本不在这里删（避免误伤原作者的注记）")
            return
        self._controller.session.execute(
            RemoveDescEntry(self._object_id, key_item.text().strip())
        )
        self.edited.emit(f"删除 {key_item.text().strip()}")


__all__ = ["PropertyPanel", "entry_kind"]
