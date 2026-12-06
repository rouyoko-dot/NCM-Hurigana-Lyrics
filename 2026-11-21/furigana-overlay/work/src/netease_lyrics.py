# -*- coding: utf-8 -*-
"""
联网抓词：按「歌名 + 歌手」在网易云音乐搜歌，取回带时间轴的歌词并缓存成本地 LRC。

接口是怎么确定的：
参考项目里的 MusicLyricApp.exe（只读分析，未修改、未运行、未打包它的二进制），
从它的字符串常量里找到了这两个地址：
    https://music.163.com/weapi/cloudsearch/get/web   （搜索）
    https://music.163.com/weapi/song/lyric            （歌词）
它们需要 AES + RSA 加密（weapi 协议）。本工具改用同一套数据的公开 /api/ 版本：
    https://music.163.com/api/search/get/web
    https://music.163.com/api/song/lyric
实测不需要加密、不需要登录 Cookie，返回字段与 weapi 一致，维护成本低得多。

===========================================================================
接口失效了改哪里（只改下面 API 常量区就行，业务逻辑不用动）：
 1. 网易云改地址 → 改 SEARCH_URL / LYRIC_URL；
 2. 搜索结果字段改名 → 改 search_song() 里 result.songs 的取法；
 3. 歌词字段改名（lrc/tlyric/yrc…）→ 改 fetch_lyric() 里的字段名；
 4. 返回结构变化（比如多了 data 包裹）→ 改 _pick() 的取值路径。
用调试面板/日志里的「[抓词]」行可以看到具体失败原因。
===========================================================================

使用边界：只查询用户当前正在播放的这一首，不批量爬取、不带账号 Cookie、不下载音频。
"""

import json
import os
import re
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import lyrics as lyrics_store

# ===========================================================================
# API 常量区（接口变了只改这里）
# ===========================================================================
SEARCH_URL = "https://music.163.com/api/search/get/web"
LYRIC_URL = "https://music.163.com/api/song/lyric"

# 网易云会检查来源页，带上 Referer 和浏览器 UA 才正常返回
REFERER = "https://music.163.com/"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)
TIMEOUT = 8.0          # 秒；超时就当作失败，静默降级
SEARCH_LIMIT = 12      # 一次最多看几个候选（同一首歌常有多个投稿，多看几条更稳）

# 缓存清单：记录"哪些歌词文件是联网抓词落盘的"。
# 清理缓存只删清单里的文件，不会误删用户自己放进歌词库的 LRC。
# 纠错库、对准记忆是另外两个文件，清理缓存绝不碰它们。
import app_paths

DATA_DIR = app_paths.DATA_DIR
CACHE_MANIFEST_PATH = os.path.join(DATA_DIR, "lyrics_cache.json")

# 抓词匹配记录：缓存文件名 → 当时用的曲目 id / 专辑 / 时长 / 匹配依据。
# 只用于"下次一眼看出这条歌词来自哪个投稿"，重启后依然能查。
MATCH_PATH = os.path.join(DATA_DIR, "lyrics_match.json")

# 时间标签：[00:29.850] / [1:02.3]
TIME_RE = re.compile(r"^\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")

# 文件名里不能出现的字符
BAD_FILENAME_RE = re.compile(r'[\\/:*?"<>|]')

# Windows 把这些名字当作设备名，即使后面加 .lrc 也写不出正常文件。
# 例如歌名叫「CON」时，文件会"写入成功"但磁盘上根本没有，歌词永远读不到。
WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

# 匹配记录的读改写可能被后台抓词线程和主线程同时执行，加一把锁防止丢记录。
_MATCH_LOCK = threading.Lock()


def _atomic_write_json(path: str, data):
    """把 JSON 先写到临时文件，再原子替换目标文件。

    这样写到一半崩溃时，旧文件仍然完整；不会出现 JSON 被截断、
    下次启动整份记录都读不出来的情况。
    """
    folder = os.path.dirname(path) or "."
    os.makedirs(folder, exist_ok=True)
    tmp_path = ""
    try:
        fd, tmp_path = tempfile.mkstemp(
            prefix=".tmp-", suffix=".json", dir=folder)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
        tmp_path = ""
    finally:
        if tmp_path:
            try:
                os.remove(tmp_path)
            except OSError:
                pass


class FetchResult:
    """抓词结果。成功时 path 有值；失败时 reason 写明原因（给日志用）。"""

    def __init__(self, ok, path="", reason="", meta=None):
        self.ok = ok
        self.path = path
        self.reason = reason
        self.meta = meta or {}

    def __repr__(self):
        return f"FetchResult(ok={self.ok}, path={self.path!r}, reason={self.reason!r})"


