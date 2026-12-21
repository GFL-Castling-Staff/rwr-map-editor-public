"""rwrmap 命令行入口。"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from rwrmap import __version__


def _add_packages_option(parser: argparse.ArgumentParser) -> None:
    """``--packages``：额外的 ``media/packages`` 根目录，可重复。

    创意工坊的 mod 装在 ``workshop/content/270150/<id>/media/packages`` 下，
    那个根目录里只有 mod 自己、没有 vanilla——不补上的话模板与载具的存在性检查
    会整条跳过（跳过时报告里会有一条 info 说明原因）。
    """
    parser.add_argument(
        "--packages",
        action="append",
        default=[],
        metavar="目录",
        help="额外的 media/packages 根目录，可重复；创意工坊的 mod 需要它才能看见 vanilla",
    )


def build_parser() -> argparse.ArgumentParser:
    """构造顶层参数解析器。"""
    parser = argparse.ArgumentParser(
        prog="rwrmap",
        description="Running with Rifles 地图工具链",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"rwrmap {__version__}",
    )
    subparsers = parser.add_subparsers(dest="command", metavar="<command>")

    preview = subparsers.add_parser("preview", help="打开地图预览窗口")
    preview.add_argument("map_dir", help="地图目录，如 …/vanilla/maps/map1")
    _add_packages_option(preview)

    batch = subparsers.add_parser("batch", help="离线 JSON 制图；默认预演，不修改原图")
    batch.add_argument("map_dir")
    batch.add_argument("request", help="UTF-8 JSON 文件或 - 读取标准输入")
    batch.add_argument("--out", help="导出至原图外的新目录")
    _add_packages_option(batch)

    check = subparsers.add_parser("check", help="校验一张地图并打印报告")
    check.add_argument("map_dir", help="地图目录")
    check.add_argument("--json", action="store_true", help="输出 JSON 而非文本")
    check.add_argument(
        "--show-skipped", action="store_true", help="一并列出未执行的规则"
    )
    _add_packages_option(check)

    bake = subparsers.add_parser("bake", help="从 objects.svg 烘焙引擎要读的 PNG")
    bake.add_argument("map_dir", help="地图目录")
    bake.add_argument("-o", "--out", help="输出目录，默认就地覆盖")
    bake.add_argument("--map-view", action="store_true", help="一并生成 map.png（较慢）")
    bake.add_argument("--dry-run", action="store_true", help="只报告要生成什么，不落盘")
    bake.add_argument(
        "--size", type=int, default=2048, help="栅格化中间图边长，默认 2048"
    )

    new = subparsers.add_parser("new", help="从零新建一张最小可加载地图")
    new.add_argument("map_dir", help="要创建的地图目录，如 …/vanilla/maps/my_map（须不存在或为空）")
    new.add_argument("--name", help="地图名，默认取目录名")
    new.add_argument("--size", type=int, default=1024, metavar="米",
                     help="世界边长（米，正方形），默认 1024")
    new.add_argument("--page-size", type=int, default=513, metavar="px",
                     help="高度图边长/PageSize，默认 513")
    new.add_argument("--max-height", type=int, default=25, metavar="米",
                     help="高度上限（米），默认 25")
    new.add_argument("--factions", type=int, default=2, help="阵营数（≥2），默认 2")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """入口函数，返回进程退出码。"""
    # Windows 上输出给管道的中文及 JSON 统一为 UTF-8，避免系统代码页丢失字符。
    if argv is None:
        for stream in (sys.stdout, sys.stderr):
            if hasattr(stream, "reconfigure") and not stream.isatty():
                stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command is None:
        parser.print_help()
        return 0
    if args.command == "batch":
        return _cmd_batch(args)
    if args.command == "check":
        return _cmd_check(args)
    if args.command == "preview":
        return _cmd_preview(args)
    if args.command == "bake":
        from rwrmap.core.bake import BakeError
        try:
            return _cmd_bake(args)
        except (BakeError, OSError) as error:
            print(f"烘焙失败：{error}", file=sys.stderr)
            return 2
    if args.command == "new":
        return _cmd_new(args)

    parser.error(f"未实现的子命令：{args.command}")
    return 2  # pragma: no cover —— parser.error 会直接退出


def _load(path_str: str):
    from pathlib import Path

    from rwrmap.core.map_dir import MapDirectory

    path = Path(path_str)
    if not path.is_dir():
        raise SystemExit(f"不是目录：{path}")
    return MapDirectory.load(path)


def _cmd_check(args) -> int:
    """校验一张地图。返回码：有 error 为 1，否则 0。"""
    import json

    from rwrmap.core.rules import check_map

    report = check_map(_load(args.map_dir), extra_package_roots=args.packages)
    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(report.to_text(show_skipped=args.show_skipped))
    return 0 if report.ok else 1


def _cmd_bake(args) -> int:
    """烘焙。栅格化要 Qt，所以在这里才 import。"""
    from rwrmap.core.bake import bake, load_recipe
    from rwrmap.ui.rasterize import QtSvgRasterizer

    map_dir = _load(args.map_dir)
    recipe = load_recipe(map_dir)
    print(f"配方来源：{recipe.source}")
    for splat in recipe.splats:
        blur = f"模糊 r={splat.blur_radius:g}" if splat.blur_radius else "不模糊"
        negate = "，反相" if splat.negate else ""
        print(f"  {splat.layer:22s} → {splat.output:32s} {blur}{negate}")
    for combo in recipe.combines:
        print(f"  打包 {' + '.join(combo.inputs)} → {combo.output}")

    result = bake(
        map_dir,
        QtSvgRasterizer(),
        out_dir=args.out,
        size=args.size,
        map_view=args.map_view,
        dry_run=args.dry_run,
    )
    if args.dry_run:
        names = ", ".join(result.skipped)
        print(f"\n[dry-run] 会生成 {len(result.skipped)} 个文件：{names}")
    else:
        print(f"\n已生成 {len(result.written)} 个文件到 {args.out or args.map_dir}")
        for path in result.written:
            print(f"  {path.name}")
    for warning in result.warnings:
        print(f"  ⚠ {warning}")
    return 0


def _cmd_new(args) -> int:
    """从零新建一张最小可加载地图，并顺手自检零校验错误。"""
    from pathlib import Path

    from rwrmap.core.map_dir import MapDirectory
    from rwrmap.core.new_map import NewMapSpec, create_new_map
    from rwrmap.core.rules import check_map

    dest = Path(args.map_dir)
    spec = NewMapSpec(
        name=args.name or dest.name,
        world_size_m=args.size,
        page_size=args.page_size,
        max_height=args.max_height,
        factions=args.factions,
    )
    try:
        written = create_new_map(dest, spec)
    except (FileExistsError, ValueError) as exc:
        raise SystemExit(str(exc))

    print(f"已生成 {len(written)} 个文件到 {dest}：")
    for path in written:
        print(f"  {path.name}")


    report = check_map(MapDirectory.load(dest))
    if report.errors:
        print("\n⚠ 自检发现 error（不该发生，请报告）：")
        for finding in report.errors:
            print(f"  {finding.rule_id}: {finding.message}")
        return 1
    print(f"\n自检通过：零校验错误（{spec.factions} 阵营 / {spec.world_size_m}m 平地）。")
    print(
        f"进游戏试跑：\n"
        f"  rwr_game.exe debugmode map=media\\packages\\vanilla\\maps\\{dest.name}"
    )
    return 0


def _cmd_batch(args) -> int:
    import json
    from pathlib import Path
    from rwrmap.core.batch import BatchError, execute
    from rwrmap.core.map_dir import MapDirectory

    try:
        raw = (sys.stdin.buffer.read() if args.request == "-" else Path(args.request).read_bytes())
        def unique(pairs):
            obj = {}
            for k, value in pairs:
                if k in obj:
                    raise BatchError("duplicate_key", f"JSON 字段重复：{k}")
                obj[k] = value
            return obj

        request = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique)
        rasterizer = None
        if isinstance(request, dict) and request.get("bake") is True:
            from rwrmap.ui.rasterize import QtSvgRasterizer
            rasterizer = QtSvgRasterizer()
        reply = execute(MapDirectory.load(args.map_dir), request, rasterizer=rasterizer,
                        roots=args.packages, out=args.out)
    except Exception as error:
        detail = {"code": error.code if isinstance(error, BatchError) else "request_failed",
                  "index": getattr(error, "index", None), "message": str(error)}
        reply = {"version": 1, "ok": False, "error": detail}
    print(json.dumps(reply, ensure_ascii=True, allow_nan=False))
    return 0 if reply["ok"] else 2


def _cmd_preview(args) -> int:
    """打开预览窗口。UI 依赖在这里才 import，免得 check 也要拉起 Qt。"""
    from rwrmap.ui.view3d import force_d3d11

    force_d3d11()  # 必须在任何 Qt 对象之前
    from rwrmap.ui.preview_window import main as preview_main

    argv = [args.map_dir]
    for root in args.packages:
        argv += ["--packages", root]
    return preview_main(argv)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
