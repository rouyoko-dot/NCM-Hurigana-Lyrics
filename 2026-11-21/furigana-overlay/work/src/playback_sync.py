# -*- coding: utf-8 -*-
"""
播放同步：让歌词跟着播放位置自动走。

关键前提（上一轮实测过）：
网易云这个版本不向 Windows 媒体会话（SMTC）注册，所以拿不到"真实播放到第几秒"。
这里换一个可行的办法：

1. 用 CoreAudio 的"是否在出声"当开关，做一个秒表（PlaybackClock）：
   出声时时间往前走，暂停时停下 —— 所以暂停画面会自然冻结；
2. 秒表的起点是"检测到这首歌"的那一刻，不一定是歌的开头；
3. 网易云不对外提供真实播放进度（SMTC 的 position 实测恒为 0），所以
   用户在歌词条点 ♪（左键或右键都一样）、在「跳到这一句」列表里点一下
   正在听的那句，就把这一行的起始时间当作此刻的真值；这个补偿值就是 offset；
4. offset 按「歌名|歌手」记到本地，播放中途切歌时自动套用；
   ± 微调改的是同一个值，「复位」按钮把它清回 0（不动秒表与整体补偿）。

【可选】高级设置里开启「网易云直连」后，多一个真值来源：
   通过客户端本地调试端口读到它进度条上的真实位置，用 anchor() 把"累计出声时长"
   直接改成这个位置。锚点只改秒表这一段，本曲偏移和整体补偿照旧叠加，所以
   用户手动调的 ± 不会被覆盖。拖动进度条、从歌曲中间开始播放都能立刻对齐。
   连不上 / 读数不动时上层会自动停止调用 anchor()，退回原来的纯秒表逻辑。

注意：程序启动时如果歌已经在播，秒表的 0 秒和歌曲的 0 秒不是同一时刻，
这时上次的记忆补偿没有参考价值（见 main.py 的 _on_song_changed），
从 0 开始并提示用户点 ♪ 选一次当前句即可。

已知约束：拖动进度条后秒表不会跟着跳，必然失准 —— 再点 ♪ 选一次当前句即可
（开启「网易云直连」后这一步会自动完成）。这是设计上的取舍，不做"猜"的补偿。
"""

import json
import os
import tempfile
import time
from dataclasses import dataclass, field

import app_paths

# 对准结果存这里（和 settings.json 同级；打包版跟着 exe 走）
DATA_DIR = app_paths.DATA_DIR
OFFSETS_PATH = os.path.join(DATA_DIR, "offsets.json")


class PlaybackClock:
    """一个只在"出声"时走动的秒表，外加一个对准补偿值。

    位置 = 累计出声时长 + 补偿值
    """

    def __init__(self):
        self._playing = False
        self._raw_ms = 0.0          # 累计出声时长（不含补偿）
        self._last_tick = time.monotonic()
        self.offset_ms = 0.0        # 对准补偿（按歌曲记住）
        self.extra_ms = 0.0         # 整体补偿（所有歌曲都叠加）
        self.aligned = False        # 是否对准过（或套用了记忆值）
        # 只读直连的锚点统计（只用于调试面板，不参与位置计算）
        self.anchor_count = 0       # 一共锚定过几次
        self.anchor_at = 0.0        # 最近一次锚定的 monotonic 时刻

    # ---- 状态 ----
    def set_playing(self, playing: bool):
        """告诉秒表"现在有没有在出声"（启动/停止等外部开关用）。

        暂停时只把这段时间结算掉再停，不做任何回退或补偿。
        暂停/恢复的具体时机请优先用 freeze() / resume()。
        """
        if playing:
            self.resume()
        else:
            self.freeze()

    def resume(self):
        """恢复播放：从冻结的位置继续走，不补暂停期间的时间。"""
        if not self._playing:
            self._last_tick = time.monotonic()
            self._playing = True

    def freeze(self, at: float = None):
        """冻结秒表（暂停）。

        at：可选，结算到哪个 monotonic 时刻（默认现在）。
        暂停判定本身有几十毫秒的延迟，用 SMTC 报告状态更新的时刻结算，
        可以把"暂停后还多走一小段"的误差收小。注意只结算一次，
        绝不在这里做"回退淡出 / 补回静音"之类的反复加减。
        """
        if not self._playing:
            return
        now = time.monotonic()
        target = now if at is None else min(float(at), now)
        target = max(target, self._last_tick)
        self._advance(target)
        self._last_tick = now
        self._playing = False

    def _advance(self, now: float):
        if self._playing and now > self._last_tick:
            self._raw_ms += (now - self._last_tick) * 1000.0
        self._last_tick = now

    def tick(self):
        """每次刷新调一次，让时间往前走。"""
        self._advance(time.monotonic())

    def shift(self, ms: float):
        """整体平移当前位置（毫秒）。

        用途：暂停瞬间歌曲会淡出几百毫秒，秒表会多走一点；
        或者歌曲中间有一小段真静音（不是暂停）时，恢复后要把这段时间补回来。
        负数 = 往回退，正数 = 往前补。不会把时间退到 0 以前。
        """
        self._raw_ms = max(0.0, self._raw_ms + float(ms))

    # ---- 读数 ----
    @property
    def playing(self) -> bool:
        return self._playing

    @property
    def raw_ms(self) -> float:
        return self._raw_ms

    @property
    def position_ms(self) -> float:
        """估算的播放位置 = 累计出声时长 + 本曲补偿 + 整体补偿。"""
        return self._raw_ms + self.offset_ms + self.extra_ms

    # ---- 操作 ----
    def align(self, line_time_ms: int) -> float:
        """把秒表对准到某一行的起始时间，返回算出来的本曲补偿值。

        整体补偿也要算进去，否则设了整体补偿后每次对准都会把它抵消掉。
        """
        self.tick()
        self.offset_ms = float(line_time_ms) - self._raw_ms - self.extra_ms
        self.aligned = True
        return self.offset_ms

    def anchor(self, position_ms: float):
        """用客户端读到的真实播放位置校正秒表（只改"累计出声时长"这一段）。

        和 align() 的区别：
        - align() 是用户点某一句，属于"猜"——它改的是本曲偏移；
        - anchor() 是客户端给的真值——它直接把秒表放到真实位置。

        不动 offset_ms / extra_ms，所以用户手动调的 ± 和整体补偿都保留：
        最终显示位置 = 客户端真实位置 + 本曲偏移 + 整体补偿。

        调用后把计时基准重置到现在，避免下一次 tick() 把锚定前的旧间隔加进来。
        """
        self.tick()
        self._raw_ms = max(0.0, float(position_ms))
        self._last_tick = time.monotonic()
        self.anchor_at = self._last_tick
        self.anchor_count += 1
        self.aligned = True

    def reset(self, offset_ms: float = 0.0):
        """切歌时调用：秒表归零，再套用这首歌记下的补偿值。"""
        self._raw_ms = 0.0
        self._last_tick = time.monotonic()
        self.offset_ms = float(offset_ms)
        self.aligned = bool(offset_ms)

    def describe(self) -> str:
        """给调试面板用的一句话。"""
        sign = "+" if self.offset_ms >= 0 else "-"
        return (
            f"{'播放中' if self._playing else '暂停'}  "
            f"秒表原始 {fmt_ms(self._raw_ms)}  "
            f"本曲偏移 {sign}{abs(self.offset_ms) / 1000:.3f}s  "
            f"整体 {self.extra_ms:+.0f}ms  "
            f"生效 {fmt_ms(self.position_ms)}"
            f"{'（已对准）' if self.aligned else '（未对准）'}"
        )


