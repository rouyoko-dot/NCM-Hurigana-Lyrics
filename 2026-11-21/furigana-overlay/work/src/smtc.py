# -*- coding: utf-8 -*-
"""
读取网易云的「系统媒体会话」状态（SMTC），用来判断播放 / 暂停。

为什么加这个：
之前只能靠音频峰值猜有没有在出声，歌曲里的静音段、淡入淡出、系统静音都会干扰判断。
网易云在「系统设置」里勾上 SMTC 之后，Windows 能直接告诉我们
PlaybackStatus（Playing / Paused / …），实测切换延迟只有 30~40 毫秒，
比峰值可靠得多，所以现在把 SMTC 当第一依据，峰值只在 SMTC 不可用时兜底。

几个刻意的取舍：
- **不用 SMTC 的 Position**：实测网易云这里恒为 0，进度仍然靠 playback_sync 的秒表；
- **不用 SMTC 的歌手**：实测只给 "biz" 之类的东西，识别歌曲仍以窗口标题为准；
- 歌名（title）只拿来交叉验证，不替代窗口标题；
- 会话短暂消失（例如切歌的一瞬间）不立刻判暂停，先沿用上一次状态最多 1 秒，
  避免状态在 smtc / peak 之间来回跳。

WinRT 的异步调用放在后台线程里跑（自己的事件循环），主线程只读最后一次结果，
所以界面不会被 WinRT 调用卡住。
"""

import threading
import time
from dataclasses import dataclass

# GlobalSystemMediaTransportControlsSessionPlaybackStatus 的取值（Windows 定义）
STATUS_CLOSED = 0
STATUS_OPENED = 1
STATUS_CHANGING = 2
STATUS_STOPPED = 3
STATUS_PLAYING = 4
STATUS_PAUSED = 5

STATUS_NAMES = {
    STATUS_CLOSED: "已关闭",
    STATUS_OPENED: "已打开",
    STATUS_CHANGING: "切换中",
    STATUS_STOPPED: "已停止",
    STATUS_PLAYING: "播放中",
    STATUS_PAUSED: "已暂停",
}

# 状态 → 是否正在播放。None 表示"这个状态说明不了问题"，交给峰值兜底。
# Closed / Opened / Changing 都属于过渡态，故意不判暂停，免得切歌时闪一下。
STATUS_TO_PLAYING = {
    STATUS_PLAYING: True,
    STATUS_PAUSED: False,
    STATUS_STOPPED: False,
}

# 会话短暂消失时，最多沿用上一次状态多久（秒）
HOLD_SECONDS = 1.0

# 后台轮询间隔：100ms 足够跟上 30~40ms 的状态切换，CPU 占用可以忽略
POLL_SECONDS = 0.1

# 歌名/歌手每 2 秒最多取一次（读取媒体属性比读状态贵）
TITLE_SECONDS = 2.0


@dataclass
class SmtcInfo:
    """一次读取的结果。"""
    available: bool = False        # pywinrt 是否可用（没装就是 False）
    playing: bool = None           # True=在播、False=暂停、None=状态不明（用峰值兜底）
    status: int = -1               # 原始 PlaybackStatus（-1 = 没拿到会话）
    title: str = ""                # 交叉验证用的歌名
    artist: str = ""               # 只作参考（网易云给的不可靠）
    app_id: str = ""               # 会话的 sourceAppUserModelId
    reason: str = ""               # smtc / smtc_empty / smtc_stale / smtc_unknown
    error: str = ""                # 读取失败时的说明
    updated_at: float = 0.0        # 最后一次拿到状态的时间（monotonic）