# ===========================================================================
# 底层请求
# ===========================================================================
# 两种 opener 各缓存一份，避免每次请求都重新组装：
# - proxy ：按系统/环境变量里的代理设置发请求（默认行为）；
# - direct：忽略一切代理，强制直连（ProxyHandler({}) 就是"没有代理"）。
_OPENERS = {}


def _opener(with_proxy: bool):
    """取（或创建）对应模式的 opener。"""
    key = "proxy" if with_proxy else "direct"
    opener = _OPENERS.get(key)
    if opener is None:
        if with_proxy:
            opener = urllib.request.build_opener()
        else:
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({}))
        _OPENERS[key] = opener
    return opener


def _get_json(url: str, timeout: float = TIMEOUT) -> dict:
    """GET 一个 JSON。失败时抛异常，由上层翻译成可读原因。

    连接策略（本版专门为 VPN 场景调整）：
    1. **先直连**：忽略系统代理设置，也忽略 HTTP_PROXY/HTTPS_PROXY 等环境变量。
       开 VPN 时系统代理往往指向 VPN 客户端的本地端口，走代理容易连接被拒；
       而网易云接口在国内直连最快。VPN 的整体流量路由（TUN/全局模式）没法绕，
       但能绕开它的代理设置，多数情况下直连就能通。
    2. 直连失败才退回系统代理：给"必须走代理才能上网"的网络留一条后路。
    两次请求都用新建的 Request —— urllib 走代理时会改写 Request 里的地址，
    复用同一个对象会让"直连"变回再连一次代理（这个坑实测会复现）。
    """
    errors = []
    raw = None
    # 先直连、后代理；日志里按这个顺序显示，出问题一眼看出卡在哪一步
    for with_proxy in (False, True):
        req = urllib.request.Request(url, headers={
            "User-Agent": USER_AGENT,
            "Referer": REFERER,
            "Accept": "application/json, text/plain, */*",
            # 不要压缩：省得处理 gzip，响应本来就不大
            "Accept-Encoding": "identity",
        })
        try:
            with _opener(with_proxy).open(req, timeout=timeout) as resp:
                raw = resp.read()
            break
        except urllib.error.HTTPError:
            # 接口本身返回了错误码，换代理也一样，直接交给上层处理
            raise
        except (urllib.error.URLError, OSError) as exc:
            # URL 错误和 socket 层错误都在这里；记一笔日志方便排障
            errors.append(exc)
            print(
                f"[抓词] 请求失败（{'系统代理' if with_proxy else '直连'}）：{exc}",
                flush=True)
    if raw is None:
        # 两种方式都失败：抛出最后一次的异常，保持原有的异常类型
        raise errors[-1]
    return json.loads(raw.decode("utf-8", "replace"))


def _expect_dict(data) -> dict:
    """接口返回必须是 JSON 对象。返回字符串/列表时换成一句能看懂的说明。

    踩过的坑：被限流、或请求被代理/网页认证插页时，接口可能返回一个
    JSON 字符串（例如 "请求过于频繁"），后面直接 .get() 就会报
    `'str' object has no attribute 'get'`，用户只看到一串莫名其妙的英文。
    这里统一转成明确原因，日志和搜词窗口都能直接显示。
    """
    if isinstance(data, dict):
        return data
    text = str(data).strip()
    if len(text) > 60:
        text = text[:60] + "…"
    raise RuntimeError(
        f"接口返回了非预期内容（{text or '空'}），可能被限流，请稍后重试")


def network_error_hint(exc) -> str:
    """把常见网络异常翻译成一句用户能照着做的提示（没有匹配返回空串）。"""
    text = str(exc)
    if "10061" in text or "积极拒绝" in text:
        return (
            "连接网易云被拒绝：程序已先直连、再试系统代理都没成功。"
            "请检查防火墙是否拦截了本程序；开着 VPN/加速器时，"
            "请把网易云设为直连分流，或暂时关闭代理后重试。")
    if "10060" in text or "10013" in text or "timed out" in text.lower():
        return (
            "连接网易云超时：如果开着 VPN/加速器（尤其全局/TUN 模式），"
            "请把分流规则改成直连，或暂时关闭代理后重试。")
    if "CERTIFICATE_VERIFY_FAILED" in text:
        return "HTTPS 证书校验失败：请检查系统时间，或杀毒软件的 HTTPS 扫描拦截。"
    return ""


def _artists_text(song: dict) -> str:
    """把候选歌曲的歌手拼成一个字符串（网易云字段叫 artists/ar）。"""
    artists = song.get("artists") or song.get("ar") or []
    names = []
    for item in artists:
        if isinstance(item, dict):
            names.append(item.get("name") or "")
    return "/".join(name for name in names if name)


def _norm(text: str) -> str:
    """比较用的归一化：转小写、去掉空格和标点差异。"""
    return re.sub(r"[\s\-_·・,，。.、'\"!！?？()（）\[\]【】]", "", (text or "").lower())


