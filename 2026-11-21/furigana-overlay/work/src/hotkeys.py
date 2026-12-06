# -*- coding: utf-8 -*-
"""全局快捷键：用 Windows 的 RegisterHotKey 注册，不要求窗口有焦点。

为什么不用 Qt 的 QShortcut：
QShortcut 只在程序自己的窗口获得焦点时才触发；用户平时是在网易云里点歌，
焦点不在我们窗口上，必须用系统级热键。

实现方式：
- RegisterHotKey(hWnd=None, ...)：注册成"本线程"的热键，
  按下后系统会往本程序的消息队列投递 WM_HOTKEY；
- 用 Qt 的 QAbstractNativeEventFilter 接收这条消息，再发成信号；
- 没有默认值：settings.json 里是空字符串就一个都不注册。

约束（在录入/解析时检查，失败会返回可读原因，不静默吞掉）：
- 必须带 Ctrl / Alt / Shift / Win 中至少一个修饰键；
- 主键支持 A~Z、0~9、F1~F24、方向键、Home/End/PageUp/PageDown、
  Insert/Delete、Space/Tab/Enter/Backspace。
"""

import ctypes
from ctypes import wintypes

from PySide6.QtCore import QAbstractNativeEventFilter, QObject, Signal

# ---- Windows 常量 ----
WM_HOTKEY = 0x0312
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000          # 按住不放时只触发一次
ERROR_HOTKEY_ALREADY_REGISTERED = 1409

# 使用 use_last_error=True，RegisterHotKey 失败后能拿到真实错误码
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int,
                                   wintypes.UINT, wintypes.UINT]
_user32.RegisterHotKey.restype = wintypes.BOOL
_user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.UnregisterHotKey.restype = wintypes.BOOL

# 动作 → 给人看的名字（冲突提示、日志共用）
ACTION_LABELS = {
    "lock": "锁定/解锁",
    "topmost": "置顶/取消",
    "visible": "显示/隐藏",
}

# 特殊键的别名 → 标准名。Qt 的 QKeySequence 也会用 PgUp / Ins / Del 这类缩写。
_KEY_ALIASES = {
    "PGUP": "PageUp", "PAGEUP": "PageUp",
    "PGDN": "PageDown", "PAGEDOWN": "PageDown",
    "INS": "Insert", "INSERT": "Insert",
    "DEL": "Delete", "DELETE": "Delete",
    "ESC": "Escape", "ESCAPE": "Escape",
    "RETURN": "Enter", "ENTER": "Enter",
    "SPACE": "Space", "TAB": "Tab", "BACKSPACE": "Backspace",
    "LEFT": "Left", "UP": "Up", "RIGHT": "Right", "DOWN": "Down",
    "HOME": "Home", "END": "End",
}

# 标准名 → Windows 虚拟键码
_SPECIAL_VK = {
    "PageUp": 0x21, "PageDown": 0x22, "End": 0x23, "Home": 0x24,
    "Left": 0x25, "Up": 0x26, "Right": 0x27, "Down": 0x28,
    "Insert": 0x2D, "Delete": 0x2E,
    "Space": 0x20, "Tab": 0x09, "Enter": 0x0D, "Backspace": 0x08,
}


class HotkeyError(ValueError):
    """组合键不合法（缺修饰键、缺主键、键名不认识）。"""


def _canonical_key(token: str):
    """把用户/ Qt 给的主键名统一成标准名；不认识返回 None。"""
    if len(token) == 1 and token.upper() in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789":
        return token.upper()
    upper = token.upper()
    if upper in _KEY_ALIASES:
        return _KEY_ALIASES[upper]
    if upper.startswith("F") and upper[1:].isdigit():
        number = int(upper[1:])
        if 1 <= number <= 24:
            return f"F{number}"
    return None


def _key_vk(name: str) -> int:
    """标准主键名 → 虚拟键码。"""
    if len(name) == 1:
        return ord(name)
    if name.startswith("F") and name[1:].isdigit():
        return 0x70 + int(name[1:]) - 1
    return _SPECIAL_VK[name]


def format_combo(mods: int, key: str) -> str:
    """把修饰键位 + 主键拼成固定顺序的可读文本。"""
    names = []
    if mods & MOD_CONTROL:
        names.append("Ctrl")
    if mods & MOD_ALT:
        names.append("Alt")
    if mods & MOD_SHIFT:
        names.append("Shift")
    if mods & MOD_WIN:
        names.append("Win")
    names.append(key)
    return "+".join(names)


def normalize_combo(combo: str) -> str:
    """把组合键文本统一成「Ctrl+Alt+Shift+Win+主键」的固定顺序。

    不合法时抛 HotkeyError，由调用方转成界面提示。
    """
    mods, _vk, key = parse_combo(combo)
    return format_combo(mods, key)


def parse_combo(combo: str):
    """解析 "Ctrl+Alt+L" → (修饰键位, 虚拟键码, 标准主键名)。"""
    text = (combo or "").strip()
    if not text:
        raise HotkeyError("未设置")
    parts = [p.strip() for p in text.split("+") if p.strip()]
    mods = 0
    key = None
    for part in parts:
        low = part.lower()
        if low in ("ctrl", "control"):
            mods |= MOD_CONTROL
        elif low == "alt":
            mods |= MOD_ALT
        elif low == "shift":
            mods |= MOD_SHIFT
        elif low in ("win", "meta"):
            mods |= MOD_WIN
        else:
            if key is not None:
                raise HotkeyError("组合键里只能有一个主键")
            key = part
    if key is None:
        raise HotkeyError("缺少主键（例如 L、F9）")
    canonical = _canonical_key(key)
    if canonical is None:
        raise HotkeyError(f"不支持这个主键：{key}（可用字母/数字/F1~F24/方向键等）")
    if not mods:
        raise HotkeyError("至少要有 Ctrl / Alt / Shift / Win 中的一个修饰键")
    return mods, _key_vk(canonical), canonical


