# 依赖与分发范围

本仓库提供编辑器源代码、合成测试样例和本地构建脚本。未附带游戏资源、第三方安装包、转换缓存或预构建的桌面程序。游戏名称仅用于标识兼容目标。

下表根据开发验证环境中已安装 Python 包的发行元数据整理。安装约束见 [pyproject.toml](pyproject.toml)。实际使用的版本和所含组件可能不同，分发前请查阅各依赖所附的完整许可和声明。

| 依赖 | 验证版本 | 用途 | 包元数据列出的许可 |
|---|---|---|---|
| lxml | 6.1.1 | 解析 XML 和 SVG | BSD-3-Clause |
| Pillow | 12.3.0 | PNG、地形与贴图处理 | MIT-CMU |
| PySide6、Essentials、Addons、shiboken6 | 6.11.1 | Qt 界面、Qt Quick 3D | LGPL-3.0-only 或 GPL-2.0-only 或 GPL-3.0-only |
| ogre-python | 14.2.3 | Windows 本地网格转换 | MIT |
| pytest | 9.1.1 | 测试 | MIT |
| PyInstaller | 6.22.3 | Windows 本地构建 | GPLv2 或更高版本，附打包例外 |

如需另行分发二进制包，请核对实际打包的 Qt 模块、插件、图像编解码器、OGRE、Python 运行时及其他随包组件的授权和声明。仅收集 Python 包顶层许可证文件不足以完成这项检查。

上表只列出第三方依赖。本项目源码采用 [MIT 许可证](LICENSE)，该许可证不涵盖第三方组件及游戏资源。