class SmtcProbe:
    """后台线程里轮询网易云的 SMTC 会话状态。

    用法：
        probe = SmtcProbe()
        probe.set_active(True)   # 开始探测（程序「启动」时调用）
        info = probe.sample()    # 主线程随时读，立即返回，不会卡
        probe.set_active(False)  # 停止探测（程序「停止」时调用）
    """

    def __init__(self, app_id: str = "cloudmusic.exe", interval: float = POLL_SECONDS):
        self.app_id = app_id.lower()
        self.interval = interval
        self.available = False
        self.error = ""

        # 线程之间共享的数据都用这把锁保护
        self._lock = threading.Lock()
        self._active = threading.Event()
        self._stop = False

        self._status = -1          # 最近一次拿到的 PlaybackStatus
        self._updated = 0.0        # 最近一次拿到状态的时间
        self._missing_since = 0.0  # 会话从什么时候开始找不到（0 = 现在能看到）
        self._title = ""
        self._artist = ""
        self._app_id_seen = ""

        self._thread = threading.Thread(
            target=self._thread_main, name="smtc-probe", daemon=True)
        self._thread.start()

    # ------------------------------------------------------------------
    # 对外接口
    # ------------------------------------------------------------------
    def set_active(self, active: bool):
        """开始 / 停止探测。停止时把状态清空，避免下次启动沿用旧值。"""
        if active:
            self._active.set()
        else:
            self._active.clear()
            with self._lock:
                self._status = -1
                self._updated = 0.0
                self._missing_since = 0.0
                self._title = ""
                self._artist = ""

    def sample(self) -> SmtcInfo:
        """读一次最新结果（主线程调用，纯内存操作，不会阻塞）。"""
        if not self.available:
            return SmtcInfo(available=False, error=self.error or "SMTC 不可用")

        with self._lock:
            status = self._status
            missing_since = self._missing_since
            updated = self._updated
            title = self._title
            artist = self._artist
            app_id = self._app_id_seen
            error = self.error

        info = SmtcInfo(
            available=True, status=status, title=title, artist=artist,
            app_id=app_id, error=error, updated_at=updated,
        )

        # 完全没有会话：交给峰值兜底
        if status < 0:
            info.reason = "smtc_empty"
            return info

        # 会话消失超过 1 秒：旧状态不再可信，同样交给峰值兜底
        now = time.monotonic()
        if missing_since and (now - missing_since) > HOLD_SECONDS:
            info.reason = "smtc_stale"
            return info

        # 后台线程卡住或已经退出时，最后读到的状态不能永远当成"正在播放"。
        # 超过保持时间没更新，就返回"状态不明"，让音频峰值检测接手。
        if updated and (now - updated) > HOLD_SECONDS:
            info.reason = "smtc_stale"
            return info

        playing = STATUS_TO_PLAYING.get(status)
        info.playing = playing
        info.reason = "smtc" if playing is not None else "smtc_unknown"
        return info

    def describe(self) -> str:
        """给调试面板 / 日志用的一句话。"""
        info = self.sample()
        if not info.available:
            return f"不可用（{info.error or '未安装 pywinrt'}）"
        if info.status < 0:
            return f"没有会话（{info.reason}）"
        name = STATUS_NAMES.get(info.status, f"未知({info.status})")
        return (
            f"{name}（{info.reason}）"
            f" 会话={info.app_id or '—'}"
            f" 歌名={info.title or '—'}"
        )

    # ------------------------------------------------------------------
    # 后台线程
    # ------------------------------------------------------------------
    def _thread_main(self):
        """线程入口：在这里导入 WinRT（没装也不影响主程序启动）。"""
        try:
            import asyncio

            from winrt.windows.media.control import (
                GlobalSystemMediaTransportControlsSessionManager as SessionManager,
            )
        except Exception as exc:
            self.error = f"pywinrt 不可用：{exc}"
            print(f"[SMTC] {self.error}，暂停判定退回音频峰值", flush=True)
            return

        # 把变量挂到 self 上，_loop 里就不用再传参
        self._SessionManager = SessionManager
        self.available = True
        try:
            asyncio.run(self._loop())
        except Exception as exc:
            self.error = f"SMTC 后台循环退出：{exc}"
            print(f"[SMTC] {self.error}", flush=True)
        finally:
            # 循环真的退出后标记为不可用，让 sample() 退回音频峰值检测，
            # 而不是继续返回最后一条旧状态。
            self.available = False

    async def _loop(self):
        import asyncio

        manager = None
        next_title_at = 0.0

        while not self._stop:
            # 未启动时不探测：只有几十微秒的等待，几乎不占资源
            if not self._active.is_set():
                await asyncio.sleep(0.25)
                continue

            now = time.monotonic()
            try:
                if manager is None:
                    manager = await self._SessionManager.request_async()
                session = self._find_session(manager)
                if session is None:
                    # 会话暂时不在：只记下"从什么时候开始找不到"，
                    # 具体判不判暂停交给 sample() 的 1 秒保持策略
                    with self._lock:
                        if self._missing_since == 0.0:
                            self._missing_since = now
                else:
                    status = int(session.get_playback_info().playback_status)
                    with self._lock:
                        self._status = status
                        self._updated = now
                        self._missing_since = 0.0
                        self._app_id_seen = session.source_app_user_model_id or ""
                    # 歌名/歌手不需要每轮都读，隔 2 秒取一次就够交叉验证
                    if now >= next_title_at:
                        next_title_at = now + TITLE_SECONDS
                        await self._read_properties(session)
            except Exception as exc:
                # 会话对象失效、WinRT 偶发异常：丢掉 manager 下次重建，
                # 这一轮当作"暂时没拿到"，让 1 秒保持策略生效
                manager = None
                with self._lock:
                    if self._missing_since == 0.0:
                        self._missing_since = now
                    self.error = f"读取 SMTC 失败：{exc}"

            await asyncio.sleep(self.interval)

    def _find_session(self, manager):
        """在会话列表里找网易云对应的那个。"""
        for session in manager.get_sessions():
            try:
                if (session.source_app_user_model_id or "").lower() == self.app_id:
                    return session
            except Exception:
                continue
        return None

    async def _read_properties(self, session):
        """读取歌名 / 歌手（只用于日志与调试面板）。"""
        try:
            props = await session.try_get_media_properties_async()
            with self._lock:
                self._title = props.title or ""
                self._artist = props.artist or ""
        except Exception:
            # 读不到不影响暂停判定，静默跳过
            pass
