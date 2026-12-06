# -*- coding: utf-8 -*-
"""
歌词文本加载：把 LRC 文件（或直接粘贴的文本）变成"时间轴 + 原文行"的结构。

LRC 是一种很简单的歌词格式，一行长这样：
    [00:12.34]沈むように溶けてゆくように
方括号里是"第几秒"，后面是这一行歌词。
开头还会有一些元信息，比如 [ti:歌名]、[ar:歌手]、[offset:偏移毫秒]。

这一轮只用到"原文行"，时间轴先解析好存着（下一轮做进度同步时直接用）。
"""

import os
import re
import tempfile
from dataclasses import dataclass, field

# 匹配行首的时间标签，例如 [00:12.34] 或 [1:02]（分钟最多三位、小数最多三位）。
# 分钟允许三位是为了兼容 100 分钟以上的长混音：联网抓词那边就是按三位写的，
# 两边规则不一致时，这种歌词会被当成"没有时间标签的行"，进而引发排序崩溃。
TIME_TAG_RE = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
# 匹配元信息标签，例如 [ti:歌名]。
# 标签名必须以英文字母开头：否则「[00:12.34]今日は[晴天]」会把 "00"
# 当成标签名，整行歌词被当作元信息吞掉，屏幕上就少一句。
# 用字母开头（而不是只认固定几个名字）可以保留 [qq:...] 这类自定义标签的旧行为。
META_TAG_RE = re.compile(r"^\[([A-Za-z][\w-]*):(.*)\]$")

# 制作人员名单行，例如「作词 : 米津玄師」「Lyrics: ...」。
# 不少中文 LRC 会把名单也带上时间标签，如果不滤掉，歌词条第一页会全是名单。
CREDIT_RE = re.compile(
    r"^\s*[\[【(（]?\s*("
    r"制作人|製作人|作词|作詞|作曲|编曲|編曲|翻译|翻訳|出品|监制|監製|混音|母带|母帶"
    r"|录音|錄音|和声|和聲|吉他|贝斯|貝斯|鼓|键盘|鍵盤|弦乐|弦樂|配器|人声|人聲"
    r"|演唱|原唱|歌手|策划|策劃|统筹|統籌|发行|發行|词|詞|曲"
    r"|播放量|再生数|再生數|时长|時長"
    r"|lyrics?|music|arrangement|producer(?:\(s\))?|composer|composed|written|performed"
    r"|vocals?|guitars?|bass|drums?|piano|strings|recording|mixing|mastering"
    r"|mix|master|op|sp|isrc|publisher|singer|views|original upload date"
    r")\s*[:：]",
    re.IGNORECASE,
)

# 名单/版权信息的"关键词"：只要出现就算名单行，不看有没有冒号。
# 网易云抓词会在末尾附一条「谢谢支持~ありがとう<2750,-164115,0>～」，
# 这类行如果混进歌词，会占掉显示槽位，还会把"最长句"撑得很大。
CREDIT_HINTS = (
    "歌词贡献者", "翻译贡献者", "翻譯貢獻者", "歌词制作", "歌詞製作",
    "谢谢支持", "感謝支持", "感谢支持",
    "网易云音乐", "網易雲音樂", "QQ音乐", "酷狗音乐", "酷我音乐",
    "Provided to YouTube", "Auto-generated", "Release - Topic",
    "Lyrics by", "Composed by", "Arranged by", "Produced by",
    "Mixed by", "Mastered by", "Written by", "Performed by",
)

# 网易云抓词接口附带的机器标记：<2750,-164115,0>
NETEASE_META_RE = re.compile(r"<\s*-?\d+\s*,\s*-?\d+\s*,\s*-?\d+\s*>")

# 假名（平假名 + 片假名）：判断"同一时间戳里哪一行是日文原文"用。
# 网易云会把「作词/作曲」和第一句歌词都标在 00:00.000，过滤名单后
# 译文可能排在原文前面，靠"含不含假名"把原文认出来。
KANA_RE = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff]")

