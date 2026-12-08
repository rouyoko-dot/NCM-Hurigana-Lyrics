# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置：便携版（onedir）。

设计要点：
- onedir：exe + _internal 同级，启动快；用户数据目录是 exe 旁边的 data/，
  整个文件夹复制走就能带着设置、纠错库、对准记忆、歌词缓存一起搬。
- 只打程序资源（assets 图标、日文字形对照表），绝不打包 data 下的用户数据。
- windowed：双击不弹黑框；日志由 main.py 重定向到 data/run.log。
"""

import os

import janome
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

# 不再写死绝对路径：spec 在 work/packaging 下，src 在 work/src 下，
# 用 PyInstaller 提供的 SPECPATH 算相对位置，项目换目录也能正常打包。
try:
    _SPEC_DIR = os.path.abspath(SPECPATH)
except NameError:
    _SPEC_DIR = os.getcwd()
SRC = os.path.join(os.path.dirname(_SPEC_DIR), "src")
JANOME_SYSDIC = os.path.join(os.path.dirname(janome.__file__), "sysdic")

# 程序资源 → 打包进 _internal
datas = [
    (os.path.join(SRC, "assets"), "assets"),
    (os.path.join(SRC, "data", "japanese_variants.json"), "data"),
    # 读音候选表 / 英文外来语表：注音时会读，属于程序资源，不是用户数据
    (os.path.join(SRC, "data", "reading_candidates.json"), "data"),
    (os.path.join(SRC, "data", "loanwords_en.json"), "data"),
]
# janome 的词典数据（如果有非 .py 的附属文件）一并带上
datas += collect_data_files("janome")

# 关键（打包踩坑）：janome 的 Tokenizer 默认用 mmap 模式，
# mmap_entries() 会直接 open() 这些词典文件并按字节偏移读取，不走 import。
# PyInstaller 默认把 .py 压进 PYZ，磁盘上不存在 → 冻结版必然报
#   FileNotFoundError: ..._internal\janome\sysdic\entries_compact0.py
# 进而注音初始化失败、抓到的歌词无法载入（"启动后不会自动抓歌词"就是这个）。
# 所以要把词典文件按普通文件复制到 _internal/janome/sysdic/。
datas += [
    (os.path.join(JANOME_SYSDIC, name), "janome/sysdic")
    for name in os.listdir(JANOME_SYSDIC)
    if name.startswith(("entries_compact", "entries_extra", "entries_buckets"))
]

# winrt 是动态导入的，PyInstaller 静态分析看不到，需要显式列出
hiddenimports = [
    "winrt.windows.media.control",
    "winrt.windows.foundation",
    "winrt.windows.foundation.collections",
    "winrt.windows.storage.streams",
]
# 关键：janome/sysdic 里的词典是 entries_compact0.py 这类"数据模块"，
# janome 用 `from . import entries_compact0` 动态导入。PyInstaller 的静态分析
# 抓不到（它们在函数内 try/except 里），冻结版会报
# FileNotFoundError: ..._internal\janome\sysdic\entries_compact0.py，
# 导致注音初始化失败、抓到的歌词无法载入。
# 用 collect_submodules 把所有 janome 子模块打进 PYZ 即可。
hiddenimports += collect_submodules("janome")

a = Analysis(
    [os.path.join(SRC, "main.py")],
    pathex=[SRC],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    # 只排除明显用不到的大件，避免把 QtWebEngine 之类拖进来
    excludes=[
        "tkinter",
        "PySide6.QtWebEngineCore",
        "PySide6.QtWebEngineWidgets",
        "PySide6.QtQml",
        "PySide6.QtQuick",
        "PySide6.QtMultimedia",
        "PySide6.QtCharts",
        "PySide6.QtDataVisualization",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="NCM-Hurigana-Lyrics",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=os.path.join(SRC, "assets", "app.ico"),
    # 把版本号、版权写进 exe 的文件属性（右键 → 属性 → 详细信息）
    version=os.path.join(_SPEC_DIR, "version_info.txt"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    # 便携版文件夹名与 exe 名保持一致（均为英文）
    name="NCM-Hurigana-Lyrics",
)