def _title_key(text: str) -> str:
    """歌名"主体"：去掉括号里的 feat/版本说明后再归一化。

    网易云客户端标题常写成「偽物人間40号(feat. 小豆沢…)」，
    搜索结果可能只写「偽物人間40号」；主体一致就该认，
    但《EAT》不能因为名字里含 eat 就认成《EAT YOU UP》。
    """
    s = (text or "").lower()
    s = re.sub(r"[（(\[【][^）)\]】]*[）)\]】]", "", s)
    s = re.sub(r"\b(feat|ft)\b.*$", "", s)
    return _norm(s)


def _is_title_confident(want_title: str, candidate_name: str) -> bool:
    """判断候选歌名是否和正在播放的歌"确实是同一首"。

    规则：
    - 主体完全相同 → 是（括号/feat 差异不算）；
    - 一方包含另一方，且长度接近（≥75%）→ 是（例如省略了副标题）；
    - 其余（如 EAT vs EAT YOU UP）→ 否。
    """
    want = _title_key(want_title)
    got = _title_key(candidate_name)
    if not want or not got:
        return False
    if want == got:
        return True
    if want in got or got in want:
        shorter, longer = sorted((len(want), len(got)))
        return shorter / max(1, longer) >= 0.75
    return False


def title_matches(want_title: str, candidate_name: str) -> bool:
    """对外暴露的歌名判断（main 用来核对旧缓存是不是这首歌的）。"""
    return _is_title_confident(want_title, candidate_name)


# ===========================================================================
# 搜索
# ===========================================================================
def _song_duration(song: dict) -> int:
    """取候选歌曲的时长（毫秒）。搜索接口叫 duration，详情接口有时叫 dt。"""
    for key in ("duration", "dt"):
        try:
            value = int(song.get(key) or 0)
        except (TypeError, ValueError):
            value = 0
        if value > 0:
            return value
    return 0


def _score_candidates(songs, want_title, want_artist, want_album, want_duration):
    """给每个候选打分并排序，返回带「打分理由」的列表。

    为什么不能只看歌名 + 歌手：
    同一首歌在网易云常有多个投稿（不同专辑、不同上传者），歌名歌手完全一样、
    连时长都可能一样，但歌词文本不同（有的原文是简体、有的是一首一份投稿）。
    网易云客户端播放的是其中某一条，所以我们要尽量选中同一条：
    - 专辑完全一致权重最高（来自网易云播放列表，最能定位具体投稿）；
    - 时长最接近的加分（允许 1.5 秒误差）；
    - 最后才用"搜索结果越靠前越优先"作为同分兜底。
    """
    rows = []
    for index, song in enumerate(songs):
        score = 0.0
        reasons = []
        name = song.get("name") or ""
        artists = _artists_text(song)
        album = (song.get("album") or {}).get("name") or ""
        duration = _song_duration(song)
        norm_name = _norm(name)
        norm_artists = _norm(artists)
        norm_album = _norm(album)

        if norm_name == want_title:
            score += 3
            reasons.append("歌名一致")
        elif want_title and want_title in norm_name:
            score += 1
            reasons.append("歌名包含")

        if want_artist:
            if norm_artists == want_artist:
                score += 3
                reasons.append("歌手一致")
            elif want_artist in norm_artists:
                score += 2
                reasons.append("歌手包含")

        if want_album:
            if norm_album == want_album:
                score += 2
                reasons.append("专辑一致")
            elif norm_album and (want_album in norm_album or norm_album in want_album):
                score += 1
                reasons.append("专辑部分一致")

        if want_duration:
            diff = abs(duration - want_duration) if duration else 10 ** 9
            if diff <= 1500:
                score += 2
                reasons.append(f"时长差{diff}ms")
            elif diff <= 4000:
                score += 1
                reasons.append(f"时长差{diff}ms")
            elif diff > 10000:
                score -= 1
                reasons.append(f"时长差{diff}ms")

        # 同分时越靠前越好（幅度很小，只用来稳定顺序）
        score += (len(songs) - index) * 0.01
        rows.append({
            "id": song.get("id"),
            "name": name,
            "artists": artists,
            "album": album,
            "duration_ms": duration,
            "score": round(score, 3),
            "reasons": reasons,
        })

    rows.sort(key=lambda row: row["score"], reverse=True)
    return rows


def _search_raw(keyword: str, limit: int = SEARCH_LIMIT) -> list:
    """按关键词搜单曲，返回网易云原始歌曲列表（失败抛异常给上层翻译）。"""
    query = urllib.parse.urlencode({
        "csrf_token": "",
        "s": keyword,
        "type": 1,          # 1 = 单曲
        "offset": 0,
        "total": "true",
        "limit": limit,
    })
    data = _expect_dict(_get_json(f"{SEARCH_URL}?{query}"))
    result = data.get("result") or {}
    if not isinstance(result, dict):
        raise RuntimeError("搜索接口返回结构异常（result 不是对象），可能被限流")
    songs = result.get("songs") or []
    # 只保留正常的歌曲对象，防止接口混入字符串之类的条目把后续逻辑弄崩
    return [song for song in songs if isinstance(song, dict)]