# ---- 缓存格式版本 ----
# v2 相比旧缓存多了两样东西，用来彻底解决"开头行被名单吃掉 / 译文重复"：
# 1. 文件第一行是 [fmt:ncm_furigana_2] 头，加载时一眼看出是新格式；
# 2. 译文行在时间标签后面带 [tr] 标记，不再靠"第几行"或"像不像中文"去猜。
CACHE_FORMAT_VERSION = 2
CACHE_HEADER = f"[fmt:ncm_furigana_{CACHE_FORMAT_VERSION}]"
CACHE_HEADER_RE = re.compile(r"^\[fmt:ncm_furigana_(\d+)\]\s*$")
TRANSLATION_MARK = "[tr]"

# 没有假名时区分"日文原文 / 中文译文"的兜底特征字。
# 只收集简体中文常用、日文基本不用的字；命中任意一个就当作中文译文。
# 注意：这只是旧缓存的兜底；v2 缓存用 [tr] 标记，不依赖这个判断。
_ZH_HINTS = set(
    "这那么什怎样说话时爱见还从来到过应该觉让给没很对开关门问题实现样"
    "为与专业东丝丢两严丧个丰临丽举义乌乐乔习乡书买乱争于亏云亚产亩亲亿仅"
    "谢您"
)


def is_credit_line(text: str) -> bool:
    """判断这一行是不是名单 / 版权信息（不是真正的歌词）。"""
    s = (text or "").strip()
    if not s:
        return False
    if CREDIT_RE.match(s):
        return True
    if NETEASE_META_RE.search(s):
        return True
    low = s.lower()
    # 链接、观看量、上传信息等，属于来源说明，不是歌词
    if "http://" in low or "https://" in low:
        return True
    return any(hint.lower() in low for hint in CREDIT_HINTS)


@dataclass
class LyricLine:
    """一行歌词：什么时候唱 + 唱什么。"""
    time_ms: int      # 这一行开始的时间（毫秒）。没有时间轴时按行号递增，仅用于排序
    text: str         # 原文（不含时间标签）
    # 这一行是不是"中文翻译行"。必须显式记下来，不能靠"看着像中文"去猜：
    # 短句（比如「所以」「右 左」）长得很像日语汉字，猜的话会漏判。
    is_translation: bool = False


@dataclass
class LyricDoc:
    """一份完整歌词。"""
    title: str = ""
    artist: str = ""
    source: str = ""          # 来源说明，显示在调试面板里（文件名 / 粘贴 / 示例）
    offset_ms: int = 0        # LRC 里的整体偏移量（还没用上，先存着）
    has_timing: bool = False  # 是否真的带时间轴
    lines: list = field(default_factory=list)
    removed_credits: int = 0  # 解析时丢掉了多少条名单/版权信息（排障用）
    # ---- 体检用的统计（批量审计 / 自动升级时使用）----
    format_version: int = 0       # 0/1 = 旧缓存，2 = 带 [fmt] 头和 [tr] 译文标记
    ambiguous_groups: int = 0     # 无法确定原文/译文的同时间戳分组数量
    duplicate_lines: int = 0      # 组内重复、被去重掉的行数（旧缓存重复译文）
    orphan_translations: int = 0  # 找不到原文、被丢掉的译文数量
    file_valid_lines: int = 0     # 文件里有效行数（去重后的非名单行），体检对比用
    file_first_time_ms: int = 0   # 文件里首个有效行的时间，体检对比用


