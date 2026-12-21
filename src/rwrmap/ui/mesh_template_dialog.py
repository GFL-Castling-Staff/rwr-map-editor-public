from PySide6.QtCore import Qt, QTimer
from rwrmap.ui.accessibility import identify
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QStyle, QWidget,
)

ERROR_COLOR = "#d32f2f"
_PULSE_BG = "rgba(211, 47, 47, 0.18)"
_FIELD_ERROR_STYLE = f"border: 2px solid {ERROR_COLOR}; border-radius: 3px;"
PULSE_STEPS = 4          # 亮-暗-亮-暗：两下脉冲
PULSE_INTERVAL_MS = 200  # 总时长约 0.8 秒


class MeshTemplateDialog(QDialog):
    """名称和模型选择；确认时执行一条可撤销创建命令。"""

    def __init__(self, controller, assets, parent=None):
        super().__init__(parent)
        self.setWindowTitle("新建模型模板")
        self.setMinimumWidth(440)
        self.controller = controller
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("例如 MyBush")
        self.mesh_combo = QComboBox()
        self.mesh_combo.setEditable(True)
        self.mesh_combo.addItems(sorted({path.name for path in assets.mesh_files.values()}))
        self.mesh_combo.setInsertPolicy(QComboBox.NoInsert)
        self._mesh_names = {self.mesh_combo.itemText(i).casefold(): self.mesh_combo.itemText(i)
                            for i in range(self.mesh_combo.count())}

        # 错误行：图标 + 红字，平时整行隐藏
        self.error_icon = QLabel()
        size = self.style().pixelMetric(QStyle.PM_SmallIconSize)
        self.error_icon.setPixmap(
            self.style().standardIcon(QStyle.SP_MessageBoxWarning).pixmap(size, size))
        self.error_label = QLabel()
        self.error_label.setTextFormat(Qt.PlainText)
        self.error_label.setWordWrap(True)
        self.error_row = QWidget()
        # 为两行诊断留位，显示错误时不把确认按钮推离原位。
        policy = self.error_row.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.error_row.setSizePolicy(policy)
        self.error_row.setMinimumHeight(self.fontMetrics().lineSpacing() * 2 + 10)
        for widget, name, label in (
            (self.name_edit, "name", "模板名称"), (self.mesh_combo, "mesh", "模型文件"),
            (self.error_label, "error", "模板创建错误"),
        ):
            identify(widget, "template." + name, label)
        row = QHBoxLayout(self.error_row)
        row.setContentsMargins(4, 4, 4, 4)
        row.addWidget(self.error_icon)
        row.addWidget(self.error_label, 1)
        self.error_row.setVisible(False)
        self.error_field = None
        self._pulse_left = 0
        self._pulse_timer = QTimer(self)
        self._pulse_timer.setInterval(PULSE_INTERVAL_MS)
        self._pulse_timer.timeout.connect(self._pulse_step)
        self._apply_label_style(highlight=False)

        self.buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.buttons.button(QDialogButtonBox.Ok).setText("创建")
        self.buttons.button(QDialogButtonBox.Cancel).setText("取消")
        identify(self.buttons.button(QDialogButtonBox.Ok), "template.create", "创建")
        identify(self.buttons.button(QDialogButtonBox.Cancel), "template.cancel", "取消")
        layout = QFormLayout(self)
        layout.addRow("模板名称", self.name_edit)
        layout.addRow("模型文件", self.mesh_combo)
        note = QLabel("创建后从物件库拖入地图。模型资源须由游戏当前加载的资源包提供。")
        note.setWordWrap(True)
        layout.addRow(note)
        layout.addRow(self.error_row)
        layout.addRow(self.buttons)
        self.buttons.accepted.connect(self._create)
        self.buttons.rejected.connect(self.reject)
        self.name_edit.textEdited.connect(lambda _text: self._clear_if("name"))
        self.mesh_combo.editTextChanged.connect(lambda _text: self._clear_if("mesh"))

    def _create(self):
        """不关闭失败的表单，直接显示可修正的原因。"""
        mesh = self._mesh_names.get(self.mesh_combo.currentText().strip().casefold())
        if mesh is None:
            self._show_error("未找到该模型文件，请从当前资源列表选择已有 .mesh。", "mesh")
            return
        try:
            self.created_id = self.controller.create_mesh_template(self.name_edit.text(), mesh)
        except ValueError as error:
            self._show_error(str(error), getattr(error, "field", None))
            return
        self.accept()

    # —— 错误呈现 ——

    def _field_widget(self, field):
        return {"name": self.name_edit, "mesh": self.mesh_combo}.get(field)

    def _show_error(self, text: str, field: str | None) -> None:
        """显示错误：红字、图标、出错框红边框，并启动一次性脉冲。"""
        self._set_field_error(None)
        self.error_label.setText(text)
        self.error_row.setVisible(True)
        self._set_field_error(field)
        widget = self._field_widget(field)
        if widget is not None:
            widget.setFocus()
        self._pulse_left = PULSE_STEPS
        self._apply_label_style(highlight=True)
        self._pulse_timer.start()

    def _set_field_error(self, field: str | None) -> None:
        old = self._field_widget(self.error_field)
        if old is not None:
            old.setStyleSheet("")
        self.error_field = field
        widget = self._field_widget(field)
        if widget is not None:
            widget.setStyleSheet(_FIELD_ERROR_STYLE)

    def _clear_if(self, field: str) -> None:
        """用户改了出错的那一项：撤掉红框和提示。"""
        if self.error_field == field:
            self._set_field_error(None)
            self._pulse_timer.stop()
            self.error_label.clear()
            self.error_row.setVisible(False)

    def _pulse_step(self) -> None:
        self._pulse_left -= 1
        if self._pulse_left <= 0:
            self._pulse_timer.stop()
            self._apply_label_style(highlight=False)
            return
        self._apply_label_style(highlight=self._pulse_left % 2 == 0)

    def _apply_label_style(self, highlight: bool) -> None:
        bg = _PULSE_BG if highlight else "transparent"
        self.error_row.setStyleSheet(
            f"QWidget#{self._row_name()} {{ background: {bg}; border-radius: 3px; }}")
        self.error_label.setStyleSheet(f"color: {ERROR_COLOR}; font-weight: bold;")

    def _row_name(self) -> str:
        if not self.error_row.objectName():
            self.error_row.setObjectName("meshTemplateErrorRow")
        return self.error_row.objectName()

    @property
    def pulse_active(self) -> bool:
        """测试用：脉冲是否仍在进行。"""
        return self._pulse_timer.isActive()
