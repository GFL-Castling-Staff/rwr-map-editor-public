# RWR Map Editor

用于 **Running with Rifles** 的非官方桌面地图编辑器。可以在 2D 和 3D 视图里摆放物件、编辑地形，也能从命令行校验地图、烘焙 PNG 或执行本地 JSON 批处理。

仓库只提供工具源码和自造测试数据。游戏、Mod、地图和模型由使用者另行提供。第一次编辑已有地图时，请先复制整个地图目录，保留原文件。

## 安装

推荐 **Windows 64 位和 Python 3.12**。在仓库根目录打开 PowerShell，执行以下命令。示例直接调用虚拟环境里的程序，无须激活环境。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\rwrmap.exe --help
```

Windows 下的 Python 3.12 环境会安装 OGRE 网格转换依赖。其他 Python 版本和平台的真实网格预览尚未验证。转换依赖或模型缺失时可以关闭「显示真实模型」，使用示意体编辑。

## 试做第一张图

在一个空工作目录中新建地图，检查文件并试算烘焙。最后一条命令打开编辑器。

```powershell
$editor = ".\.venv\Scripts\rwrmap.exe"
& $editor new .\my_map --name Demo
& $editor check .\my_map
& $editor bake .\my_map --dry-run
& $editor preview .\my_map
```

空白新图已有初始高度图，尚未绘制矢量地形时，烘焙预演会提示保留原高度图并生成 0 个文件。

打开已有地图时，将 `my_map` 换成包含 `objects.svg` 的副本目录。若没有找到游戏，请在「模型与资源包」里添加游戏安装目录或对应的 `media/packages`，也可以将环境变量 `RWR_ROOT` 设为安装目录。命令行可通过 `--packages` 补充资源根。

## 保存与导出

- **Ctrl+S** 保存 SVG。需要把地形写入 PNG 时，选择「保存并烘焙地形」。
- **命令行烘焙** 默认写入地图目录，第一次使用建议加 `--dry-run` 查看输出计划，或用 `--out` 指向另一目录。配方中的通道和输出文件须为同一目录下的普通 PNG，不能使用子目录、链接或设备名。
- **批处理** 默认预演。下面的请求只查询状态。加 `--out` 可以导出变更集，输出目录必须是原地图之外的新目录。

```powershell
'{"version":1,"operations":[{"op":"status"}]}' | & $editor batch .\my_map -
```

道具使用本地网格和贴图。建筑、树木、墙体、物件拾取范围和坡地支撑均存在近似，发布地图前请在游戏中复核。校验通过只表示未触发当前规则。

## 文档和开发

- [操作、资源配置与恢复](docs/使用手册.md)
- [本地批量制图接口 v1](docs/批量制图.md)
- [依赖与分发范围](THIRD_PARTY.md)

开发者可在虚拟环境中安装测试依赖。测试使用合成数据，无需提供实际游戏目录。

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
$env:QT_QPA_PLATFORM = "offscreen"
.\.venv\Scripts\python.exe -m pytest -q
Remove-Item Env:QT_QPA_PLATFORM
```

在 Windows 本机用 PowerShell 7 构建桌面程序时，安装 `.[package]` 依赖后运行 `.\packaging_win\build.ps1`。输出位于 `dist`，须保留整个目录。构建脚本不会自动核准对外分发。

## 许可证

本项目源码采用 [MIT 许可证](LICENSE)。游戏和 Mod 资源不随源码提供。第三方组件适用各自的许可，详见 [依赖与分发范围](THIRD_PARTY.md)。