class _WinHotkeyFilter(QAbstractNativeEventFilter):
    """只负责接 Windows 消息，再转给 HotkeyManager。

    为什么不让 HotkeyManager 直接继承 QAbstractNativeEventFilter：
    Qt 的 Python 绑定对"QObject + 原生事件过滤器"的多重继承支持不稳定，
    分开成两个类可以确保 C++ 侧真的会调用到 nativeEventFilter。
    """

    def __init__(self, owner):
        super().__init__()
        self._owner = owner

    def nativeEventFilter(self, event_type, message):
        return self._owner.handle_native_event(event_type, message)


class HotkeyManager(QObject):
    """管理三个全局热键的注册与触发。

    triggered 信号带动作名（lock / topmost / visible），
    具体做什么由 main 里连接，热键模块不碰界面状态。
    """

    triggered = Signal(str)

    def __init__(self, app):
        super().__init__()
        self._app = app
        self._next_id = 0xA100          # 随便挑一个不冲突的起点
        self._id_to_action = {}         # 热键 ID → 动作名
        self._action_to = {}            # 动作名 → {combo, normalized, id}
        self._filter = _WinHotkeyFilter(self)
        app.installNativeEventFilter(self._filter)

    # ------------------------------------------------------------------
    # 注册 / 注销
    # ------------------------------------------------------------------
    def register(self, action: str, combo: str):
        """注册或替换某个动作的热键，返回 (成功?, 提示文字)。

        传空字符串表示清除绑定（一定成功）。
        """
        if not (combo or "").strip():
            self.unregister(action)
            return True, ""
        try:
            mods, vk, key = parse_combo(combo)
        except HotkeyError as exc:
            return False, str(exc)
        # 用于显示、查重和写日志的完整文本（例如 Ctrl+Alt+F9）
        normalized = format_combo(mods, key)

        # 同一个组合不能同时绑两个动作（自己覆盖自己除外）
        for other, info in self._action_to.items():
            if other != action and info["normalized"] == normalized:
                label = ACTION_LABELS.get(other, other)
                return False, f"{normalized} 已经被「{label}」占用，换一个组合"

        current = self._action_to.get(action)
        if current and current["normalized"] == normalized:
            return True, ""

        hotkey_id = self._next_id
        self._next_id += 1
        # 先注册新组合，成功后再注销旧组合。
        # 反过来做的话，新组合被别的程序占用时，旧快捷键已经没了，
        # 用户会莫名其妙失去原来的快捷键。
        # MOD_NOREPEAT：按住不放时只触发一次，避免连续切换
        if not _user32.RegisterHotKey(None, hotkey_id, mods | MOD_NOREPEAT, vk):
            error = ctypes.get_last_error()
            if error == ERROR_HOTKEY_ALREADY_REGISTERED:
                return False, f"{normalized} 已被其他程序占用，换一个组合试试"
            return False, f"{normalized} 注册失败（Windows 错误码 {error}）"

        # 新键注册成功，这时才移除旧键（如果有）
        self.unregister(action)
        self._id_to_action[hotkey_id] = action
        self._action_to[action] = {
            "combo": combo,
            "normalized": normalized,
            "id": hotkey_id,
        }
        return True, ""

    def unregister(self, action: str):
        info = self._action_to.pop(action, None)
        if not info:
            return
        _user32.UnregisterHotKey(None, info["id"])
        self._id_to_action.pop(info["id"], None)

    def unregister_all(self):
        for action in list(self._action_to):
            self.unregister(action)

    def combo_of(self, action: str) -> str:
        info = self._action_to.get(action)
        return info["combo"] if info else ""

    # ------------------------------------------------------------------
    # 系统消息：按下热键后 Windows 会发 WM_HOTKEY
    # ------------------------------------------------------------------
    def handle_native_event(self, event_type, message):
        try:
            event_name = bytes(event_type)
        except Exception:
            event_name = b""
        # Qt 在 Windows 上会发两种消息类型：
        # - windows_generic_MSG：发给某个 Qt 窗口的；
        # - windows_dispatcher_MSG：事件分发器从线程消息队列里取到的
        #   （RegisterHotKey(hWnd=None) 的 WM_HOTKEY 正属于这一类）。
        # 只认第一种会漏掉全局热键，所以两种都接。
        # 注意：不要用 `and message` 判断消息指针——PySide 传进来的是
        # sip.voidptr，bool() 在这种场景下可能是 False（即使地址有效），
        # 加了判断会把真正的 WM_HOTKEY 全部跳过。直接转地址再兜异常。
        if event_name in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            try:
                msg = wintypes.MSG.from_address(int(message))
            except Exception:
                return False
            if msg.message == WM_HOTKEY:
                action = self._id_to_action.get(int(msg.wParam))
                if action:
                    self.triggered.emit(action)
                    return True
        return False
