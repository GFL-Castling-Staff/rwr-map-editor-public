"""SVG 栅格化的 Qt 实现（core 层禁止 import Qt，所以放在这里注入）。"""

from __future__ import annotations

import os

from PIL import Image
from PySide6.QtCore import QByteArray
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer


def ensure_qt_app() -> QGuiApplication:
    """保证进程里有一个 Qt 应用对象；无显示环境时用 offscreen 平台插件。

    **优先建 QApplication 而不是 QGuiApplication**：栅格化本身只需要后者，但同一个
    进程里如果之后又要用 QGraphicsScene 之类的 widgets 组件（比如先 bake 再 preview，
    或者跑测试时两边都在），拿着一个纯 QGuiApplication 去建 widget 会直接段错误。
    先建大的那个，两边都能用。
    """
    app = QGuiApplication.instance()
    if app is not None:
        return app  # type: ignore[return-value]

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    try:
        from PySide6.QtWidgets import QApplication

        return QApplication([])  # type: ignore[return-value]
    except ImportError:  # pragma: no cover —— 没装 QtWidgets 的精简环境
        return QGuiApplication([])


class QtSvgRasterizer:
    """把 SVG 字节渲染成 Pillow 图像，满足 :class:`rwrmap.core.bake.Rasterizer`。"""

    def __init__(self) -> None:
        ensure_qt_app()

    def render(self, svg: bytes, size: int) -> Image.Image:
        renderer = QSvgRenderer(QByteArray(svg))
        if not renderer.isValid():
            raise ValueError("QSvgRenderer 无法解析这份 SVG")

        image = QImage(size, size, QImage.Format_ARGB32)
        image.fill(QColor(0, 0, 0, 0))
        painter = QPainter(image)
        try:
            renderer.render(painter)
        finally:
            painter.end()
        return qimage_to_pil(image)


def qimage_to_pil(image: QImage) -> Image.Image:
    """QImage → Pillow。走 RGBA8888 免得踩到 ARGB32 的字节序。"""
    converted = image.convertToFormat(QImage.Format_RGBA8888)
    width, height = converted.width(), converted.height()
    buffer = converted.constBits().tobytes()
    stride = converted.bytesPerLine()
    if stride != width * 4:  # 有行填充时逐行裁掉
        buffer = b"".join(
            buffer[row * stride : row * stride + width * 4] for row in range(height)
        )
    return Image.frombytes("RGBA", (width, height), buffer)
