# -*- coding: utf-8 -*-
"""
识别"网易云正在播什么歌"。

原理（来自需求文档 v2 的实测结论）：
网易云不会向 Windows 的 SMTC 注册自己，但它会把当前歌曲写在自己的窗口标题里，
格式是「歌名 - 歌手」。所以我们只要定期读一下这个标题就够了：
- 这是 Windows 公开接口（GetWindowText），不读内存、不注入、不联网；
- 标题变了就等于切歌了。

网易云主窗口的类名实测为 OrpheusBrowserHost。
"""

from dataclasses import dataclass
import json
import os
import re

import win_utils

# 网易云主窗口的类名（写死的常量，比标题可靠：标题会变，类名不会）
NCM_MAIN_CLASS = "OrpheusBrowserHost"

# 网易云自己维护的"播放列表"缓存文件。
# 里面每条都有曲目 id / 歌名 / 歌手 / 专辑 / 时长，是我们能拿到"专辑"的唯一本地来源：
# 窗口标题只有「歌名 - 歌手」，SMTC 也不给专辑和时长。
# 只读这个文件，不修改、不上传。
NCM_QUEUE_FILE = os.path.join(
    os.environ.get("LOCALAPPDATA", ""),
    "NetEase", "CloudMusic", "webdata", "file", "playingList",
)

# 这些标题表示"没在放歌"，不当作歌曲名
EMPTY_TITLES = {"", "网易云音乐", "NetEase Cloud Music"}

# 标题里用来分隔"歌名"和"歌手"的分隔符
TITLE_SEPARATOR = " - "


@dataclass
class NcmInfo:
    """一次探测的结果。界面和调试面板都读这个对象。"""
    found: bool          # 有没有找到网易云主窗口
    hwnd: int            # 窗口句柄（调试面板显示用）
    title: str           # 窗口标题原文
    visible: bool        # 窗口是否可见（最小化到托盘时为 False）
    rect: tuple          # 窗口位置 (left, top, right, bottom)
    song: str            # 解析出的歌名（可能为空）
    artist: str          # 解析出的歌手（可能为空）


@dataclass
class NcmTrack:
    """网易云播放列表里的一条曲目（只取匹配歌词需要的字段）。"""
    id: int
    name: str
    artists: str
    album: str
    duration_ms: int


def _match_norm(text: str) -> str:
    """匹配用的归一化：小写、去空格和常见标点。"""
    return re.sub(r"[\s\-_·・,，。.、'\"!！?？()（）\[\]【】]",
                  "", (text or "").lower())


def read_queue_track(song: str, artist: str):
    """从网易云播放列表文件里找当前这首歌，返回 NcmTrack；找不到返回 None。

    用途：同一首歌（歌名、歌手都一样）在网易云往往有多个投稿，歌词也不同。
    光靠标题无法区分，而播放列表里的「专辑 + 时长」可以帮我们选对那一条。
    文件不存在、格式变了、读取被占用都直接返回 None，不影响抓词。
    """
    if not (song or "").strip():
        return None
    if not os.path.isfile(NCM_QUEUE_FILE):
        return None
    try:
        with open(NCM_QUEUE_FILE, "rb") as f:
            data = json.loads(f.read().decode("utf-8", "replace"))
    except Exception:
        return None

    items = data.get("list") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return None

    want_song = _match_norm(song)
    want_artist = _match_norm(artist)
    best = None
    best_score = -1
    for item in items:
        try:
            track = (item or {}).get("track") if isinstance(item, dict) else None
            if not isinstance(track, dict):
                continue
            if _match_norm(track.get("name")) != want_song:
                continue
            artists = "/".join(
                a.get("name", "") for a in (track.get("artists") or [])
                if isinstance(a, dict))
            album = (track.get("album") or {}).get("name") or ""
            # 打分：歌手完全一致 > 包含 > 不匹配；有专辑名的优先（方便后续多条件匹配）
            # 歌手对不上就直接跳过：同名不同歌手的投稿，专辑/时长不能拿来用
            score = 0
            if want_artist:
                if _match_norm(artists) == want_artist:
                    score += 2
                elif want_artist in _match_norm(artists) or _match_norm(artists) in want_artist:
                    score += 1
                else:
                    continue
            if album:
                score += 1
            if score > best_score:
                best_score = score
                best = NcmTrack(
                    id=track.get("id") or 0,
                    name=track.get("name") or "",
                    artists=artists,
                    album=album,
                    duration_ms=int(track.get("duration") or 0),
                )
        except (TypeError, ValueError, AttributeError):
            # 单条记录字段异常（null、字符串、缺字段等）只跳过这一条，
            # 不能因为一条坏数据让整轮歌曲识别中断。
            continue
    return best


def parse_title(title: str):
    """把「歌名 - 歌手」拆成两段。

    用 rsplit 从右边切：因为歌名里偶尔也会有「 - 」，而歌手名里几乎不会有。
    """
    title = (title or "").strip()
    if title in EMPTY_TITLES:
        return "", ""
    if TITLE_SEPARATOR in title:
        song, artist = title.rsplit(TITLE_SEPARATOR, 1)
        return song.strip(), artist.strip()
    # 没有分隔符时，整串当作歌名，歌手留空（不猜）
    return title, ""


class NcmWatcher:
    """负责"找到网易云窗口 + 读出当前歌曲"。

    设计成类是为了记住上一首歌，方便以后做"切歌时才重新注音"这类优化。
    """

    def __init__(self):
        self._last_song = ""

    def poll(self) -> NcmInfo:
        # 第一步：把所有类名是 OrpheusBrowserHost 的窗口找出来
        # （网易云可能同时存在主窗口和迷你播放器，标题内容不一样）
        candidates = []
        for hwnd in win_utils.enum_windows():
            if win_utils.get_class_name(hwnd) != NCM_MAIN_CLASS:
                continue
            title = win_utils.get_window_text(hwnd).strip()
            candidates.append((hwnd, title))

        if not candidates:
            return NcmInfo(False, 0, "", False, (0, 0, 0, 0), "", "")

        # 第二步：挑一个最像"正在播放"的窗口
        # 优先带「 - 」的标题（说明有歌名+歌手），其次可见的，最后随便取第一个
        def score(item):
            hwnd, title = item
            has_sep = TITLE_SEPARATOR in title
            visible = win_utils.is_window_visible(hwnd)
            return (has_sep, visible)

        hwnd, title = max(candidates, key=score)
        song, artist = parse_title(title)

        # 记录切歌（目前只用于日志；后续做注音缓存时会用到）
        if song and song != self._last_song:
            self._last_song = song

        return NcmInfo(
            found=True,
            hwnd=hwnd,
            title=title,
            visible=win_utils.is_window_visible(hwnd),
            rect=win_utils.get_window_rect(hwnd),
            song=song,
            artist=artist,
        )