def decode_bytes(raw: bytes) -> str:
    """把文件字节变成文字。

    为什么要专门做这一步：歌词文件有 UTF-8、UTF-8 BOM、UTF-16、GBK 几种常见编码，
    直接按 UTF-8 读会把中文/日文读成乱码。这里按"最可能的顺序"逐个试。
    """
    # 有 BOM 的直接按 BOM 来
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig")
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        return raw.decode("utf-16")
    for enc in ("utf-8", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    # 实在不行就用替换字符，保证程序不崩（用户会看到乱码，但能继续操作）
    return raw.decode("utf-8", errors="replace")


def _looks_chinese(text: str) -> bool:
    """旧缓存没有假名时，用简体特征字粗略判断这行像不像中文译文。"""
    return any(ch in _ZH_HINTS for ch in text)


def parse_lrc(text: str, source: str = "", preserve_all: bool = False) -> LyricDoc:
    """解析 LRC / 纯文本歌词。

    兼容三种情况：
    1. 标准 LRC：每行 [时间]歌词；
    2. 一行有多个时间标签：[00:12.00][01:20.00]同一句；
    3. 完全没时间标签的纯文本：按行号当顺序，has_timing=False。

    preserve_all=True 用于"用户自己上传/粘贴的歌词"：
    不再因为"分不清原文译文"而丢行（只丢明确是名单/版权的行）。
    用户手动选的词哪怕格式不标准，也要尽量完整显示出来。
    """
    doc = LyricDoc(source=source)
    raw_lines = []

    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue

        # 缓存格式头：[fmt:ncm_furigana_2]
        header = CACHE_HEADER_RE.match(line)
        if header:
            doc.format_version = int(header.group(1))
            continue

        # 先看是不是元信息标签
        meta = META_TAG_RE.match(line)
        if meta:
            key, value = meta.group(1).lower(), meta.group(2).strip()
            if key == "ti":
                doc.title = value
            elif key == "ar":
                doc.artist = value
            elif key == "offset":
                try:
                    doc.offset_ms = int(value)
                except ValueError:
                    pass
            continue  # 元信息不是歌词，跳过

        # 把行首所有时间标签都取出来（可能不止一个）
        times = []
        pos = 0
        while True:
            m = TIME_TAG_RE.match(line, pos)
            if not m:
                break
            minute = int(m.group(1))
            second = int(m.group(2))
            frac = m.group(3) or "0"
            # 小数部分可能是 1~3 位，统一换算成毫秒
            millis = int(frac.ljust(3, "0")[:3])
            times.append((minute * 60 + second) * 1000 + millis)
            pos = m.end()

        body = line[pos:].strip()
        # v2 缓存：译文行形如 [00:07.000][tr]中文译文，先摘掉标记
        marked_translation = body.startswith(TRANSLATION_MARK)
        if marked_translation:
            body = body[len(TRANSLATION_MARK):].strip()
        if not body:
            continue  # 只有时间没有文字的空行，忽略

        # 名单行（作词/作曲/编曲…）不是歌词，最后统一过滤
        if times:
            for t in times:
                raw_lines.append((t, body, marked_translation))
        else:
            raw_lines.append((None, body, marked_translation))

    # ---- 名单过滤规则（通用，不针对某首歌）----
    # 1. 同一时间戳下既有名单行、又有正常歌词：只删名单行，歌词保留。
    #    （网易云常把「作词 / 作曲」和第一句都标在 00:00.000）
    # 2. 同一时间戳下全都是名单行：整组丢弃（包括它们的译文）。
    # 3. 首行就是正文、没有任何名单：原样保留。
    # 4. 一首歌出现多组名单（开头一组、结尾一组）：每组独立按上面规则处理。
    credit_counts = {}
    total_counts = {}
    for t, _s, _m in raw_lines:
        if t is None:
            continue
        total_counts[t] = total_counts.get(t, 0) + 1
        if is_credit_line(_s):
            credit_counts[t] = credit_counts.get(t, 0) + 1
    all_credit_times = {t for t in total_counts
                        if credit_counts.get(t, 0) == total_counts[t]}
    kept = []
    credit_removed_times = set()
    for t, s, marked in raw_lines:
        if is_credit_line(s) or (t is not None and t in all_credit_times):
            doc.removed_credits += 1
            if t is not None:
                credit_removed_times.add(t)
            continue
        kept.append((t, s, marked))
    raw_lines = kept

    if not raw_lines:
        return doc

    # 有没有时间轴不能只看第一行：有些歌词会混着"带时间"和"不带时间"的行。
    # 只要有一行带时间，就按有时间轴处理。
    doc.has_timing = any(t is not None for t, _s, _m in raw_lines)

    if doc.has_timing:
        # ---- 同一时间戳的分组规则（通用）----
        # 一行里可能出现：原文、译文、名单、空行。名单已经过滤掉，剩下按时间戳分组。
        # 组内处理顺序：
        #   a) 完全相同的文本只留一份（旧缓存会把一条译文重复插好几遍）；
        #   b) v2 缓存：带 [tr] 的就是译文，不带的就是原文，不靠顺序猜；
        #   c) 旧缓存：含假名的行是日文原文，其余是译文；没有假名时用简体字兜底；
        #      仍无法判断时标记 ambiguous，交给体检去重新抓词，绝不写回文件；
        #   d) 输出顺序统一为"先原文、后译文"，保证译文跟随它所属的原文行。
        # 排序前先给"没有时间标签的零散行"补一个临时时间：
        # 紧跟在上一句后面（+1ms），这样既不会因为 None 参与排序而崩溃，
        # 也不会把这几句歌词直接丢掉。
        normalized = []
        last_time = 0
        for t, s, marked in raw_lines:
            if t is None:
                t = last_time + 1
            last_time = t
            normalized.append((t, s, marked))
        entries = sorted(normalized, key=lambda x: x[0])
        groups = []
        for t, s, marked in entries:
            if groups and groups[-1][0] == t:
                groups[-1][1].append((s, marked))
            else:
                groups.append((t, [(s, marked)]))

        lines = []
        for t, items in groups:
            # a) 组内去重（保持第一次出现的顺序）。
            # 同一句既是原文又是译文（文本完全相同）时，**以原文为准**：
            # 以前优先保留 [tr] 标记那份，会把原文降级成译文，
            # v2 的"只有译文"分支可能因此把整句吃掉。
            uniq = []
            seen = {}
            for s, marked in items:
                if s in seen:
                    doc.duplicate_lines += 1
                    if seen[s][1] and not marked:
                        seen[s] = (s, marked)
                else:
                    seen[s] = (s, marked)
                    uniq.append(s)
            uniq = [(s, seen[s][1]) for s in uniq]
            doc.file_valid_lines += len(uniq)
            doc.file_first_time_ms = min(doc.file_first_time_ms or t, t)

            originals = []
            translations = []
            had_credit = t in credit_removed_times
            if doc.format_version >= 2:
                # b) v2：标记说话，不猜
                for s, marked in uniq:
                    if marked:
                        translations.append(s)
                    else:
                        originals.append(s)
                if not originals:
                    # 只有译文没有原文：说明上游漏了原文行或缓存写坏了。
                    # **不再丢弃**——宁可把这段文字当作原文行显示，
                    # 也不能让整句从歌词里消失（用户反馈过多次"缺句"）。
                    # 计入 orphan_translations 只用于体检统计，不影响显示。
                    doc.orphan_translations += len(translations)
                    originals = translations
                    translations = []
            else:
                # c) 旧格式：按内容判断原文 / 译文
                kana_lines = [s for s, _m in uniq if KANA_RE.search(s)]
                if kana_lines:
                    # 含假名的都是日文原文；不含假名的按译文处理
                    originals = kana_lines
                    translations = [s for s, _m in uniq if s not in kana_lines]
                else:
                    zh_lines = [s for s, _m in uniq if _looks_chinese(s)]
                    if len(zh_lines) == 1:
                        translations = zh_lines
                        originals = [s for s, _m in uniq if s != zh_lines[0]]
                        if not originals:
                            # 这一组只剩一行"像中文"的内容：可能是译文失去原文，
                            # 也可能是无假名的日文/英文混排行。保留显示，绝不吞掉。
                            doc.orphan_translations += len(translations)
                            originals = translations
                            translations = []
                    elif len(uniq) == 1:
                        only = uniq[0][0]
                        # 单行组一定是歌词：即使它"像中文"，也可能是无假名的
                        # 日文/英文混排句。以前跟着名单行一起丢，现在保留。
                        if (had_credit and _looks_chinese(only)
                                and not KANA_RE.search(only)):
                            doc.orphan_translations += 1
                        originals = [only]
                    else:
                        # 无法可靠判断：临时按"第一行原文、后面译文"展示，
                        # 同时记 ambiguous，体检时会标记为需要重新抓词。
                        doc.ambiguous_groups += 1
                        originals = [uniq[0][0]]
                        translations = [s for s, _m in uniq[1:]]

            # d) 先原文、后译文
            for s in originals:
                lines.append(LyricLine(
                    time_ms=t + doc.offset_ms, text=s, is_translation=False))
            for s in translations:
                lines.append(LyricLine(
                    time_ms=t + doc.offset_ms, text=s, is_translation=True))
        doc.lines = lines
    else:
        doc.file_valid_lines = len(raw_lines)
        doc.lines = [LyricLine(time_ms=i * 1000, text=s)
                     for i, (_t, s, _m) in enumerate(raw_lines)]

    return doc


def load_lrc_file(path: str, preserve_all: bool = False) -> LyricDoc:
    """从磁盘读一个 .lrc / .txt 文件。

    preserve_all=True 表示这是用户自己选的文件：解析时尽量不丢行。
    """
    with open(path, "rb") as f:
        raw = f.read()
    text = decode_bytes(raw)
    doc = parse_lrc(text, source=os.path.basename(path), preserve_all=preserve_all)
    # 文件名通常是「歌名 - 歌手.lrc」，用它补全缺失的标题信息
    if not doc.title:
        stem = os.path.splitext(os.path.basename(path))[0]
        if " - " in stem:
            doc.title, doc.artist = [p.strip() for p in stem.rsplit(" - ", 1)]
        else:
            doc.title = stem
    return doc


def save_lyric_file(path: str, doc: LyricDoc):
    """把一份歌词保存成程序自己的歌词文件（上传 / 粘贴 / 手动搜词共用）。

    有时间轴 → 写成 v2 缓存格式（带 [tr] 标记，重新加载不会丢行）；
    没时间轴 → 原样按行保存（不带时间标签，加载后依然不会自动翻页）。
    """
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    if doc.has_timing:
        text = build_cache_text(doc)
    else:
        text = "\n".join(line.text for line in doc.lines if line.text.strip()) + "\n"
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def build_cache_text(doc: LyricDoc) -> str:
    """把解析结果写成 v2 缓存：格式头 + 原文行 + 带 [tr] 的译文行。"""
    out = [CACHE_HEADER]
    for line in doc.lines:
        total = max(0, line.time_ms - doc.offset_ms)
        minute, rem = divmod(total, 60000)
        second, millis = divmod(rem, 1000)
        mark = TRANSLATION_MARK if line.is_translation else ""
        out.append(f"[{minute:02d}:{second:02d}.{millis:03d}]{mark}{line.text}")
    return "\n".join(out) + "\n"


def audit_text(text: str, doc: LyricDoc = None) -> dict:
    """给一份歌词文本做体检，返回可直接打表的结果。"""
    doc = doc if doc is not None else parse_lrc(text)
    parsed_first = (doc.lines[0].time_ms - doc.offset_ms) if doc.lines else -1
    file_first = doc.file_first_time_ms if doc.has_timing else -1
    lost_head = bool(
        doc.has_timing and doc.lines and file_first >= 0
        and parsed_first > file_first
    )
    # 有效的去重行里，扣掉"故意丢掉的孤儿译文"，剩下的应该全部被解析出来
    expected = doc.file_valid_lines - doc.orphan_translations
    lost_lines = doc.has_timing and expected > len(doc.lines)

    needs_refetch = bool(
        doc.has_timing and (
            doc.ambiguous_groups > 0
            or lost_head
            or lost_lines
            or (doc.file_valid_lines > 0 and not doc.lines)
        )
    )
    needs_rewrite = bool(
        doc.has_timing and not needs_refetch and (
            doc.format_version < CACHE_FORMAT_VERSION
            or doc.duplicate_lines > 0
        )
    )
    if not doc.has_timing:
        conclusion = "无时间轴（纯文本），不参与缓存升级"
    elif not doc.lines:
        conclusion = "没有可用歌词"
    elif needs_refetch:
        conclusion = "需重新抓词（原文/译文无法确定或丢行）"
    elif needs_rewrite:
        conclusion = "可自动修复（旧格式 / 重复译文）"
    else:
        conclusion = "正常（v2）"

    return {
        "format": doc.format_version,
        "file_lines": doc.file_valid_lines,
        "parsed_lines": len(doc.lines),
        "first_time_ms": parsed_first,
        "file_first_time_ms": file_first,
        "duplicate": doc.duplicate_lines,
        "ambiguous": doc.ambiguous_groups,
        "orphan": doc.orphan_translations,
        "removed_credits": doc.removed_credits,
        "lost_head": lost_head,
        "lost_lines": lost_lines,
        "needs_refetch": needs_refetch,
        "needs_rewrite": needs_rewrite,
        "rewritten": False,
        "conclusion": conclusion,
        "doc": doc,
    }


def audit_file(path: str) -> dict:
    """体检一个 .lrc 文件（只读，不修改）。"""
    with open(path, "rb") as f:
        text = decode_bytes(f.read())
    result = audit_text(text)
    result["path"] = path
    result["name"] = os.path.basename(path)
    return result


def load_cache_file(path: str):
    """加载缓存：体检 → 安全时自动升级到 v2 → 返回 (doc, 体检结果)。

    升级不会改变可显示内容：只补格式头、补 [tr] 标记、去掉重复译文。
    如果原文/译文无法可靠判断（ambiguous），绝不写回文件，标记 needs_refetch，
    由调用方决定是否重新联网抓词。
    """
    with open(path, "rb") as f:
        text = decode_bytes(f.read())
    doc = parse_lrc(text, source=os.path.basename(path))
    report = audit_text(text, doc)
    report["path"] = path
    report["name"] = os.path.basename(path)

    if doc.has_timing and not report["needs_refetch"] and (
            doc.format_version < CACHE_FORMAT_VERSION
            or doc.duplicate_lines > 0):
        new_text = build_cache_text(doc)
        # 这个文件也可能是用户自己放进歌词库的 LRC，升级时同样要用
        # "临时文件 + 原子替换"，避免写到一半失败把原歌词弄坏。
        tmp_path = ""
        try:
            fd, tmp_path = tempfile.mkstemp(
                prefix=".lrc-", suffix=".tmp", dir=os.path.dirname(path) or ".")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(new_text)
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
        new_doc = parse_lrc(new_text, source=os.path.basename(path))
        new_report = audit_text(new_text, new_doc)
        new_report.update({
            "path": path,
            "name": os.path.basename(path),
            "rewritten": True,
        })
        report = new_report
        doc = new_doc

    if not doc.title:
        stem = os.path.splitext(os.path.basename(path))[0]
        if " - " in stem:
            doc.title, doc.artist = [p.strip() for p in stem.rsplit(" - ", 1)]
        else:
            doc.title = stem
    return doc, report


def normalize_match(text: str) -> str:
    """匹配用的归一化：小写、去掉空格和常见标点。

    只用于"判断是不是同一首"，不改变显示文字。
    """
    return re.sub(r"[\s\-_·・,，。.、'\"!！?？()（）\[\]【】]",
                  "", (text or "").lower())


def _stem_song_artist(stem: str):
    """把「歌名 - 歌手」拆成两段；没有分隔符时整串当歌名。"""
    if " - " in stem:
        song, artist = stem.rsplit(" - ", 1)
        return song.strip(), artist.strip()
    return stem.strip(), ""


def find_local_lyric(lyrics_dir: str, song: str, artist: str = "") -> str:
    """在本地歌词库里找"这首歌"的文件（歌名必须精确匹配）。

    以前的规则是"文件名包含歌名就算命中"，短歌名会误伤：
    比如正在播《EAT》，可能命中《EAT YOU UP》《Heartbeat》之类的文件，
    表现就是"拿到了不知哪首歌的歌词"。现在改成：
    1. 先把文件名拆成「歌名 - 歌手」，歌名归一化后必须**完全相等**；
    2. 歌手能对上再加分，都同名时优先选歌手一致的；
    3. 没有任何精确匹配就返回空，交给联网抓词 / 手动搜词，绝不乱拿。
    """
    if not song or not os.path.isdir(lyrics_dir):
        return ""
    want_song = normalize_match(song)
    want_artist = normalize_match(artist)
    best = ""
    best_score = 0
    for name in os.listdir(lyrics_dir):
        if not name.lower().endswith((".lrc", ".txt")):
            continue
        stem = os.path.splitext(name)[0]
        file_song, file_artist = _stem_song_artist(stem)
        if normalize_match(file_song) != want_song:
            continue
        score = 10
        if want_artist:
            fa = normalize_match(file_artist)
            if fa == want_artist:
                score += 5
            elif fa and (want_artist in fa or fa in want_artist):
                score += 3
        if score > best_score:
            best_score = score
            best = os.path.join(lyrics_dir, name)
    return best