def search_candidates(keyword: str, limit: int = 20) -> list:
    """给「手动联网搜词」用：返回搜索结果列表，不做自动挑选。

    用户自己看歌名 / 歌手 / 专辑 / 时长，点哪条就用哪条。
    每项字段齐全，直接交给 fetch_and_cache_song() 即可。
    """
    keyword = (keyword or "").strip()
    if not keyword:
        return []
    rows = []
    for index, song in enumerate(_search_raw(keyword, limit)):
        sid = song.get("id")
        if not sid:
            continue
        rows.append({
            "id": sid,
            "name": song.get("name") or "",
            "artists": _artists_text(song),
            "album": (song.get("album") or {}).get("name") or "",
            "duration_ms": _song_duration(song),
            # 保留搜索顺序，界面上按原顺序展示（用户自己判断）
            "order": index,
        })
    return rows


def search_song(title: str, artist: str, album: str = "", duration_ms: int = 0) -> dict:
    """按歌名 + 歌手搜一首歌，返回候选里的最佳匹配；没有就返回空字典。

    album / duration_ms 来自网易云自己的播放列表（见 ncm_window.read_queue_track），
    用来在同名同歌手的多个投稿里挑出客户端正在播的那一条。
    拿不到时传空，退化成"歌名 + 歌手"匹配。

    关键保护：**歌名必须能对上**才接受。以前不管结果像不像都会拿第一名，
    搜索词写错或候选不相关时就会缓存一首完全不相干的歌词。
    """
    keyword = f"{title} {artist}".strip()
    songs = _search_raw(keyword, SEARCH_LIMIT)
    if not songs:
        return {}

    want_title = _norm(title)
    want_artist = _norm(artist)
    want_duration = int(duration_ms or 0)
    rows = _score_candidates(
        songs, want_title, want_artist, _norm(album), want_duration)
    # ---- 置信度检查：歌名主体必须先对上 ----
    confident = [row for row in rows
                 if _is_title_confident(title, row.get("name") or "")]
    if not confident:
        top = rows[0] if rows else {}
        print(
            f"[抓词] 搜索《{title}》没有歌名匹配的候选，已放弃"
            f"（最靠前={top.get('name')!r}/{top.get('artists')!r}）",
            flush=True,
        )
        return {}
    best = confident[0]
    if not best.get("id"):
        return {}
    reasons = best.get("reasons") or []
    if want_duration and best.get("duration_ms"):
        diff = abs(int(best["duration_ms"]) - want_duration)
        if diff > 20000:
            print(
                f"[抓词] 搜索《{title}》最靠前的候选时长差 {diff}ms，"
                f"判断不是同一首，已放弃",
                flush=True,
            )
            return {}

    return {
        "id": best["id"],
        "name": best["name"],
        "artists": best["artists"],
        "album": best["album"],
        "duration_ms": best["duration_ms"],
        "score": best["score"],
        "reasons": reasons,
        "candidate_count": len(rows),
        # 前三名摘要：只用于日志/调试面板，方便下次一眼看出匹配对不对
        "top": [(row["id"], row["album"], row["score"]) for row in rows[:3]],
    }


# ===========================================================================
# 取歌词
# ===========================================================================
def fetch_lyric(song_id: int) -> dict:
    """按歌曲 ID 取歌词。返回原始字段（lrc/tlyric/yrc/romalrc…）。"""
    # lv/kv/tv/rv/yv/ytv 都是"要哪个版本、给几份"的开关：
    # lv=歌词  tv=中文翻译  rv=罗马音  yv=逐字时间轴（yrc）
    query = urllib.parse.urlencode({
        "id": song_id,
        "lv": -1, "kv": -1, "tv": -1, "rv": -1, "yv": -1, "ytv": -1,
    })
    return _expect_dict(_get_json(f"{LYRIC_URL}?{query}"))


def _lyric_text(node) -> str:
    """从 {"lyric": "..."} 里取文本，兼容直接给字符串的情况。"""
    if isinstance(node, dict):
        return node.get("lyric") or ""
    if isinstance(node, str):
        return node
    return ""


