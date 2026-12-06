# -*- coding: utf-8 -*-
"""
Win32 小工具集合（只做只读探测和窗口样式微调）。

为什么单独放一个文件：
1. 这些函数都是直接调 Windows 系统接口（user32.dll），和界面代码混在一起会很乱；
2. 后面做"窗口探测""点击穿透""置顶"都要反复用，集中一处方便改。
"""

import ctypes
from ctypes import wintypes

# 加载 user32.dll，后面所有函数都从这里调
user32 = ctypes.windll.user32

# EnumWindows 需要"回调函数"，这是它的类型声明：
# 第一个参数是窗口句柄，第二个是自定义参数，返回 True 表示继续枚举下一个窗口
WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

# ---- 窗口扩展样式常量（Windows 文档里的固定值，不用记，对照名字看即可） ----
GWL_EXSTYLE = -20              # GetWindowLong 的"取扩展样式"索引
VK_LBUTTON = 0x01              # 虚拟键码：鼠标左键（GetAsyncKeyState 用）
WS_EX_LAYERED = 0x00080000     # 分层窗口：支持整体透明
WS_EX_TRANSPARENT = 0x00000020 # 点击穿透：鼠标事件直接落到下面的窗口
WS_EX_TOPMOST = 0x00000008     # 置顶：永远在其他窗口上面
WS_EX_TOOLWINDOW = 0x00000080  # 工具窗口：不会出现在 Alt+Tab 里
WS_EX_NOACTIVATE = 0x08000000  # 不激活：显示/点击时不抢焦点

# SetWindowPos 用到的常量
HWND_TOPMOST = -1
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004       # 不动窗口的层级顺序（切换穿透时用，避免把窗口顶到别处）
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020


def enum_windows():
    """枚举当前所有顶层窗口，返回句柄列表。

    白话：Windows 每开一个窗口就有一个"编号"（句柄），这个函数把所有编号收集起来，
    我们再去逐个问"你是谁、你标题是什么"，从而找到网易云。
    """
    handles = []

    def _callback(hwnd, lparam):
        handles.append(hwnd)
        return True  # 返回 True 继续找下一个

    user32.EnumWindows(WNDENUMPROC(_callback), 0)
    return handles


def get_window_text(hwnd) -> str:
    """读窗口标题（就是任务栏上显示的那一行字）。"""
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buffer = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buffer, length + 1)
    return buffer.value


def get_class_name(hwnd) -> str:
    """读窗口的"类名"。类名是程序写死在代码里的标识，比标题稳定。

    网易云主窗口的类名实测是 OrpheusBrowserHost，桌面歌词窗口是 DesktopLyrics。
    """
    buffer = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buffer, 256)
    return buffer.value


def get_window_pid(hwnd) -> int:
    """读窗口属于哪个进程（PID）。"""
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def is_window_visible(hwnd) -> bool:
    """窗口当前是不是可见的。"""
    return bool(user32.IsWindowVisible(hwnd))


def get_window_rect(hwnd):
    """取窗口在屏幕上的位置和大小，返回 (left, top, right, bottom)。"""
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    return rect.left, rect.top, rect.right, rect.bottom


def get_ex_style(hwnd) -> int:
    """读窗口的扩展样式（一串二进制标志位，决定它是不是置顶、透明等）。"""
    return user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & 0xFFFFFFFF


def describe_ex_style(style: int) -> str:
    """把扩展样式翻译成人话，方便调试面板显示。"""
    flags = [
        (WS_EX_LAYERED, "分层透明"),
        (WS_EX_TRANSPARENT, "点击穿透"),
        (WS_EX_TOPMOST, "置顶"),
        (WS_EX_TOOLWINDOW, "工具窗口"),
        (WS_EX_NOACTIVATE, "不抢焦点"),
    ]
    names = [name for bit, name in flags if style & bit]
    return "、".join(names) if names else "（无特殊样式）"


def set_click_through(hwnd: int, enabled: bool):
    """运行时打开 / 关闭点击穿透。

    为什么不重新创建窗口：窗口一重建就会闪一下、位置也可能丢。
    直接改窗口样式位（WS_EX_TRANSPARENT）更稳，改完再通知系统重新计算边框。
    """
    style = get_ex_style(hwnd)
    if enabled:
        style |= WS_EX_TRANSPARENT
    else:
        style &= ~WS_EX_TRANSPARENT
    user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
    # SWP_FRAMECHANGED 让系统立刻应用新样式
    user32.SetWindowPos(
        wintypes.HWND(hwnd), wintypes.HWND(0), 0, 0, 0, 0,
        SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
    )


def is_left_button_down() -> bool:
    """读系统级鼠标左键是否按下（不依赖本窗口能否收到鼠标事件）。

    锁定态窗口是完全点击穿透的，Qt 收不到 mousePressEvent；但解锁按钮需要
    知道"用户是否真的按下了左键"。GetAsyncKeyState 直接读全局输入状态，
    配合 QTimer 轮询即可在穿透态下可靠捕获点击，这正是这里存在的意义。
    最高位为 1 表示当前处于按下状态。
    """
    return bool(user32.GetAsyncKeyState(VK_LBUTTON) & 0x8000)


def keep_topmost(hwnd: int):
    """把窗口重新顶到最上层（其他置顶窗口弹出来时，用它可以抢回层级）。"""
    user32.SetWindowPos(
        wintypes.HWND(hwnd), wintypes.HWND(HWND_TOPMOST), 0, 0, 0, 0,
        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
    )


def set_topmost(hwnd: int, enabled: bool):
    """打开 / 关闭"永远置顶"（齿轮菜单里的「歌词置顶」）。

    不重建窗口，只改窗口层级：置顶用 HWND_TOPMOST，取消置顶用 HWND_NOTOPMOST。
    """
    hwnd_insert_after = HWND_TOPMOST if enabled else -2  # -2 = HWND_NOTOPMOST
    user32.SetWindowPos(
        wintypes.HWND(hwnd), wintypes.HWND(hwnd_insert_after), 0, 0, 0, 0,
        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
    )


# ---- 系统媒体键 ----
# VK_MEDIA_PLAY_PAUSE 是 Windows 定义的"播放/暂停"虚拟键码。
# 发出去以后由系统决定交给谁（网易云注册了媒体键就会响应）。
VK_MEDIA_PLAY_PAUSE = 0xB3
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002


def send_media_play_pause() -> bool:
    """给系统发一次「播放/暂停」媒体键。

    为什么用媒体键：只在系统输入队列里模拟一次按键，不注入网易云进程、
    不改它的内存、不调用它的接口——和之前定下的"只读"边界一致。
    keybd_event 虽然被微软标成"旧接口"，但在 Win10 上稳定可用，
    而且不用自己拼 INPUT 结构体，出错面更小。

    返回 True 表示两次调用都成功送出（系统是否真的切换播放由网易云决定）。
    """
    try:
        user32.keybd_event(VK_MEDIA_PLAY_PAUSE, 0, KEYEVENTF_EXTENDEDKEY, 0)
        user32.keybd_event(
            VK_MEDIA_PLAY_PAUSE, 0,
            KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP, 0)
        return True
    except Exception as exc:
        print(f"[控制] 发送媒体键失败：{exc}", flush=True)
        return False
