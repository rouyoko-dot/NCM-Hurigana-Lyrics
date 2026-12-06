# -*- coding: utf-8 -*-
"""
判断"网易云现在有没有在出声"。

原理（需求文档 v2 的结论 + 实测修正）：
Windows 的音频子系统会给每个正在用扬声器的程序建一个"音频会话"。
会话状态有两种我们关心的值：
- Active   （1）：正在往扬声器送声音
- Inactive （0）：暂停了，或者根本没在放

但实测发现：**网易云暂停后，会话状态仍然长期保持 Active（20 秒都没变）**，
只靠 State 会让暂停时歌词继续走。好在暂停后音频峰值会很快掉到 0，
所以现在的判断是：
- State 不是 Active          → 一定没在出声；
- State 是 Active 且峰值 > 阈值 → 在出声；
- State 是 Active 但峰值为 0 → 暂停（或歌曲里的静音段），按暂停处理。

峰值来自同一会话的 IAudioMeterInformation.GetPeakValue()，是只读查询，
不改音量、不接管播放。

底层由 pycaw 这个库封装（它再调 Windows 的 CoreAudio 接口）。
"""

import time
from dataclasses import dataclass, field
from pycaw.pycaw import AudioUtilities, IAudioMeterInformation

# AudioSessionState 的取值（Windows 定义）
STATE_INACTIVE = 0
STATE_ACTIVE = 1
STATE_EXPIRED = 2

STATE_NAMES = {
    STATE_INACTIVE: "未出声",
    STATE_ACTIVE: "正在出声",
    STATE_EXPIRED: "已结束",
}

# 我们关心的进程名（网易云的音频会话属于 cloudmusic.exe）
DEFAULT_TARGET = ("cloudmusic.exe",)

# 峰值低于这个值就当成"没有声音"。
# 实测暂停时是精确的 0.0，正常播放时在 0.1~0.5；取 0.002 足够区分，
# 又不会把音量开得很小的播放误判成暂停。
PEAK_EPS = 0.002

@dataclass
class AudioInfo:
    """一次探测的结果。"""
    playing: bool                          # 目标进程是否正在出声
    sessions: dict = field(default_factory=dict)  # {进程名: [状态码, ...]}
    error: str = ""                        # 查不到时的原因（正常时为空）
    peak: float = 0.0                      # 目标会话的峰值电平（0~1）
    # 判定依据（写日志/调试面板用）：state / peak
    reason: str = ""


def _session_peak(session):
    """读会话峰值；读不到返回 None（调用方退回只看 State）。"""
    try:
        meter = session._ctl.QueryInterface(IAudioMeterInformation)
        return float(meter.GetPeakValue())
    except Exception:
        return None


def poll_audio(targets=DEFAULT_TARGET) -> AudioInfo:
    """遍历所有音频会话，判断目标进程是否在出声（单次查询，不做去抖）。

    注意：这里每次都重新枚举会话，而不是缓存。原因是网易云重启、切歌时
    会话对象可能会变，缓存容易拿到失效对象。
    （如果每 0.25 秒调一次，请改用下面的 AudioProbe 类，它做了缓存。）
    """
    target_set = {name.lower() for name in targets}

    try:
        sessions = AudioUtilities.GetAllSessions()
    except Exception as exc:  # 极少数情况下系统音频服务异常，不能让程序崩
        return AudioInfo(False, {}, f"枚举音频会话失败: {exc}")

    found = {}
    peak = 0.0
    state_active = False
    for session in sessions:
        try:
            proc = session.Process
            if proc is None:
                # 系统音效等没有对应进程的会话，跳过
                continue
            name = proc.name().lower()
            state = int(session.State)
        except Exception:
            # 会话刚好结束时会抛异常，属于正常现象，忽略这一条
            continue
        found.setdefault(name, []).append(state)
        if name in target_set:
            state_active = state_active or state == STATE_ACTIVE
            p = _session_peak(session)
            if p is None:
                # 读不到峰值时退回旧逻辑：只要 Active 就算在出声
                peak = max(peak, 1.0 if state == STATE_ACTIVE else 0.0)
            else:
                peak = max(peak, p)

    playing = state_active and peak > PEAK_EPS
    reason = "state" if peak == 0.0 and state_active else ("peak" if state_active else "state")
    return AudioInfo(playing, found, "", peak=peak, reason=reason)