def merge_translation(lrc_text: str, translation_text: str) -> str:
    """把中文翻译按时间戳插到原文下一行，并写成 v2 缓存格式。

    v2 的两个关键点（解决"开头被名单吃掉 / 译文重复"）：
    - 第一行写 [fmt:ncm_furigana_2] 格式头；
    - 译文行在时间标签后带 [tr] 标记，加载时不用靠"第几行"去猜。

    译文紧跟它所属的原文行：
    - 同一时间戳有多行（作词/作曲/正文）时，只插一次，且插在正文之后；
    - 名单行不挂译文；
    - 只有时间没有文字的空行直接不落盘。
    """
    if not translation_text.strip():
        return lrc_text

    # 翻译表：时间戳 → 译文
    trans = {}
    for line in translation_text.splitlines():
        m = TIME_RE.match(line.strip())
        if not m:
            continue
        minute, second = int(m.group(1)), int(m.group(2))
        ms = int((m.group(3) or "0").ljust(3, "0")[:3])
        trans[(minute, second, ms)] = line.strip()[m.end():].strip()

    # 先扫描一遍，找出每个时间戳里"最后一条正文"（名单行不算正文）
    lines = lrc_text.splitlines()
    last_lyric_index = {}
    for index, line in enumerate(lines):
        stripped = line.strip()
        m = TIME_RE.match(stripped)
        if not m:
            continue
        body = stripped[m.end():].strip()
        if not body or lyrics_store.is_credit_line(body):
            continue
        key = (int(m.group(1)), int(m.group(2)),
               int((m.group(3) or "0").ljust(3, "0")[:3]))
        last_lyric_index[key] = index

    # 再扫描一遍：把每个时间戳的非名单行按顺序收集起来。
    # 有的原始 LRC 本身就带了中文行，这时不重复追加，而是给已有那行补 [tr] 标记。
    groups = {}
    for index, line in enumerate(lines):
        stripped = line.strip()
        m = TIME_RE.match(stripped)
        if not m:
            continue
        body = stripped[m.end():].strip()
        if not body or lyrics_store.is_credit_line(body):
            continue
        key = (int(m.group(1)), int(m.group(2)),
               int((m.group(3) or "0").ljust(3, "0")[:3]))
        groups.setdefault(key, []).append(index)

    mark_indices = set()      # 已有中文行 → 直接标记为译文
    append_after = {}         # 原文行索引 → 需要追加的译文
    for key, indices in groups.items():
        text = trans.get(key)
        if not text:
            continue
        matched = None
        for index in indices:
            body = lines[index].strip()[TIME_RE.match(lines[index].strip()).end():].strip()
            if body == text:
                matched = index
                break
        if matched is not None:
            mark_indices.add(matched)
            continue
        last = last_lyric_index.get(key)
        if last is not None:
            append_after[last] = text

    merged = [lyrics_store.CACHE_HEADER]
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            continue
        m = TIME_RE.match(stripped)
        if not m:
            merged.append(stripped)
            continue
        minute, second = int(m.group(1)), int(m.group(2))
        ms = int((m.group(3) or "0").ljust(3, "0")[:3])
        body = stripped[m.end():].strip()
        if not body:
            continue      # 空时间行没有意义，不写进缓存
        mark = lyrics_store.TRANSLATION_MARK if index in mark_indices else ""
        merged.append(
            f"[{minute:02d}:{second:02d}.{ms:03d}]{mark}{body}")
        if index in append_after:
            merged.append(
                f"[{minute:02d}:{second:02d}.{ms:03d}]"
                f"{lyrics_store.TRANSLATION_MARK}{append_after[index]}")
    return "\n".join(merged)


# ===========================================================================
# 落盘与完整流程
# ===========================================================================
def _safe_name(text: str) -> str:
    """把歌名/歌手变成安全的文件名片段。"""
    name = BAD_FILENAME_RE.sub("_", (text or "").strip())
    # Windows 不允许文件名以空格或点结尾（否则资源管理器里会显示异常）
    name = name.rstrip(" .")
    if not name:
        return ""
    # 设备名（CON、NUL、COM1…）要加前缀，否则文件写不进去
    if name.upper() in WINDOWS_RESERVED_NAMES:
        name = "_" + name
    return name[:80]


def cache_path(lyrics_dir: str, title: str, artist: str) -> str:
    """缓存文件名：歌名 - 歌手.lrc（自动匹配只认歌名，歌手是给人看的）。"""
    name = f"{_safe_name(title)} - {_safe_name(artist)}".strip(" -")
    if not name:
        name = f"song-{int(time.time())}"
    return os.path.join(lyrics_dir, f"{name}.lrc")


# 本进程内"用户手动保存/粘贴/搜词固定"的歌词文件（绝对路径）。
# 自动抓词即使被要求强制重抓，也绝不能覆盖这些文件——用户的内容优先。
USER_LYRICS = set()


def mark_user_lyric(path: str):
    """登记一份用户自己确定的歌词，自动抓词从此不会再覆盖它。"""
    if path:
        USER_LYRICS.add(os.path.abspath(path))


def unmark_user_lyric(path: str):
    """删除用户歌词时取消登记，否则后续抓词会误以为文件还在。"""
    if path:
        USER_LYRICS.discard(os.path.abspath(path))


