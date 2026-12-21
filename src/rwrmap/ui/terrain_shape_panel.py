from PySide6.QtCore import Qt, QSignalBlocker, QTimer
from PySide6.QtGui import QColor, QPainterPath, QPen
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QGraphicsPathItem, QHBoxLayout, QLabel, QListWidget,
    QPushButton, QLineEdit, QVBoxLayout, QWidget, QSpinBox, QFileDialog,
)
import io
from PIL import Image

from rwrmap.core.bake import BakeError, bake, load_recipe
from rwrmap.core.commands import RemoveObject
from rwrmap.core.terrain_shapes import SetShapeValue, create_shape, shape_objects, targets
from rwrmap.ui.accessibility import identify
from rwrmap.ui.edit_tool import world_to_scene
from rwrmap.ui.rasterize import QtSvgRasterizer


class TerrainValueEdit(QLineEdit):
    """保留整个输入，包括粘贴和越界值；不能让逐键校验悄悄吞掉末位。"""

    def setValue(self, value):
        self.setText(str(value))

    def value(self):
        raw = self.text().strip()
        if raw.isdecimal() and len(raw) <= 3 and int(raw) <= 255:
            return int(raw)
        return None


class TerrainShapePanel(QWidget):
    """独立地形面板；鼠标绘制仅在 2D，节点修改复用既有编辑工具。"""

    def __init__(self, window):
        super().__init__(window)
        self.editor = window
        self.drawing = False
        self.brushing = False
        self.points = []
        self._known_ids = set()
        self.changed_layers = set()
        self._object_layers = {}
        # 保存烘焙会覆盖 PNG；撤销到无矢量源的状态仍必须能取回会话原图。
        paths = [meta.path for meta in window.map_dir.splat_alphas.values()]
        if window.map_dir.heightmap is not None:
            paths.append(window.map_dir.heightmap.path)
        combined = window.map_dir.path / "terrain5_combined_alpha.png"
        if combined.is_file():
            paths.append(combined)
        self.original_pngs = {path.name: path.read_bytes() for path in paths}
        # 保留进入窗口时的烘焙输出，用于冲突校验与撤销回原文件。
        self._saved_pngs = dict(self.original_pngs)
        for path in window.map_dir.path.glob("*.png"):
            if path.name.startswith(("effect_alpha_", "effect_combined_")):
                self._saved_pngs[path.name] = path.read_bytes()
        self._initial_pngs = dict(self._saved_pngs)
        self._last_outputs = set()
        self.preview_result = None
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self._auto_refresh)
        layout = QVBoxLayout(self)
        self.target = QComboBox()
        self.value = TerrainValueEdit()
        self.value.setPlaceholderText("0–255 的整数")
        self.value.setValue(128)
        self.description = QLabel()
        self.description.setWordWrap(True)
        self.draw_button = QPushButton("画闭合形状")
        self.draw_button.clicked.connect(self.begin_draw)
        self.brush_button = QPushButton("高度笔刷")
        self.brush_button.setCheckable(True)
        self.brush_button.clicked.connect(self.toggle_brush)
        self.radius = QSpinBox()
        self.radius.setRange(1, 256)
        self.radius.setValue(8)
        self.radius.setPrefix("半径 ")
        self.radius.setSuffix(" m")
        self.import_button = QPushButton("导入灰度 PNG…")
        self.import_button.clicked.connect(self.choose_height)
        for widget, key, label in ((self.brush_button, "brush", "高度笔刷"),
                                   (self.radius, "radius", "高度笔刷半径（米）"),
                                   (self.import_button, "import", "导入灰度高度图")):
            identify(widget, "terrain." + key, label)
        self.apply_button = QPushButton("应用数值到选中形状")
        self.apply_button.clicked.connect(self.apply_value)
        self.search = QLineEdit()
        self.search.setPlaceholderText("输入地形形状 ID，回车定位")
        self.search.setClearButtonEnabled(True)
        self.search.returnPressed.connect(self.find_shape)
        self.nodes_button = QPushButton("节点坐标…")
        self.nodes_button.clicked.connect(self.edit_nodes)
        self.list = QListWidget()
        self.list.currentRowChanged.connect(self.select_shape)
        self.list.itemClicked.connect(self._reselect_shape)
        self.list.itemActivated.connect(self.locate_shape)
        self.delete_button = QPushButton("删除选中形状")
        self.delete_button.clicked.connect(self.delete_shape)
        self.bake_button = QPushButton("保存并烘焙地形")
        self.bake_button.clicked.connect(self.save_bake)

        # 保存始终先做一次完整预览烘焙，不受此开关影响。
        self.auto_preview = QCheckBox("自动更新预览")
        self.auto_preview.setChecked(True)
        self.auto_preview.toggled.connect(self._auto_preview_toggled)
        self.refresh_button = QPushButton("刷新预览")
        self.refresh_button.clicked.connect(self.refresh_preview)
        self.refresh_button.setVisible(False)
        self.preview_stale = False
        # 图层栅格缓存：只重画内容变了的图层（键见 bake.layer_raster_key）
        self._raster_cache = {}
        self.mode = QLabel()
        self.mode.setWordWrap(True)
        self.message = QLabel()
        self.message.setTextFormat(Qt.PlainText)
        self.message.setWordWrap(True)
        self.message.setStyleSheet("font-weight: bold;")
        self.mode.setStyleSheet("font-weight: bold;")
        self.preview_status = QLabel("预览跟随地形修改，保存烘焙才写入 PNG。")
        self.preview_status.setWordWrap(True)
        self.preview_status.setTextFormat(Qt.PlainText)
        for name, widget, label in (
            ("target", self.target, "地形目标图层"), ("value", self.value, "地形灰度或强度 0–255"),
            ("description", self.description, "地形数值校验"), ("mode", self.mode, "地形编辑模式"),
            ("search", self.search, "定位地形形状 ID"), ("nodes", self.nodes_button, "编辑节点坐标"),
            ("list", self.list, "地形形状列表"), ("message", self.message, "地形操作反馈"),
            ("preview", self.preview_status, "地形预览状态"), ("draw", self.draw_button, "开始绘制闭合形状"),
            ("apply", self.apply_button, self.apply_button.text()), ("delete", self.delete_button, self.delete_button.text()),
            ("auto", self.auto_preview, self.auto_preview.text()), ("refresh", self.refresh_button, self.refresh_button.text()),
            ("bake", self.bake_button, self.bake_button.text()),
        ):
            identify(widget, "terrain." + name, label)
        self._update_mode()
        preview_row = QHBoxLayout()
        preview_row.addWidget(self.auto_preview)
        preview_row.addWidget(self.refresh_button)
        for widget in (self.mode, self.message, self.preview_status, self.target, self.value,
                       self.description, self.draw_button):
            layout.addWidget(widget)
        brush = QHBoxLayout()
        brush.addWidget(self.brush_button)
        brush.addWidget(self.radius)
        layout.addLayout(brush)
        for widget in (self.import_button, self.apply_button, self.search, self.list):
            layout.addWidget(widget)
        actions = QHBoxLayout()
        actions.addWidget(self.nodes_button)
        actions.addWidget(self.delete_button)
        layout.addLayout(actions)
        layout.addLayout(preview_row)
        layout.addWidget(self.bake_button)
        self.target.currentIndexChanged.connect(self.update_description)
        self.value.textChanged.connect(self.update_description)
        self.stroke = QGraphicsPathItem()
        pen = QPen(QColor(255, 160, 40), 2)
        pen.setCosmetic(True)
        self.stroke.setPen(pen)
        self.stroke.setZValue(1100)
        window.scene.addItem(self.stroke)
        window.view.terrain_drawer = self
        self.reload()
        window.session.subscribe(self.on_change)
        window.controller.subscribe_selection(self.sync_selection)

    def reload(self):
        current = self.target.currentData()
        self.target.blockSignals(True)
        self.target.clear()
        for name, label in targets(self.editor.session.objects).items():
            self.target.addItem(f"{label} ({name})", name)
        index = self.target.findData(current)
        self.target.setCurrentIndex(max(index, 0))
        self.target.blockSignals(False)
        self._rows = {}
        self._object_layers = {}
        with QSignalBlocker(self.list):
            self.list.clear()
            for obj in shape_objects(self.editor.session.objects):
                row = self.list.count()
                self.list.addItem(f"{obj.layer.label}: {obj.id}")
                self.list.item(row).setData(Qt.UserRole, obj.id)
                self._rows[obj.id] = row
                self._object_layers[obj.id] = obj.layer.path[0]
        self._known_ids = set(self._rows)
        self.sync_selection(self.editor.controller.selection)

    def update_description(self):
        value = self.value.value()
        self.apply_button.setEnabled(value is not None and self.selected_id() is not None)
        self.draw_button.setEnabled(value is not None and not self.drawing)
        self.brush_button.setEnabled(self.brushing or (not self.drawing and value is not None))
        if value is None:
            text = "输入无效，请填写 0–255 的整数。未应用。"
        elif self.target.currentData() == "height":
            maximum = self.editor.map_dir.terrain.max_height
            text = f"高度灰度 {value} / 255 ≈ {value * (maximum or 0) / 255:.2f} 米"
        else:
            text = "材质叠加强度：0 透明，255 完全覆盖。"
        self.description.setText(text)
        self.value.setAccessibleDescription(text)

    def _update_mode(self):
        self.import_button.setEnabled(not self.drawing)
        self.brush_button.setChecked(self.brushing)
        self.target.setEnabled(not self.brushing)
        if self.brushing:
            self.mode.setText("高度笔刷｜左键涂画，松开应用一笔，Esc 退出")
        elif self.drawing:
            self.mode.setText(f"绘制中 · {len(self.points)} 点｜左键加点，Enter 完成，Esc 取消")
        else:
            self.mode.setText("2D / 3D 地形｜2D 拖动节点，双击列表定位")
        self.list.setEnabled(not self.drawing)
        self.search.setEnabled(not self.drawing)
        self.bake_button.setEnabled(not self.drawing)

    def begin_draw(self):
        if self.value.value() is None or self.drawing:
            return
        self.editor.edit_check.setChecked(True)
        self.editor.controller.select([])
        self.drawing = True
        self.points = []
        self.stroke.setPath(QPainterPath())
        self.editor.stack.currentWidget().setFocus()
        self.message.clear()
        self._update_mode()
        self.update_description()

    def toggle_brush(self, checked):
        if not checked:
            self.cancel()
            return
        self.target.setCurrentIndex(self.target.findData("height"))
        self.begin_draw()
        self.brushing = self.drawing
        self._update_mode()

    def choose_height(self):
        filename, _ = QFileDialog.getOpenFileName(self, "导入高度图（覆盖全图，可撤销）", "", "PNG (*.png)")
        if filename:
            self.import_height(filename)

    def import_height(self, filename):
        from rwrmap.core.height_paint import resolution, import_png, append_patch
        try:
            size = resolution(self.editor.map_dir)
            image = import_png(filename, size)
            append_patch(self.editor.session, self.editor.map_dir, image, (0, 0), size, self.original_pngs)
            self.message.setText(f"全图高度已覆盖为 {size}×{size} 的 8 位灰度，可撤销。")
        except (OSError, ValueError, Image.DecompressionBombError) as error:
            self.message.setText(f"导入失败：{error}")

    def abort_stroke(self):
        """丢弃失去鼠标捕获的一笔，不能把下一次按下接到旧轨迹。"""
        if self.brushing and self.points:
            self.points = []
            self.stroke.setPath(QPainterPath())
            self._clear_3d_line()
            self.message.setText("笔画中断，未应用。")

    def _auto_refresh(self):
        if self.drawing and self.points:
            self.timer.start()
            return
        self.refresh_preview()

    def finish_brush(self):
        if not self.brushing or not self.points:
            return
        from rwrmap.core.height_paint import paint
        try:
            paint(self.editor.session, self.editor.map_dir, self.points, self.radius.value(),
                  self.value.value(), baseline_pngs=self.original_pngs)
            self.message.setText("已应用一笔，可撤销。")
        except (ValueError, OSError) as error:
            self.message.setText(str(error))
        self.points = []
        self.stroke.setPath(QPainterPath())
        self._clear_3d_line()

    def _clear_3d_line(self):
        root = self.editor._view3d.rootObject()
        if root is not None:
            root.setProperty("terrainLine", [])

    def add_point(self, world):
        if not self.drawing:
            return False
        if self.brushing and self.points and world == self.points[-1]:
            return True
        self.points.append(world)
        self.message.clear()
        if not self.brushing:
            self._update_mode()
        path = self.stroke.path()
        if len(self.points) == 1:
            path.moveTo(world_to_scene(*world))
        else:
            path.lineTo(world_to_scene(*world))
        self.stroke.setPath(path)
        return True

    def key(self, key):
        if not self.drawing:
            return False
        if key == Qt.Key_Escape:
            self.cancel()
            return True
        if self.brushing:
            return True
        if key in (Qt.Key_Return, Qt.Key_Enter):
            if self.value.value() is None:
                self.message.setText("请先修正地形数值（0–255）。")
                return True
            try:
                oid = create_shape(self.editor.session, self.editor.map_dir,
                                   self.target.currentData(), self.points, self.value.value(),
                                   baseline_pngs=self.original_pngs)
            except ValueError as error:
                self.message.setText(str(error))
                return True
            self.cancel()
            if self.editor.view_box.currentIndex() == 1:
                self.editor.controller.select([oid])
            else:
                self.list.setCurrentRow(self._rows[oid])
            return True
        return True  # 绘制中不把 Delete/方向键交给物件编辑。

    def cancel(self):
        if not self.drawing:
            return
        self.drawing = False
        self.brushing = False
        self._clear_3d_line()
        self.message.clear()
        self._update_mode()
        self.update_description()
        self.points = []
        self.stroke.setPath(QPainterPath())

    def selected_id(self):
        selection = self.editor.controller.selection
        if self.drawing or len(selection) != 1:
            return None
        oid = next(iter(selection))
        return oid if oid in self._rows else None

    def sync_selection(self, selection):
        """控制器是唯一选择源，外部选择不应触发列表反向切视图。"""
        oid = self.selected_id()
        with QSignalBlocker(self.list):
            self.list.setCurrentRow(self._rows.get(oid, -1))
        self.delete_button.setEnabled(oid is not None)
        self.nodes_button.setEnabled(bool(oid and self.editor.controller.path_nodes(oid)))
        if oid:
            obj = self.editor.session.objects.object_by_id(oid)
            self.target.setCurrentIndex(self.target.findData(obj.layer.path[0]))
            self.value.setText(obj.element.get("data-rwrmap-value", "128"))
        self.update_description()

    def find_shape(self):
        oid = self.search.text().strip()
        if oid not in self._rows:
            self.message.setText("没有匹配的地形形状，请输入完整 ID。")
            return
        self.locate_shape(self.list.item(self._rows[oid]))
        self.list.setFocus()

    def edit_nodes(self):
        from rwrmap.ui.terrain_node_dialog import TerrainNodeDialog

        oid = self.selected_id()
        if oid and self.editor.controller.path_nodes(oid):
            dialog = TerrainNodeDialog(self, oid)
            dialog.exec()
            dialog.deleteLater()

    def _reselect_shape(self, item):
        if self.editor.view_box.currentIndex() != 0 or item.data(Qt.UserRole) != self.selected_id():
            self.select_shape(self.list.row(item))

    def locate_shape(self, item):
        if not self.drawing:
            self.message.clear()
            self._reselect_shape(item)
            self.editor._locate_object(item.data(Qt.UserRole))

    def select_shape(self, row):
        if row < 0 or self.drawing:
            return
        oid = self.list.item(row).data(Qt.UserRole)
        obj = self.editor.session.objects.object_by_id(oid)
        if obj is None:
            return
        self.editor.view_box.setCurrentIndex(0)
        self.editor.edit_check.setChecked(True)
        self.editor.scene.set_category_visible("bake_only", True)
        self.editor._refresh_selectable()
        self.editor.controller.select([oid])
        self.message.clear()
        if obj.terrain_nodes_readonly:
            self.message.setText("该路径含 A/S/Q/T，可整体移动和改值；节点编辑需先在 Inkscape 转为普通贝塞尔路径。")
        self.editor.overlay.update()

    def apply_value(self):
        oid = self.selected_id()
        if oid and self.value.value() is not None:
            self.editor.session.execute(SetShapeValue(oid, self.value.value()))

    def delete_shape(self):
        oid = self.selected_id()
        if oid:
            self.editor.session.execute(RemoveObject(oid))

    def on_change(self, change):
        from rwrmap.core.height_paint import PREFIX
        raster = any(oid and oid.startswith(PREFIX) for oid in change.object_ids)
        if raster:
            self.changed_layers.add("height")
        relevant = raster or bool(set(change.object_ids) & self._known_ids)
        self.changed_layers.update(self._object_layers[oid] for oid in change.object_ids if oid in self._object_layers)
        self.reload()
        self.changed_layers.update(self._object_layers[oid] for oid in change.object_ids if oid in self._object_layers)
        if relevant or set(change.object_ids) & self._known_ids:
            self.preview_stale = True
            if self.auto_preview.isChecked():
                self.preview_status.setText("地形已修改，等待更新预览…")
                self.timer.start()
            else:
                self.refresh_button.setEnabled(True)
                self.preview_status.setText("地形已修改，预览未更新（自动更新已关）；点「刷新预览」查看。")

    def _auto_preview_toggled(self, on):
        self.refresh_button.setVisible(not on)
        if not on and self.timer.isActive():
            self.timer.stop()
            self.preview_status.setText("预览待更新，请点击「刷新预览」。")
        if on and self.preview_stale:
            self.timer.start()

    def refresh_preview(self):
        if self.drawing and self.points:
            self.message.setText("请先结束当前笔画或按 Esc 取消。")
            return False
        self.timer.stop()
        try:
            raw = self.editor.session.objects.document.to_bytes()
            recipe = load_recipe(self.editor.map_dir, svg_bytes=raw)
            source_layers = {layer.path[0] for layer in self.editor.session.objects.root_layers}
            missing = sorted(layer for layer in self.changed_layers & source_layers
                             if layer.startswith("alpha_") and recipe.splat_for(layer) is None)
            if missing:
                raise BakeError("process.bat 未配置本次修改的遮罩：" + ", ".join(missing) + "；请补齐配方后再烘焙")
            images = {}
            for name, png_bytes in self.original_pngs.items():
                with Image.open(io.BytesIO(png_bytes)) as image:
                    images[name] = image.copy()
            result = bake(self.editor.map_dir, QtSvgRasterizer(), dry_run=True,
                          keep_intermediates=True,
                          svg_bytes=raw,
                          fallback_images=images,
                          raster_cache=self._raster_cache)
            if any(layer.startswith("alpha_") for layer in self.changed_layers):
                stale = [combo.output for combo in recipe.combines
                         if (self.editor.map_dir.path / combo.output).is_file()
                         and combo.output not in result.intermediates]
                if stale:
                    raise BakeError("合并遮罩无法同步，取消烘焙：" + ", ".join(stale) + "；请检查通道配方和输入 PNG")
            if self.message.text().startswith("地形预览失败："):
                self.message.clear()
            self.preview_result = result
            images.update(result.intermediates)
            self.editor._terrain_overrides = images
            recipe = load_recipe(self.editor.map_dir,
                                 svg_bytes=self.editor.session.objects.document.to_bytes())
            self.editor._live_heightmap = images.get(recipe.heightmap_output)
            self.editor._refresh_terrain()
            if self.editor.stack.currentWidget() is self.editor._view3d:
                self.editor._rebuild_view3d_if_stale()
            self.preview_status.setText("地形预览已更新；尚未写入烘焙 PNG。" + "；".join(result.warnings))
            self.preview_stale = False  # 只有成功才算不过期（失败时保留过期标记）
            return True
        except (BakeError, ValueError, OSError) as error:
            self.preview_stale = True
            self.preview_status.setText("地形预览失败，当前画面未更新。")
            self.message.setText(f"地形预览失败：{error}")
            return False

    def save_bake(self):
        self.timer.stop()
        try:
            if not self.refresh_preview():
                return
            result = self.preview_result
            outputs = {}
            for name, image in result.intermediates.items():
                stream = io.BytesIO()
                image.save(stream, format="PNG")
                outputs[name] = (self._saved_pngs.get(name), stream.getvalue())
            # 只恢复本窗口上次写过、已随撤销移除的输出，不碰无关 PNG。
            for name in self._last_outputs - result.intermediates.keys():
                outputs[name] = (self._saved_pngs.get(name), self._initial_pngs.get(name))
            if not self.editor._save(outputs=outputs):
                self.message.setText("烘焙未提交：" + self.editor.statusBar().currentMessage())
                return
            self._last_outputs = set(result.intermediates)
            self._saved_pngs.update({name: pair[1] for name, pair in outputs.items()})
            self.message.clear()
            self.preview_status.setText(f"SVG 已保存，烘焙 {len(result.intermediates)} 张地形图。" + "；".join(result.warnings))
        except (BakeError, ValueError, OSError) as error:
            self.message.setText(f"保存/烘焙失败：{error}")
