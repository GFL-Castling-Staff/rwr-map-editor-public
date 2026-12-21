param([string]$BuildName = "RWRMap")
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)
if ($BuildName -notmatch '^[A-Za-z0-9_-]+$') { throw "构建名称只能含字母、数字、横线或下划线" }
if (Test-Path -LiteralPath "dist/$BuildName") { throw "输出目录已存在，请改用新名称" }
& .venv/Scripts/python.exe -B -m PyInstaller --onedir --hide-console hide-early --noupx --log-level WARN --name $BuildName --workpath build/freeze --specpath build/spec --paths "$PWD/src" --add-data "$PWD/src/rwrmap/ui/qml/preview3d.qml:rwrmap/ui/qml" --collect-binaries Ogre --hidden-import Ogre._Ogre "$PWD/packaging_win/launcher.py"
if ($LASTEXITCODE) { throw "打包失败" }
Copy-Item -LiteralPath "docs/使用手册.md","docs/批量制图.md","LICENSE","THIRD_PARTY.md" -Destination "dist/$BuildName"


$licenses = New-Item -ItemType Directory -Path "dist/$BuildName/licenses"
$site = ".venv/Lib/site-packages"
foreach ($pkg in "ogre_python","pyside6","pyside6_essentials","pyside6_addons","shiboken6","lxml","pillow") {
    $info = Get-ChildItem -Path "$site/$pkg-*.dist-info" -Directory | Select-Object -First 1
    if (!$info) { throw "缺少 $pkg 安装信息" }
    $dest = New-Item -ItemType Directory -Path (Join-Path $licenses.FullName $info.Name)
    Get-ChildItem -LiteralPath $info.FullName -Filter "LICENSE*" | Copy-Item -Destination $dest.FullName -Recurse
}
