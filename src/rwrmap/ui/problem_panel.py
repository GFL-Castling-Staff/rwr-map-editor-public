from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from rwrmap.core.edit_controller import EditController
from rwrmap.core.rules import ERROR, INFO, WARNING, Finding, check_map

#: 编辑停下多久后跑增量校验（毫秒）。连续拖拽时不必每帧都查
DEBOUNCE_MS = 150

#: 严重级 → (显示名, 颜色)
SEVERITY_STYLE = {
    ERROR: ("错误", "#ff6b6b"),
    WARNING: ("警告", "#ffb454"),
    INFO: ("提示", "#8ab4f8"),
}


class ProblemPanel(QWidget):
    """问题列表。点一条就选中并定位到对应物件。"""

    #: 用户点了某条发现，要求定位（物件 id）
    locate_requested = Signal(str)

    def __init__(
        self,
        controller: EditController,
        map_dir,
        *,
        package_roots=(),
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._controller = controller
        self._map_dir = map_dir
        self._package_roots = tuple(package_roots)
        #: 物件 id → 该物件当前的发现。**按物件存**，增量校验才好整体替换
        self._by_object: dict[str, list[Finding]] = {}
        #: 不属于任何物件的发现（文件级），只有全量校验会更新它
        self._global: list[Finding] = []
        self._pending: set[str] = set()

        layout = QVBoxLayout(self)
        self.summary = QLabel("尚未校验")
        layout.addWidget(self.summary)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(2)
        self.tree.setHeaderLabels(["问题", "位置"])
        self.tree.itemActivated.connect(self._on_activated)
        self.tree.itemClicked.connect(self._on_activated)
        self.tree.setMinimumHeight(80)
        layout.addWidget(self.tree, 1)

        buttons = QHBoxLayout()
        self.full_button = QPushButton("全量校验")
        self.full_button.clicked.connect(self.run_full)
        buttons.addWidget(self.full_button)
        layout.addLayout(buttons)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(DEBOUNCE_MS)
        self._timer.timeout.connect(self._run_incremental)

        controller.session.subscribe(self._on_changed)

    # -- 触发 -------------------------------------------------------------

    def _on_changed(self, change) -> None:
        """编辑命令提交后排队增量校验。

        用去抖而不是立即跑：连续拖拽会连着提交多条命令，每条都查一遍纯属浪费。
        """
        self._pending |= set(change.object_ids)
        for object_id in change.removed:
            self._by_object.pop(object_id, None)
        self._timer.start()

    def _run_incremental(self) -> None:
        ids = {i for i in self._pending if i}
        self._pending.clear()
        if not ids:
            self._refresh()
            return
        report = check_map(
            self._map_dir,
            extra_package_roots=self._package_roots,
            scope_ids=ids,
            objects=self._controller.session.objects,
        )
        # **整体替换这几个物件的发现**：改好了就该消失，只做"追加"是不行的
        for object_id in ids:
            self._by_object.pop(object_id, None)
        for finding in report.findings:
            if finding.element_id:
                self._by_object.setdefault(finding.element_id, []).append(finding)
        self._refresh()

    def run_full(self) -> None:
        """全量校验。空闲时/保存前调用，也可以手动点。"""
        report = check_map(
            self._map_dir,
            extra_package_roots=self._package_roots,
            objects=self._controller.session.objects,
        )
        self._by_object.clear()
        self._global = []
        for finding in report.findings:
            if finding.element_id:
                self._by_object.setdefault(finding.element_id, []).append(finding)
            else:
                self._global.append(finding)
        self._pending.clear()
        self._refresh()

    # -- 展示 -------------------------------------------------------------

    @property
    def findings(self) -> list[Finding]:
        ordered: list[Finding] = list(self._global)
        for items in self._by_object.values():
            ordered.extend(items)
        return sorted(ordered, key=lambda f: (_severity_rank(f.severity), f.rule_id))

    def counts(self) -> dict[str, int]:
        result = {ERROR: 0, WARNING: 0, INFO: 0}
        for finding in self.findings:
            result[finding.severity] = result.get(finding.severity, 0) + 1
        return result

    def _refresh(self) -> None:
        self.tree.clear()
        findings = self.findings
        counts = self.counts()
        self.summary.setText(
            f"错误 {counts[ERROR]} / 警告 {counts[WARNING]} / 提示 {counts[INFO]}"
            if findings
            else "没有发现问题"
        )
        for finding in findings:
            label, color = SEVERITY_STYLE.get(finding.severity, ("?", "#aaa"))
            item = QTreeWidgetItem([f"[{label}] {finding.message}", finding.location()])
            item.setForeground(0, Qt.GlobalColor.white)
            item.setToolTip(0, finding.fix or "")
            item.setData(0, Qt.UserRole, finding.element_id)
            self.tree.addTopLevelItem(item)
        self.tree.resizeColumnToContents(1)

    def _on_activated(self, item: QTreeWidgetItem, _column: int = 0) -> None:
        object_id = item.data(0, Qt.UserRole)
        if object_id:
            self.locate_requested.emit(object_id)


def _severity_rank(severity: str) -> int:
    return {ERROR: 0, WARNING: 1, INFO: 2}.get(severity, 9)


__all__ = ["ProblemPanel", "DEBOUNCE_MS"]