# ===========================================================================
# 抓词匹配记录（缓存文件 ↔ 曲目 id / 专辑 / 时长）
# ===========================================================================
def _load_matches() -> dict:
    """读匹配记录。文件不存在或坏了就返回空表，不影响抓词。"""
    if not os.path.isfile(MATCH_PATH):
        return {}
    try:
        with open(MATCH_PATH, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            return raw
    except Exception:
        pass
    return {}


def save_match(path: str, meta: dict):
    """把"这条缓存是用哪个曲目 id 抓的"记下来（按文件名索引）。"""
    if not path:
        return
    # 加锁把"读旧记录 → 改一条 → 写回"保护起来，避免两个线程同时写时互相覆盖。
    with _MATCH_LOCK:
        data = _load_matches()
        data[os.path.basename(path)] = {
            "song_id": meta.get("song_id"),
            "name": meta.get("matched_name"),
            "artists": meta.get("matched_artists"),
            "album": meta.get("album"),
            "duration_ms": meta.get("duration_ms"),
            "score": meta.get("match_score"),
            "reasons": meta.get("match_reasons") or [],
            "expected_album": meta.get("expected_album") or "",
            "expected_duration_ms": meta.get("expected_duration_ms") or 0,
            "candidate_count": meta.get("candidate_count") or 0,
            "top_candidates": meta.get("top_candidates") or [],
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        try:
            _atomic_write_json(MATCH_PATH, data)
        except Exception as exc:
            print(f"[抓词] 匹配记录保存失败：{exc}", flush=True)


def match_info(path: str) -> dict:
    """查这条缓存上次是用哪个曲目抓的；没有记录返回空字典。"""
    if not path:
        return {}
    return _load_matches().get(os.path.basename(path)) or {}


# ===========================================================================
# 歌词缓存清单（清理缓存用）
# ===========================================================================
def _load_cache_manifest() -> list:
    """读缓存清单。文件不存在、坏了都返回空表，不影响程序。"""
    if not os.path.isfile(CACHE_MANIFEST_PATH):
        return []
    try:
        with open(CACHE_MANIFEST_PATH, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, list):
            return [str(p) for p in raw if isinstance(p, str)]
    except Exception:
        pass
    return []


def _save_cache_manifest(paths: list):
    try:
        _atomic_write_json(CACHE_MANIFEST_PATH, sorted(set(paths)))
    except Exception as exc:
        print(f"[抓词] 缓存清单保存失败：{exc}", flush=True)


def register_cache_path(path: str):
    """把刚抓下来的歌词文件登记为缓存（主线程调用，避免并发写）。"""
    paths = _load_cache_manifest()
    if path not in paths:
        paths.append(path)
        _save_cache_manifest(paths)


def cache_manifest_count() -> int:
    return len(_load_cache_manifest())


def cache_manifest_exists() -> bool:
    """缓存清单文件是否存在（区分"从没登记过"和"登记过但已清空"）。"""
    return os.path.isfile(CACHE_MANIFEST_PATH)


def count_lrc_files(lyrics_dir: str) -> int:
    """歌词目录里有多少个 .lrc（只数顶层，不递归）。"""
    if not os.path.isdir(lyrics_dir):
        return 0
    return sum(1 for n in os.listdir(lyrics_dir) if n.lower().endswith(".lrc"))


def clean_lyrics_cache(lyrics_dir: str, adopt_existing: bool = True):
    """删除联网抓词的缓存文件，返回 (删掉几个, 失败几个, 原有登记数)。

    旧版本没有缓存清单：第一次清理时（清单为空）把现有 .lrc 当作缓存登记。
    调用方应先弹确认框，告诉用户"会把现有 N 个歌词文件视为缓存"。
    """
    paths = _load_cache_manifest()
    # 只有"清单文件从没存在过"才把现有歌词当作旧版本缓存；
    # 清理过一次之后清单是空数组，用户后来手动放进去的 LRC 不会被误删。
    if adopt_existing and not os.path.isfile(CACHE_MANIFEST_PATH) \
            and os.path.isdir(lyrics_dir):
        paths = [os.path.join(lyrics_dir, n) for n in os.listdir(lyrics_dir)
                 if n.lower().endswith(".lrc")]
        _save_cache_manifest(paths)

    total = len(paths)
    deleted = 0
    failed = 0
    remain = []
    for path in paths:
        if not os.path.isfile(path):
            continue          # 已经被手动删掉，从清单里移除
        try:
            os.remove(path)
            deleted += 1
        except Exception as exc:
            failed += 1
            remain.append(path)
            print(f"[清理] 删除失败 {path}：{exc}", flush=True)
    _save_cache_manifest(remain)
    return deleted, failed, total


def fetch_and_cache(title: str, artist: str, lyrics_dir: str,
                    force: bool = False, album: str = "",
                    duration_ms: int = 0) -> FetchResult:
    """完整流程：搜索 → 取词 → 合并翻译 → 存成 v2 LRC。

    force=True 时允许覆盖同名缓存（体检不合格需要重新抓词时用）。
    album / duration_ms 是"当前这首歌在网易云播放列表里的专辑和时长"，
    用来在同名同歌手的多个投稿中选中客户端正在播的那一条；
    拿不到就传空，退化成歌名 + 歌手匹配。
    任何一步失败都返回 ok=False + 可读原因，绝不抛异常给界面。
    """
    started = time.perf_counter()

    def elapsed():
        return int((time.perf_counter() - started) * 1000)

    if not (title or "").strip():
        return FetchResult(False, reason="没有歌名，无法搜索")

    # ---- 1. 搜索 ----
    try:
        song = search_song(title, artist, album=album, duration_ms=duration_ms)
    except urllib.error.HTTPError as exc:
        return FetchResult(False, reason=f"搜索接口 HTTP {exc.code}")
    except urllib.error.URLError as exc:
        return FetchResult(False, reason=f"网络不可用/超时（{exc.reason}）")
    except TimeoutError:
        return FetchResult(False, reason="搜索接口超时")
    except Exception as exc:
        return FetchResult(False, reason=f"搜索接口异常（{exc}）")

    if not song:
        return FetchResult(
            False,
            reason="没有搜到匹配的歌词（歌名或时长对不上，可用「手动联网搜词」）")

    song_id = song.get("id")
    if not song_id:
        return FetchResult(False, reason="搜索结果里没有歌曲 ID")

    # 匹配信息：写进日志和调试面板，下次一眼就能看出"用的是哪一条投稿"
    match_meta = {
        "song_id": song_id,
        # 请求时正在播的歌（和 matched_* 不同：后者是搜到的那条投稿的实际名字）
        "request_song": title,
        "request_artist": artist,
        "matched_name": song.get("name") or "",
        "matched_artists": song.get("artists") or "",
        "album": song.get("album") or "",
        "duration_ms": song.get("duration_ms") or 0,
        "match_score": song.get("score"),
        "match_reasons": song.get("reasons") or [],
        "candidate_count": song.get("candidate_count") or 0,
        "top_candidates": song.get("top") or [],
        "expected_album": album or "",
        "expected_duration_ms": int(duration_ms or 0),
    }

    # ---- 2. 取歌词 ----
    try:
        data = fetch_lyric(song_id)
    except urllib.error.HTTPError as exc:
        return FetchResult(False, reason=f"歌词接口 HTTP {exc.code}")
    except urllib.error.URLError as exc:
        return FetchResult(False, reason=f"网络不可用/超时（{exc.reason}）")
    except TimeoutError:
        return FetchResult(False, reason="歌词接口超时")
    except Exception as exc:
        return FetchResult(False, reason=f"歌词接口异常（{exc}）")

    if data.get("code") not in (200, None):
        return FetchResult(False, reason=f"歌词接口返回 code={data.get('code')}")

    lrc_text = _lyric_text(data.get("lrc"))
    if not lrc_text.strip():
        return FetchResult(
            False,
            reason="接口正常但没有歌词（纯音乐或未上传）",
            meta=dict(match_meta),
        )

    # 有翻译就合并成"原文 + 翻译"的中日对照格式
    trans_text = _lyric_text(data.get("tlyric"))
    merged = merge_translation(lrc_text, trans_text)

    # 逐字时间轴（yrc）和罗马音（romalrc）：本版只探测记录，不参与绘制
    yrc_text = _lyric_text(data.get("yrc"))
    roma_text = _lyric_text(data.get("romalrc"))

    # ---- 3. 落盘 ----
    try:
        os.makedirs(lyrics_dir, exist_ok=True)
        # 缓存按"正在播放的这首歌"命名，而不是按搜到的那条投稿命名。
        # 否则同名不同投稿会让文件名对不上，切歌回来又变成"没歌词"，
        # 也容易出现"上一首的歌词"混进这一首。
        path = cache_path(lyrics_dir, title, artist)
        # 已有同名文件就不覆盖：用户可能手动改过；只有明确要求重抓时才覆盖
        if os.path.exists(path) and not force:
            return FetchResult(
                True, path=path, reason="已有同名缓存",
                meta={**match_meta, "elapsed_ms": elapsed(), "cached": True})
        # 用户手动保存的歌词（本次运行内登记的路径）永远不覆盖
        if os.path.abspath(path) in USER_LYRICS:
            return FetchResult(
                True, path=path, reason="用户已保存这份歌词",
                meta={**match_meta, "elapsed_ms": elapsed(),
                      "cached": True, "user_pinned": True})
        # 磁盘上已有文件、但没有抓词来源记录 → 这是用户以前手动保存的词，
        # 即使 force=True 也不覆盖（force 只用于替换"我们自己抓错的缓存"）。
        if os.path.exists(path) and not match_info(path):
            return FetchResult(
                True, path=path, reason="本地已有用户保存的歌词",
                meta={**match_meta, "elapsed_ms": elapsed(),
                      "cached": True, "user_pinned": True})
        with open(path, "w", encoding="utf-8") as f:
            f.write(merged)
        # 记录这次用的是哪个曲目：重启后调试面板/日志还能看出匹配对不对
        match_meta["elapsed_ms"] = elapsed()
        save_match(path, match_meta)
    except Exception as exc:
        return FetchResult(False, reason=f"写入歌词文件失败（{exc}）")

    meta = {
        **match_meta,
        "lrc_chars": len(lrc_text),
        "merged_lines": merged.count("\n") + 1,
        "translation_chars": len(trans_text),
        "has_yrc": bool(yrc_text.strip()),
        "has_romalrc": bool(roma_text.strip()),
        "elapsed_ms": elapsed(),
    }
    return FetchResult(True, path=path, reason="", meta=meta)


def fetch_and_cache_song(song_id: int, title: str, artist: str,
                         lyrics_dir: str, album: str = "",
                         duration_ms: int = 0) -> FetchResult:
    """「手动联网搜词」用：直接按用户选中的 song_id 取词并落盘。

    和自动抓词的区别：
    - 不再搜索、不再打分，用户选哪条就是哪条；
    - 文件按**正在播放的歌**命名，切歌回来仍能精确匹配到这份歌词；
    - 覆盖同名文件（用户明确选了这一条，旧内容作废）。
    """
    if not song_id:
        return FetchResult(False, reason="没有选中的歌曲 ID")
    if not (title or "").strip():
        return FetchResult(False, reason="还没识别到正在播放的歌曲")

    try:
        data = fetch_lyric(int(song_id))
    except urllib.error.HTTPError as exc:
        return FetchResult(False, reason=f"歌词接口 HTTP {exc.code}")
    except urllib.error.URLError as exc:
        return FetchResult(False, reason=f"网络不可用/超时（{exc.reason}）")
    except TimeoutError:
        return FetchResult(False, reason="歌词接口超时")
    except Exception as exc:
        return FetchResult(False, reason=f"歌词接口异常（{exc}）")

    if data.get("code") not in (200, None):
        return FetchResult(False, reason=f"歌词接口返回 code={data.get('code')}")

    lrc_text = _lyric_text(data.get("lrc"))
    if not lrc_text.strip():
        return FetchResult(False, reason="这首歌没有歌词（纯音乐或未上传）")

    trans_text = _lyric_text(data.get("tlyric"))
    merged = merge_translation(lrc_text, trans_text)
    yrc_text = _lyric_text(data.get("yrc"))
    roma_text = _lyric_text(data.get("romalrc"))

    try:
        os.makedirs(lyrics_dir, exist_ok=True)
        path = cache_path(lyrics_dir, title, artist)
        with open(path, "w", encoding="utf-8") as f:
            f.write(merged)
        save_match(path, {
            "song_id": song_id,
            "request_song": title,
            "request_artist": artist,
            "matched_name": title,
            "matched_artists": artist,
            "album": album,
            "duration_ms": int(duration_ms or 0),
            "match_score": None,
            "match_reasons": ["用户手动选择"],
            "candidate_count": 0,
            "top_candidates": [],
            "expected_album": album,
            "expected_duration_ms": int(duration_ms or 0),
            "manual": True,
        })
    except Exception as exc:
        return FetchResult(False, reason=f"写入歌词文件失败（{exc}）")

    return FetchResult(True, path=path, reason="", meta={
        "song_id": song_id,
        "matched_name": title,
        "matched_artists": artist,
        "album": album,
        "duration_ms": int(duration_ms or 0),
        "match_reasons": ["用户手动选择"],
        "manual": True,
        "merged_lines": merged.count("\n") + 1,
        "translation_chars": len(trans_text),
        "has_yrc": bool(yrc_text.strip()),
        "has_romalrc": bool(roma_text.strip()),
    })


def forget_cache_path(path: str):
    """把某个文件从"联网缓存清单"里移除（用户手动固定/删除时用）。"""
    if not path:
        return
    paths = _load_cache_manifest()
    if path in paths:
        _save_cache_manifest([p for p in paths if p != path])


def forget_match(path: str):
    """删除某个歌词文件的"抓词来源"记录。"""
    if not path:
        return
    data = _load_matches()
    if os.path.basename(path) in data:
        data.pop(os.path.basename(path), None)
        try:
            os.makedirs(DATA_DIR, exist_ok=True)
            with open(MATCH_PATH, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception as exc:
            print(f"[抓词] 匹配记录更新失败：{exc}", flush=True)
