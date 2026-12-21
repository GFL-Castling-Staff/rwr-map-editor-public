"""离线制图协议 v1。一个请求一个临时编辑会话，永不在原图上写入。"""

import hashlib
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory

from rwrmap.core.commands import SetDescEntry, MacroCommand
from rwrmap.core.edit_controller import EditController
from rwrmap.core.editing import EditSession
from rwrmap.core.height_paint import paint
from rwrmap.core.rules import check_map
from rwrmap.core.terrain_shapes import create_shape


class BatchError(ValueError):
    def __init__(self, code, message, index=None):
        super().__init__(message)
        self.code = code
        self.index = index


def fields(data, required, optional=""):
    if not isinstance(data, dict):
        raise ValueError("需要 JSON 对象")
    missing = set(required.split()) - data.keys()
    extra = data.keys() - set((required + " " + optional).split())
    if missing or extra:
        raise ValueError(f"缺少字段 {sorted(missing)}，未知字段 {sorted(extra)}")


def number(v):
    if type(v) not in (float, int) or not math.isfinite(v) or abs(v) > 1e6:
        raise ValueError("需要有限数值")
    return v


def points(data, world):
    if not isinstance(data, list) or not 1 <= len(data) <= 5000:
        raise ValueError("每批应有 1–5000 个坐标")
    for pair in data:
        if not isinstance(pair, list) or len(pair) != 2 or not all(
                0 <= number(v) <= maximum for v, maximum in zip(pair, world)):
            raise ValueError(f"坐标须在地图范围 {world} 内")
    return [tuple(p) for p in data]


def object_record(obj):
    return {"id": obj.id, "name": obj.name, "layer": list(obj.layer.path) if obj.layer else [],
            "tag": obj.tag, "center": obj.world_center, "heading": obj.heading,
            "desc": obj.desc.to_dict()}


def check_ids(objects, ids):
    if not isinstance(ids, list) or not ids or not all(isinstance(x, str) and x for x in ids):
        raise ValueError("选中对象 ID 列表不能为空")
    if len(ids) != len(set(ids)):
        raise ValueError("选择中有重复 ID")
    wanted = set(ids)
    found = [o for o in objects.objects if o.id in wanted]
    if len(found) != len(ids) or {o.id for o in found} != wanted:
        raise ValueError("目标 ID 不存在或不唯一")
    return found


def publish(out, source, svg, images):
    """只导出变更集，不复制资源包、脚本或附件。不覆盖旧目录。"""
    out = Path(out).resolve()
    if out == source or source in out.parents or out.exists() or not out.parent.is_dir():
        raise BatchError("output_conflict", "输出必须是原图外尚不存在的目录，父目录须已存在")
    with TemporaryDirectory(dir=out.parent, prefix=".rwrmap-") as temp:
        folder = Path(temp) / "result"
        folder.mkdir()
        (folder / "objects.svg").write_bytes(svg)
        for name, image in images.items():
            if (Path(name).name != name or not name.lower().endswith(".png")
                    or any(c in name for c in "/\\:") or Path(name).is_reserved()):
                raise BatchError("invalid_output", "无效烘焙文件名")
            image.save(folder / name)
        folder.rename(out)


