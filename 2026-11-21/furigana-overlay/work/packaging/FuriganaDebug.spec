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
    # 读音候选表 / 英文外来语表：注音时会读，调试版也要带上
    (os.path.join(SRC, "data", "reading_candidates.json"), "data"),
    (os.path.join(SRC, "data", "loanwords_en.json"), "data"),
]
# janome 的词典（sysdic/*.gz）必须一起带上，否则注音会退化成失败
datas += collect_data_files("janome")
# janome 默认用 mmap 直接读 sysdic 里的词典文件，必须按普通文件放到 _internal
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
# janome 的词典模块是动态导入的，静态分析抓不到，需要显式收集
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
    name="网易云振假名桌面歌词-调试",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    icon=os.path.join(SRC, "assets", "app.ico"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="网易云振假名桌面歌词-调试",
)

