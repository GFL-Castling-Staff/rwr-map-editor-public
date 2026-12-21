"""编辑器控件的稳定标识。Qt 6.6–6.8 仍可用 objectName 定位。"""

from PySide6.QtWidgets import QLabel


def identify(widget, key, label):
    widget.setObjectName(key)
    if hasattr(widget, "setAccessibleIdentifier"):
        widget.setAccessibleIdentifier(key)
    if isinstance(widget, QLabel):
        # Qt 用 Name 暴露标签的实时文本。覆盖它会让读屏器只能读到固定标题。
        widget.setAccessibleDescription(label)
    else:
        widget.setAccessibleName(label)