def execute(map_dir, request, *, out=None, rasterizer=None, roots=()):
    fields(request, "version operations", "source_sha256 bake")
    if type(request["version"]) is not int or request["version"] != 1:
        raise BatchError("version", "仅支持 version=1")
    ops = request["operations"]
    if not isinstance(ops, list) or len(ops) > 5000 or type(request.get("bake", False)) is not bool:
        raise BatchError("invalid_request", "operations 必须为至多 5000 步的数组，bake 为布尔值")
    objects = map_dir.load_objects()
    session = EditSession(objects=objects)
    controller = EditController(session)
    controller.snap.grid_enabled = controller.snap.angle_enabled = False
    source = hashlib.sha256(objects.document.raw).hexdigest()
    if request.get("source_sha256", source) != source:
        raise BatchError("conflict", "原始 SVG 与预期不符，请重新查询")
    results = []
    world = map_dir.world_size
    for i, op in enumerate(ops):
        try:
            name = op["op"]
            result = {"op": name}
            if name == "query":
                fields(op, "op", "ids layer template offset limit")
                limit, offset = op.get("limit", 100), op.get("offset", 0)
                if type(limit) is not int or type(offset) is not int or not 1 <= limit <= 1000 or offset < 0:
                    raise ValueError("limit 应在 1–1000 之间，offset 为非负整数")
                candidates = check_ids(objects, op["ids"]) if "ids" in op else objects.objects
                matches = [o for o in candidates if o.id and
                           ("layer" not in op or (o.layer and o.layer.label == op["layer"])) and
                           ("template" not in op or o.desc.to_dict().get("template") == op["template"])]
                result.update(total=len(matches), items=[object_record(o) for o in matches[offset:offset+limit]])
            elif name == "palette":
                fields(op, "op")
                result["items"] = [{"source": p.source_id, "name": p.name, "kind": p.kind}
                                   for p in controller.palette()]
            elif name == "select":
                fields(op, "op ids")
                check_ids(objects, op["ids"])
                controller.select(op["ids"])
            elif name in ("move", "heading", "set", "delete"):
                selected = check_ids(objects, sorted(controller.selection))
                if name == "move":
                    fields(op, "op dx dy")
                    dx, dy = number(op["dx"]), number(op["dy"])
                    points([[o.world_center[0]+dx, o.world_center[1]+dy] for o in selected], world)
                    controller.move_selection(dx, dy)
                elif name == "heading":
                    fields(op, "op degrees")
                    controller.set_heading(number(op["degrees"]))
                elif name == "set":
                    fields(op, "op key value")
                    key, value = op["key"], op["value"]
                    if not isinstance(key, str) or not key.isidentifier() or not isinstance(value, str) or any(
                            c in value for c in ";=\r\n"):
                        raise ValueError("只允许一个普通属性键和单个字符串值")
                    session.execute(MacroCommand([SetDescEntry(o.id, key, value) for o in selected], "批量改属性"))
                else:
                    fields(op, "op")
                    result["deleted"] = controller.delete_selection()
            elif name == "place":
                fields(op, "op source points", "mode")
                check_ids(objects, [op["source"]])
                item = next((p for p in controller.palette() if p.source_id == op["source"]), None)
                if not item:
                    raise ValueError("source 必须来自 palette")
                created = [controller.place_at(item, x, y, mode=op.get("mode"))
                           for x, y in points(op["points"], world)]
                controller.select(created)
                result["created"] = created
            elif name == "polygon":
                fields(op, "op layer points value")
                if type(op["value"]) is not int:
                    raise ValueError("灰度须为整数")
                oid = create_shape(session, map_dir, op["layer"], points(op["points"], world), op["value"])
                controller.select([oid])
                result["created"] = [oid]
            elif name == "brush":
                fields(op, "op points radius value")
                result["created"] = [paint(session, map_dir, points(op["points"], world),
                                           number(op["radius"]), op["value"])]
            elif name in ("undo", "redo"):
                fields(op, "op")
                change = session.undo() if name == "undo" else session.redo()
                if not change:
                    raise ValueError("没有可撤销或重做的操作")
                controller.clear_selection()
                controller.invalidate_index()
            elif name == "check":
                fields(op, "op")
                result["report"] = check_map(map_dir, objects=objects, extra_package_roots=roots).to_dict()
            elif name == "status":
                fields(op, "op")
                result.update(dirty=session.dirty, undo=session.can_undo, redo=session.can_redo)
            else:
                raise ValueError(f"未知操作 {name}")
            result["selection"] = sorted(controller.selection)
            results.append(result)
        except (ValueError, KeyError, IndexError, TypeError, OSError, ArithmeticError, AttributeError) as error:
            raise BatchError("invalid_operation", str(error), i) from error

    raw = objects.document.to_bytes()
    images, warnings = {}, []
    if request.get("bake"):
        from rwrmap.core.bake import bake
        baked = bake(map_dir, rasterizer, dry_run=True, keep_intermediates=True, svg_bytes=raw)
        images, warnings = baked.intermediates, baked.warnings
    reply = dict(version=1, ok=True, dry_run=out is None, source_sha256=source, world_size=world,
                 result_sha256=hashlib.sha256(raw).hexdigest(), results=results, images=sorted(images),
                 warnings=warnings)
    json.dumps(reply, allow_nan=False)
    if out is not None:
        publish(out, map_dir.path.resolve(), raw, images)
    return reply