class AudioProbe:
    """带缓存的音频探测器（给 250ms 定时刷新用）。

    为什么要缓存：实测"枚举全部会话 + 查进程名"一次要 65 毫秒，
    每秒 4 次就是 26% 的 CPU。而读一个已知会话的 State/峰值只要不到 0.1 毫秒。
    所以这里把网易云的会话对象存下来，平时只读它的状态和峰值；
    每隔 10 秒、或者发现会话失效（网易云重启/退出）时，才重新枚举一次。

    暂停判定（本版关键修复）：
    网易云暂停后 State 仍是 Active，所以额外看峰值。峰值为 0 时判暂停。

    这里只负责回答"现在在不在出声"，**不计算任何时间补偿**。
    原因（实机复现）：以前按"淡出/短暂停顿"给秒表加减时间，每次暂停都会
    少算或多算一小段，反复暂停后歌词越听越偏。现在暂停只冻结、恢复只续走。
    """

    def __init__(self, targets=DEFAULT_TARGET, rescan_seconds: float = 10.0):
        self.targets = tuple(name.lower() for name in targets)
        self.rescan_seconds = rescan_seconds
        self._session = None
        self._found = {}
        self._error = ""
        self._last_scan = 0.0
        self.rescan_count = 0

        # 暂停判定的内部状态
        self._playing = False            # 去抖后的"有效播放"
        self._mode = ""                  # smtc / state / peak（最近一次依据）

    def _scan(self, now: float):
        """重新枚举，挑出目标进程的会话备用。"""
        self._last_scan = now
        self.rescan_count += 1
        self._session = None
        self._found = {}
        self._error = ""
        try:
            sessions = AudioUtilities.GetAllSessions()
        except Exception as exc:
            self._error = f"枚举音频会话失败: {exc}"
            return

        # 优先挑正在出声的会话；没有活跃的，再退回未出声的会话。
        # 已结束（EXPIRED）的会话直接跳过：进程还握着它的引用时，
        # 系统可能一直把它排在列表前面，选它就会永远读不到播放状态。
        best_session = None
        best_rank = -1
        for session in sessions:
            try:
                proc = session.Process
                if proc is None:
                    continue
                name = proc.name().lower()
                state = int(session.State)
            except Exception:
                continue
            self._found.setdefault(name, []).append(state)
            if name in self.targets and state != STATE_EXPIRED:
                rank = 2 if state == STATE_ACTIVE else 1
                if rank > best_rank:
                    best_session = session
                    best_rank = rank
        self._session = best_session

    def _read(self):
        """读一次会话状态和峰值；会话失效时重扫。"""
        if self._session is None:
            return None, None
        try:
            state = int(self._session.State)
        except Exception:
            # 会话对象失效（网易云重启）→ 立刻重扫一次再判断
            self._session = None
            self._scan(time.monotonic())
            if self._session is None:
                return None, None
            try:
                state = int(self._session.State)
            except Exception:
                return None, None
        if state == STATE_EXPIRED:
            # 会话失效：立刻重新枚举，尽量在同一拍换到另一个可用会话，
            # 而不是空等到下一轮刷新。
            self._session = None
            self._scan(time.monotonic())
            if self._session is None:
                return None, None
            try:
                state = int(self._session.State)
            except Exception:
                return None, None
        return state, _session_peak(self._session)

    def poll(self, smtc_playing=None) -> AudioInfo:
        """探一次，返回"现在算不算在播放"。

        smtc_playing 是 SMTC 给的结论：True / False / None。
        - 不是 None：SMTC 是**第一依据**，峰值只用来显示；
        - 是 None（没装 pywinrt、会话暂时为空、状态不明）：退回原来的
          会话 State + 峰值判据，保证任何环境都能用。

        注意：这里只回答"在不在出声"，不再返回任何时间补偿值。
        暂停/恢复的时间由 main 里的秒表自己冻结和续走，避免反复加减。
        """
        now = time.monotonic()
        if self._session is None:
            # 没有会话时不要每 250ms 全量枚举（一次约 65ms，会拖慢歌词滚动）。
            # 退避到 1 秒扫一次：网易云启动后最多 1 秒就能重新识别到。
            need_scan = (now - self._last_scan) >= 1.0
        else:
            need_scan = (now - self._last_scan) >= self.rescan_seconds
        if need_scan:
            self._scan(now)

        state, peak = self._read()

        # ---- 第一依据：SMTC ----
        if smtc_playing is not None:
            self._mode = "smtc"
            self._playing = bool(smtc_playing)
            return AudioInfo(self._playing, self._found, "",
                             peak=0.0 if peak is None else peak, reason="smtc")

        # ---- 兜底：原来的 State + 峰值判据 ----
        if state is None:
            # 找不到会话：按暂停处理（只报状态，不动时间）
            self._playing = False
            return AudioInfo(False, self._found, self._error or "音频会话不可用",
                             peak=0.0, reason="none")

        # 读不到峰值（少见）：退回只按 State 判断，保证程序还能用
        if peak is None:
            self._mode = "state"
            self._playing = state == STATE_ACTIVE
            return AudioInfo(self._playing, self._found, "", peak=0.0,
                             reason="state")

        self._mode = "peak"
        self._playing = state == STATE_ACTIVE and peak > PEAK_EPS
        return AudioInfo(self._playing, self._found, "", peak=peak,
                         reason=self._mode)


def describe_states(states) -> str:
    """把状态码列表翻译成人话，给调试面板用。"""
    return "、".join(STATE_NAMES.get(s, f"未知({s})") for s in states) or "无"

