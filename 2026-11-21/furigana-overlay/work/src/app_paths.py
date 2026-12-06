# -*- coding: utf-8 -*-
"""统一管理"程序在哪、资源在哪、用户数据写在哪"。

两种运行方式的行为差异（这是打包版和源码版唯一需要区分的底层差异）：

- 源码版（python main.py）：
    APP_DIR   = work/src
    DATA_DIR  = work/src/data        （用户数据与代码在一起，方便开发）
    ASSETS_DIR= work/src/assets

- 打包版（PyInstaller onedir，双击 exe）：
    APP_DIR   = exe 所在目录          （数据目录就在 exe 旁边，整个文件夹可搬走）
    DATA_DIR  = exe 同级 data/
    ASSETS_DIR= _internal/assets      （资源随程序打包，只读）

用户要求"数据随程序文件夹移动即可整体带走"，所以 DATA_DIR 必须跟着 exe 走，
不能写到 %APPDATA%；而图标、字形对照表这些是程序资源，放在 _internal 里。
"""

import os
import sys

# PyInstaller 打包后 sys.frozen 为 True
IS_FROZEN = bool(getattr(sys, "frozen", False))

_CODE_DIR = os.path.dirname(os.path.abspath(__file__))


def _app_dir() -> str:
    """程序"主体"所在目录：源码版是 src，打包版是 exe 同级。"""
    if IS_FROZEN:
        return os.path.dirname(os.path.abspath(sys.executable))
    return _CODE_DIR


def _resource_dir() -> str:
    """只读资源目录：源码版是 src，打包版是 _internal（sys._MEIPASS）。"""
    if IS_FROZEN:
        return getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(sys.executable)))
    return _CODE_DIR


APP_DIR = _app_dir()
DATA_DIR = os.path.join(APP_DIR, "data")
RES_DIR = _resource_dir()
ASSETS_DIR = os.path.join(RES_DIR, "assets")