def fmt_ms(ms: float) -> str:
    """毫秒 → mm:ss.mmm，方便人看。"""
    if ms < 0:
        ms = 0
    total = ms / 1000.0
    minutes = int(total // 60)
    seconds = total - minutes * 60
    return f"{minutes:02d}:{seconds:06.3f}"


class OffsetStore:
    """按歌曲记住补偿值。key 用「歌名|歌手」。"""

    def __init__(self, path: str = OFFSETS_PATH):
        self.path = path
        self.data = {}   # {key: 毫秒}
        self.error = ""
        self._load()

    def _load(self):
        if not os.path.exists(self.path):
            return
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                # 只保留数值型，防止手改坏了
                self.data = {k: float(v) for k, v in raw.items() if isinstance(v, (int, float))}
        except Exception as exc:
            self.error = f"读取对准记录失败: {exc}"

    def get(self, key: str) -> float:
        return self.data.get(key, 0.0)

    def has(self, key: str) -> bool:
        return key in self.data

    def set(self, key: str, offset_ms: float):
        self.data[key] = float(offset_ms)

    def save(self):
        """保存对准记忆。

        同样采用"临时文件 + 原子替换"：写到一半崩溃也不会把旧记录弄坏，
        最多是这一次的新调整没保存上。
        """
        tmp_path = ""
        try:
            data_dir = os.path.dirname(self.path)
            os.makedirs(data_dir, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(
                prefix="offsets-", suffix=".tmp", dir=data_dir)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, self.path)
            tmp_path = ""
        except Exception as exc:
            print(f"[对准] 保存失败：{exc}", flush=True)
        finally:
            if tmp_path:
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    def clear_all(self):
        """清空所有对准记忆并落盘（初始化数据时用）。"""
        self.data.clear()
        self.save()


def make_song_key(title: str, artist: str) -> str:
    """统一 key 的写法，避免空格差异导致记不住。"""
    return f"{(title or '').strip()}|{(artist or '').strip()}"


def find_line_index(timed_lines, position_ms: float) -> int:
    """找"当前应该显示哪一行"：最后一个起始时间 <= 位置的行。

    timed_lines 是 [(time_ms, line), ...]，按时间升序。
    位置比第一行还早时返回 0（避免负数下标）。
    """
    if not timed_lines:
        return 0
    index = 0
    for i, (t, _line) in enumerate(timed_lines):
        if t <= position_ms:
            index = i
        else:
            break
    return index


@dataclass
class SyncStats:
    """换行延迟统计（只用于观察，不参与逻辑）。"""
    latencies: list = field(default_factory=list)   # 每次换行时"位置 - 该行时间"的毫秒数
    last_switch_at: float = 0.0                     # 最近一次换行的时间戳（monotonic）

    def record(self, latency_ms: float):
        self.latencies.append(latency_ms)
        if len(self.latencies) > 200:      # 只留最近 200 次，别无限涨
            self.latencies.pop(0)
        self.last_switch_at = time.monotonic()

    def summary(self) -> str:
        if not self.latencies:
            return "尚无换行"
        avg = sum(self.latencies) / len(self.latencies)
        worst = max(self.latencies)
        return f"{len(self.latencies)} 次  平均 {avg:.0f}ms  最大 {worst:.0f}ms"
