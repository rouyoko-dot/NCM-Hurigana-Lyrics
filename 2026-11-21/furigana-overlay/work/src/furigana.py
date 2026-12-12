# -*- coding: utf-8 -*-
"""
注音管线：日文歌词 → 「每个词 + 它的读音」的结构。

整体思路（对应需求文档 v2 的 3.2 节）：
1. 用 janome 分词（把一句话切成词），每个词自带读法（片假名）；
2. 只给"含汉字"的词自动注音；片假名按"片假名标注模式"可选标平假名/英文；
   数字、标点、图形默认不标，但用户右键可以单独指定读音；
3. 把词尾的"送假名"从注音范围里剥出去：食べる → 食(た)べる，而不是 食べる(たべる)；
4. 几个已知坑用规则补丁处理：数字+月/日/时（8月→がつ）、一人/二人（→ひとり/ふたり）。

为什么不用 AI：这一版要求离线、轻量、可预测。查词典 + 规则虽然会有错，
但错在哪一类是稳定的，后面可以用纠错库补（下一轮的事）。
"""

import re
from dataclasses import dataclass, field

from janome.tokenizer import Tokenizer

import japanese_variants
import reading_tables

# 汉字判定：CJK 统一表意文字 + 「々」（重复符号，例如 時々，按汉字处理）
KANJI_RE = re.compile(r"[\u4e00-\u9fff\u3005]")

# 假名判定（平假名 + 片假名 + 长音符「ー」）
KANA_RE = re.compile(r"[\u3040-\u309f\u30a0-\u30ff]")

# 平假名 / 片假名 / 拉丁字母分别判定（片假名模式与英文读音要用）
HIRAGANA_RE = re.compile(r"[\u3040-\u309f]")
KATAKANA_RE = re.compile(r"[\u30a0-\u30ff]")
# 真正的片假名字母（不含「・」这类中点符号）：判断"这是不是一个片假名词"
KATAKANA_LETTER_RE = re.compile(r"[\u30a1-\u30fa\u30fd-\u30fe]")
LATIN_RE = re.compile(r"[A-Za-z]")

# 纯数字 / 日期 / 符号行：可能一个假名都没有，但显然不是中文翻译。
# 例如「2026年11月25日」这种歌词，必须正常分词，用户才能右键给数字指定读音。
DATE_LIKE_RE = re.compile(
    r"^[\s0-9０-９\-ー―/／:：.．,，、。!?！？~〜…・"
    r"年月日時分秒週間]+$"
)

# 只在简体中文里出现、日语基本不用的字。
# 用来识别"这一行其实是中文翻译"，避免拿它去查日语读音。
SIMPLIFIED_ONLY = set(
    "这们么让说过还对见爱现实觉样东个时无书长门问间关听写认识该语词话请谢谁点电车马鸟鱼"
)


def _looks_non_japanese(text: str) -> bool:
    """判断一行是不是"非日语"（中文翻译行、名单行等），是就不注音。

    规则（宁可漏判，不要误判日语歌词）：
    - 有假名 → 一定是日语，注音；
    - 没汉字 → 本来就不会注音，交给后面处理；
    - 没假名但有汉字：
        长度 ≥ 6 个字符（日语句子几乎不可能整句没有假名），
        或含有简体中文专用字（这/们/种…）→ 判为中文。
    这样「大人」「漢字」「時々」这种短词仍然会正常注音。
    """
    if KANA_RE.search(text):
        return False
    if not KANJI_RE.search(text):
        return False
    # 纯数字 / 日期行（例如「2026年11月25日」）不是中文翻译，
    # 交给分词器正常切词，用户才有机会右键给数字指定读音。
    if DATE_LIKE_RE.match(text.strip()):
        return False
    if len(text.strip()) >= 6:
        return True
    return any(ch in SIMPLIFIED_ONLY for ch in text)

# 数字字符（全角半角都算），用来判断"数字 + 单位"这种组合
NUMBER_CHARS = set("0123456789０１２３４５６７８９一二三四五六七八九十百千万")

# 单位词在"数字后面"应该怎么读。janome 单独给"月"的读音是「つき」，
# 但在「8月」里必须读「がつ」，所以要在上下文里改。
UNIT_AFTER_NUMBER = {
    "月": "がつ",
    "日": "にち",
    "時": "じ",
    "分": "ふん",
    "秒": "びょう",
    "年": "ねん",
}

# 熟字训：两个词被分词器拆开了，但应该合成一个词、读一个音。
# 键是（前一个词面, 后一个词面），值是（合成后的词面, 读音）。
MERGE_PAIRS = {
    ("一", "人"): ("一人", "ひとり"),
    ("二", "人"): ("二人", "ふたり"),
}


@dataclass
class RubyPiece:
    """一小段显示单元。

    - base：原文文字（可能是汉字块，也可能是一个假名）
    - ruby：这段上面的注音；空字符串表示"这段不注音"
    - word / word_reading：这段属于哪个"整词"，以及整词的读音。
      为什么要带这两个字段：纠错时用户点的是一个"词"（比如「君」「走り出す」），
      而不是排版切开后的某一小段；菜单里也要显示整词的当前读音。
      假名/英文等不注音的分段，word 留空，表示"这里没有可改的读音"。
    """
    base: str
    ruby: str = ""
    word: str = ""
    word_reading: str = ""
    # 这个词在分词器里的词性（如 "助動詞,*,*,*"）。
    # 罗马音靠它决定"要不要和上一个词连写"（て/た 这类附属词不空格），
    # 排版和注音完全不用这个字段，留空也没影响。
    pos: str = ""
    # 注音字号比例：默认 1.0（跟普通注音一样大）。
    # 英文注音统一取 0.8（字母比假名窄而矮，缩小一点才不会顶到左右两边）。
    ruby_scale: float = 1.0
    # 这个词在本行是第几次出现（从 0 开始）。
    # 同一个词在一首歌里可能出现多次、读法还不一样，靠它区分"只改这一处"。
    word_occ: int = 0


@dataclass
class AnnotatedLine:
    """一行注音结果。"""
    text: str                                  # 原文
    pieces: list = field(default_factory=list)  # RubyPiece 列表
    error: str = ""                            # 出错时的说明（正常为空）
    is_translation: bool = False               # 是否是"中文翻译行"（有汉字但没假名）
    is_romaji: bool = False                    # 是否是"罗马音副行"（绘制时用小一号+译文色）
    line_index: int = -1                       # 在歌词文档里的行号（手动补读音定位用）


def kata2hira(text: str) -> str:
    """片假名转平假名。

    janome 给的是片假名（タベル），但歌词注音习惯用平假名（たべる）。
    片假名区的字符码比平假名大 0x60，所以直接减就行。
    """
    out = []
    for ch in text:
        code = ord(ch)
        if 0x30A1 <= code <= 0x30F6:   # ァ..ヶ
            out.append(chr(code - 0x60))
        else:
            out.append(ch)
    return "".join(out)


def normalize_display_reading(text: str):
    """把用户填的读音整理成"屏幕上该怎么显示" + 字号比例。

    规则（用户确认过的细节）：
    - 含片假名 → 转成平假名（歌词注音习惯用平假名）；
    - 含拉丁字母 → 统一小写，字号取 0.8；
    - 其余保持原样。

    返回 (显示值, 字号比例)，比如：
        "キミ"  → ("きみ", 1.0)
        "ONE"   → ("one", 0.8)
        "きみ"  → ("きみ", 1.0)
    """
    value = (text or "").strip()
    if not value:
        return "", 1.0
    if KATAKANA_RE.search(value):
        value = kata2hira(value)
    if LATIN_RE.search(value):
        return value.lower(), 0.8
    return value, 1.0


def _custom_kind(kind: str, text: str) -> str:
    """确定一条自定义读音属于哪种类型。

    优先用用户在修改窗口里选的类型；老数据没有类型时按内容猜：
    含假名 → 平假名；带连字符的拉丁字母（ru-ru 这种罗马音）→ 平假名；
    其它拉丁字母（rule / speed）→ 英文。
    旧测试版的 romaji 类型统一归入平假名。
    """
    kind = (kind or "").strip().lower()
    if kind == "romaji":
        return "hiragana"
    if kind in ("hiragana", "english"):
        return kind
    value = text or ""
    if KANA_RE.search(value):
        return "hiragana"
    if re.fullmatch(r"[a-z]+(?:-[a-z]+)+", value.lower()):
        return "hiragana"
    if LATIN_RE.search(value):
        return "english"
    return "hiragana"


def _align(surface: str, reading: str):
    """把「词面」和「读音」对齐，切成 [(汉字段, 该段读音), (假名, "")...]。

    这是送假名剥离的核心，用递归 + 记忆化（memo）实现：
    - 遇到假名字符：要求它和读音里对应位置一模一样，各消耗一个字符；
    - 遇到汉字：往后找下一个假名，用"它该出现的位置"反推这段汉字占多少读音。

    举例：走り出す / はしりだす
      「走」后面第一个假名是「り」，在读音里位于下标 2 → 「走」读「はし」
      「り」正好对上 → 「出」后面是「す」，读音下标 4 是「す」→ 「出」读「だ」
      结果：走(はし)り出(だ)す
    """
    n, m = len(surface), len(reading)
    memo = {}

    def rec(i, j):
        if i == n and j == m:
            return []
        if i >= n or j >= m:
            return None

        key = (i, j)
        if key in memo:
            return memo[key]

        ch = surface[i]

        # 情况一：当前是假名，必须逐字对上
        if not KANJI_RE.match(ch):
            if reading[j] == ch:
                sub = rec(i + 1, j + 1)
                if sub is not None:
                    memo[key] = [(ch, "")] + sub
                    return memo[key]
            memo[key] = None
            return None

        # 情况二：当前是汉字，先找它后面第一个假名
        next_kana = None
        for k in range(i + 1, n):
            if not KANJI_RE.match(surface[k]):
                next_kana = (k, surface[k])
                break

        if next_kana is None:
            # 后面全是汉字了，剩下的读音整段归它
            memo[key] = [(surface[i:], reading[j:])]
            return memo[key]

        next_index, next_char = next_kana
        # 试着让"下一个假名"落在读音的各个位置，找到能对上的那一个
        for k in range(1, m - j + 1):
            if j + k < m and reading[j + k] == next_char:
                sub = rec(next_index, j + k)
                if sub is not None:
                    memo[key] = [(surface[i:next_index], reading[j:j + k])] + sub
                    return memo[key]
            if j + k >= m:
                break

        memo[key] = None
        return None

    return rec(0, 0)


def _merge_fixed_words(pieces, overrides=None, occurrence_overrides=None):
    """把被分词器拆开的熟字训合回去（一人 → ひとり）。

    合出来的整词也要过一遍用户纠错表：用户改的正是「一人」这个整词，
    如果只在分词阶段查表，永远查不到（分词器给的是「一」「人」两段）。
    """
    overrides = overrides or {}
    occurrence_overrides = occurrence_overrides or {}
    merged = []
    is_new = []
    i = 0
    while i < len(pieces):
        if i + 1 < len(pieces):
            pair = (pieces[i].base, pieces[i + 1].base)
            if pair in MERGE_PAIRS:
                word, reading = MERGE_PAIRS[pair]
                # 用户可能给合成词填了假名/英文，统一整理成显示值 + 字号比例
                reading, scale = normalize_display_reading(
                    overrides.get(word, reading))
                # 合成后的整词就是纠错单位（用户点「一人」改读音，而不是点「一」）
                merged.append(RubyPiece(word, reading, word, reading,
                                        pos=getattr(pieces[i], "pos", ""),
                                        ruby_scale=scale))
                is_new.append(True)
                i += 2
                continue
        merged.append(pieces[i])
        is_new.append(False)
        i += 1

    # 普通词的 word_occ 在 annotate_line 里已经按整词编好号了，这里不能重编：
    # 一个多字词会拆成好几块（傀 / 儡），它们共用同一个出现序号。
    # 只有熟字训合成出来的新整词需要补一个序号，并且避开已有同名词。
    counts = {}
    for piece in merged:
        if piece.word:
            counts[piece.word] = max(
                counts.get(piece.word, 0), piece.word_occ + 1)
    for piece, new in zip(merged, is_new):
        if not new or not piece.word:
            continue
        occ = counts.get(piece.word, 0)
        counts[piece.word] = occ + 1
        piece.word_occ = occ
        # 合成词只有一个显示块，单处读音可以直接整块替换
        key = (piece.word, occ)
        if key in occurrence_overrides:
            reading, scale = normalize_display_reading(
                occurrence_overrides[key])
            piece.ruby = reading
            piece.word_reading = reading
            piece.ruby_scale = scale
    return merged


def _non_kanji_piece(surface: str, norm_surface: str, overrides: dict,
                     katakana_mode: str, pos: str,
                     override_kinds: dict | None = None) -> RubyPiece:
    """不含汉字的词怎么显示（假名 / 片假名 / 数字 / 标点 / 图形 / 英文）。

    优先级：
    1. 数字 / 标点 / 英文等非片假名 → 用户读音优先，不受片假名开关影响；
    2. 纯片假名 → 按"片假名标注模式"：
         off      → 不显示（自定义读音也隐藏）；
         hiragana → 标平假名（罗马音类型的自定义也在这里显示）；
         english  → 标英文；
       如果用户自定义读音的类型和当前模式一致，就显示自定义；
       类型不一致或没有自定义，就用自动注音。
    3. 数字 / 标点 / 图形 → 不自动标，但保留整词，右键可自定义读音；
    4. 英文单词 → 同样保留整词，右键可自定义读音（不自动标）；
    5. 平假名 / 空白 → 保持原样，不参与右键改读音。
    """
    override_kinds = override_kinds or {}
    # 先判断是不是纯片假名词：它的注音要受「片假名标注」开关控制
    # （数字、标点、英文单词不算，它们的手动读音不受这个开关影响）。
    is_katakana = bool(surface and KATAKANA_LETTER_RE.search(surface)
                       and not HIRAGANA_RE.search(surface))

    custom = overrides.get(surface) or overrides.get(norm_surface)
    custom_display = ""
    custom_scale = 1.0
    custom_kind = ""
    if custom:
        custom_display, custom_scale = normalize_display_reading(custom)
        raw_kind = (override_kinds.get(surface)
                    or override_kinds.get(norm_surface) or "")
        custom_kind = _custom_kind(raw_kind, custom_display)

    # 1) 非片假名：自定义读音永远优先，不受片假名开关影响
    if not is_katakana:
        if custom_display:
            return RubyPiece(surface, custom_display, surface, custom_display,
                             pos=pos, ruby_scale=custom_scale)
    else:
        # 2) 纯片假名：按模式显示，只有类型匹配的自定义才优先
        if katakana_mode == "off":
            # 选「无」：不画注音，但保留自定义读音供右键查看/删除
            return RubyPiece(surface, "", surface, custom_display, pos=pos)
        if katakana_mode == "hiragana":
            if custom_display and custom_kind == "hiragana":
                return RubyPiece(surface, custom_display, surface,
                                 custom_display, pos=pos,
                                 ruby_scale=custom_scale)
            reading = kata2hira(surface)
            return RubyPiece(surface, reading, surface,
                             custom_display or reading, pos=pos)
        if katakana_mode == "english":
            if custom_display and custom_kind == "english":
                return RubyPiece(surface, custom_display, surface,
                                 custom_display, pos=pos,
                                 ruby_scale=custom_scale)
            reading = reading_tables.english_for(surface)
            if reading:
                # 英文注音统一小写、字号 0.8
                return RubyPiece(surface, reading, surface,
                                 custom_display or reading, pos=pos,
                                 ruby_scale=0.8)
            return RubyPiece(surface, "", surface, custom_display, pos=pos)
        # 未知模式：当作关处理
        return RubyPiece(surface, "", surface, custom_display, pos=pos)

    # 3) 数字 / 标点 / 图形：保留整词供右键自定义（按文字生效）
    if (surface.strip() and not HIRAGANA_RE.search(surface)
            and not LATIN_RE.search(surface)):
        return RubyPiece(surface, "", surface, "", pos=pos)

    # 4) 英文单词：和数字/标点一样保留整词，用户右键可以自己填读音
    #    （英文本来没有自动注音，但需要标注时应该能标，规则保持一致）
    if surface.strip() and LATIN_RE.search(surface):
        return RubyPiece(surface, "", surface, "", pos=pos)

    # 5) 平假名 / 空白：没有可改的读音，保持原样
    return RubyPiece(surface, "", pos=pos)


def _apply_unit_patch(tokens, index: int, reading: str) -> str:
    """数字后面的单位词改读音（8月 → がつ）。

    只看前一个词是不是数字。这样「月がきれい」里的「月」不会被误改。
    """
    surface = tokens[index].surface
    if surface not in UNIT_AFTER_NUMBER:
        return reading
    if index == 0:
        return reading
    prev = tokens[index - 1].surface
    if prev and all(ch in NUMBER_CHARS for ch in prev):
        return UNIT_AFTER_NUMBER[surface]
    return reading


class FuriganaEngine:
    """注音引擎。持有一个分词器（初始化一次即可，别每次都建，会比较慢）。"""

    def __init__(self):
        self._tokenizer = Tokenizer()
        # 同一首歌的字形还原汇总只打一次日志，避免每次重算都刷屏
        self._norm_logged = set()

    def annotate_line(self, text: str, overrides=None,
                      is_translation=None, changes_out=None,
                      katakana_mode: str = "off",
                      override_kinds: dict | None = None,
                      occurrence_overrides: dict | None = None,
                      occurrence_kinds: dict | None = None) -> AnnotatedLine:
        """给一行歌词做注音。

        is_translation：加载歌词时已经明确标好的"这是翻译行"（True/False）；
        传 None 表示没有标记，退回下面的启发式判断（兼容手动粘贴的纯文本）。

        overrides：用户纠错表 {词: 读音}（已按「本曲 > 全局」合并好）。
        这里不用关心它来自哪个范围，只做一件事：词典给的读音算完后，
        如果这个词在表里，就用用户的读音覆盖掉。
        查不到时自然还是词典读音，所以最终优先级是「本曲 > 全局 > 词典」。

        katakana_mode：片假名标注模式 off/hiragana/english。
        override_kinds：{词: 读音类型}，用来判断自定义读音该在哪个模式显示。
        occurrence_overrides：{(词, 本行出现序号): 读音}，只对这一行生效；
        比 overrides 更具体，命中时优先于本曲/全局读音。
        occurrence_kinds：{(词, 本行出现序号): 类型}，配合上面使用。
        """
        if not text.strip():
            return AnnotatedLine(text, [], "")

        # 已经明确标成翻译行 → 整行原样显示，一个字都不注音。
        # 这是修 bug 的关键：短句（「所以」「右 左」）靠启发式会漏判，
        # 一旦漏判就会被日语词典注上一堆错读音。
        if is_translation:
            return AnnotatedLine(text, [RubyPiece(text, "")], "",
                                 is_translation=True)

        # 只有"完全没标记"（None）时才退回"看着像不像中文"的判断。
        # 注意：False 是解析阶段明确判定过的"这是原文"，不能再来猜一次。
        # 以前 False 也会走启发式，导致「Weekend 愛？」这类没有假名、
        # 但含汉字/英文/标点的日文行被误判成译文，整句从原文行序里消失。
        if is_translation is None and _looks_non_japanese(text):
            # 有汉字才当成"翻译行"，纯英文行不算（否则会被中译开关误伤）
            return AnnotatedLine(
                text, [RubyPiece(text, "")], "",
                is_translation=bool(KANJI_RE.search(text)),
            )

        # 查读音前先做一层"字形还原"：响→響、结→結、學→学…
        # 只换分词/查词典用的副本，屏幕上仍然画原字（pieces 的 base 来自 text）。
        norm_text, changes = japanese_variants.normalize_text(text)
        if changes_out is not None and changes:
            changes_out.extend(changes)

        try:
            tokens = list(self._tokenizer.tokenize(norm_text))
        except Exception as exc:
            # 分词失败不能让整个界面挂掉：返回原文，标一个错误
            return AnnotatedLine(text, [RubyPiece(text, "")], f"分词失败: {exc}")

        overrides = overrides or {}
        override_kinds = override_kinds or {}
        occurrence_overrides = occurrence_overrides or {}
        occurrence_kinds = occurrence_kinds or {}
        # 记录每个词在本行已经出现过几次，用来给"同一个词的第几处"编号
        word_counts = {}
        pieces = []
        cursor = 0
        for idx, token in enumerate(tokens):
            norm_surface = token.surface
            # 分词用的是规范化后的文本，但显示必须用原字；
            # 因为对照表严格一字换一字，按长度切回原文即可，位置不会错。
            surface = text[cursor:cursor + len(norm_surface)]
            if len(surface) != len(norm_surface):
                surface = norm_surface
            cursor += len(norm_surface)
            reading = token.reading or "*"
            pos = token.part_of_speech

            # 不含汉字 → 假名/片假名/数字/标点/图形，走专门的分支
            # （可能显示用户读音、片假名模式注音，或只是保留整词供右键）
            if not KANJI_RE.search(norm_surface):
                piece = _non_kanji_piece(
                    surface, norm_surface, overrides, katakana_mode, pos,
                    override_kinds)
                # 这一块如果是可纠错的词，再检查有没有"只改这一处"的读音
                if piece.word:
                    occ = word_counts.get(piece.word, 0)
                    okey = (piece.word, occ)
                    if okey in occurrence_overrides:
                        local_overrides = dict(overrides)
                        local_overrides[surface] = occurrence_overrides[okey]
                        local_overrides[norm_surface] = occurrence_overrides[okey]
                        local_kinds = dict(override_kinds)
                        occ_kind = occurrence_kinds.get(okey)
                        if occ_kind:
                            local_kinds[surface] = occ_kind
                            local_kinds[norm_surface] = occ_kind
                        piece = _non_kanji_piece(
                            surface, norm_surface, local_overrides,
                            katakana_mode, pos, local_kinds)
                    piece.word_occ = occ
                    word_counts[piece.word] = occ + 1
                pieces.append(piece)
                continue

            # 词典里查不到读音 → 不猜，原样显示
            if reading == "*":
                pieces.append(RubyPiece(surface, "", pos=pos))
                continue

            hira = kata2hira(reading)
            hira = _apply_unit_patch(tokens, idx, hira)

            # ---- 用户纠错：优先级高于词典和"数字+单位"补丁 ----
            # 原字和还原字都查一次：老纠错库按屏幕上看到的「响」存，
            # 新逻辑也能接受按「響」存的条目。
            # 用户可能填假名、片假名或英文，统一整理成显示值 + 字号比例。
            # 先看"只改这一处"的读音，它比本曲/全局更具体，命中就优先用。
            occ = word_counts.get(surface, 0)
            custom = occurrence_overrides.get((surface, occ))
            if not custom:
                custom = overrides.get(surface) or overrides.get(norm_surface)
            custom_scale = 1.0
            if custom:
                hira, custom_scale = normalize_display_reading(custom)

            segments = _align(norm_surface, hira)
            if segments is None:
                # 对不齐（极少见，通常是特殊写法/用户填了英文）→ 整词注音，保证不丢读音
                pieces.append(RubyPiece(surface, hira, surface, hira, pos=pos,
                                        ruby_scale=custom_scale, word_occ=occ))
                word_counts[surface] = occ + 1
                continue

            # 同一个词的几段共用 word / word_reading，右键点任意一段都能定位到整词
            seg_cursor = 0
            for norm_base, ruby in segments:
                base = surface[seg_cursor:seg_cursor + len(norm_base)]
                if len(base) != len(norm_base):
                    base = norm_base
                seg_cursor += len(norm_base)
                pieces.append(RubyPiece(base, ruby, surface, hira, pos=pos,
                                        ruby_scale=custom_scale, word_occ=occ))
            word_counts[surface] = occ + 1

        return AnnotatedLine(
            text,
            _merge_fixed_words(pieces, overrides, occurrence_overrides), "")

    def annotate_lines(self, texts, overrides=None, flags=None,
                       log_key=None, log_label="",
                       katakana_mode: str = "off",
                       override_kinds: dict | None = None,
                       occurrence_overrides_list=None,
                       occurrence_kinds_list=None) -> list:
        """批量注音（加载歌词时一次做完，避免每帧都算）。

        flags：逐行的"翻译行"标记（来自 lyrics.LyricLine.is_translation）。
        传了就一直沿用，保证"加载 → 过滤 → 绘制"看到的是同一个标记。
        log_key 相同（同一首歌）时只打一次字形还原汇总，避免刷屏。
        katakana_mode：片假名标注模式，逐行原样传给 annotate_line。
        override_kinds：{词: 读音类型}，逐行原样传给 annotate_line。
        occurrence_overrides_list / occurrence_kinds_list：与 texts 一一对应的
        逐行"单处读音"表，用于"同一个词不同位置读法不同"的纠错。
        """
        overrides = overrides or {}
        override_kinds = override_kinds or {}
        if flags is None:
            # None = 不知道原文/译文，交给 annotate_line 的启发式判断；
            # 不能填 False，False 表示"明确是原文"，会跳过启发式。
            flags = [None] * len(texts)

        result = []
        changed_lines = []
        for index, (text, is_translation) in enumerate(zip(texts, flags)):
            changes = []
            occ_over = (occurrence_overrides_list[index]
                        if occurrence_overrides_list else None)
            occ_kinds = (occurrence_kinds_list[index]
                         if occurrence_kinds_list else None)
            result.append(self.annotate_line(
                text, overrides, is_translation=is_translation,
                changes_out=changes, katakana_mode=katakana_mode,
                override_kinds=override_kinds,
                occurrence_overrides=occ_over,
                occurrence_kinds=occ_kinds))
            if changes:
                changed_lines.append((index + 1, changes))
        self._log_variants(log_key, log_label, changed_lines)
        return result

    def _log_variants(self, log_key, log_label, changed_lines):
        """同一首歌只输出一条字形还原汇总。"""
        if not changed_lines or not log_key:
            return
        if log_key in self._norm_logged:
            return
        self._norm_logged.add(log_key)

        total = sum(len(changes) for _line, changes in changed_lines)
        parts = []
        for line_no, changes in changed_lines[:20]:
            # 同一行重复出现的字只显示一次，例如「结→結」
            seen = []
            for src, dst in changes:
                item = f"{src}→{dst}"
                if item not in seen:
                    seen.append(item)
            parts.append(f"行{line_no} " + "、".join(seen))
        more = ""
        if len(changed_lines) > 20:
            more = f"；…共 {len(changed_lines)} 行"
        print(
            f"[字形] {log_label or log_key} 还原 {total} 处："
            + "；".join(parts) + more,
            flush=True,
        )


def apply_manual_readings(line: AnnotatedLine, manual: dict) -> AnnotatedLine:
    """把用户手动补的读音应用到一行上。

    manual: {(汉字, 出现序号): 读音}，由 pronunciation.PronStore.manual_for 给出。
    优先级高于自动结果：即使这个字现在被字形还原后自动查到了读音，
    只要用户手动补过，就以手动读音为准。
    同一行同一个汉字出现多次时，靠出现序号区分，不会把两处一起改掉。
    """
    if not manual or line.is_romaji:
        return line
    text = line.text or ""
    pieces = []
    pos = 0
    for piece in line.pieces:
        base = piece.base or ""
        if not KANJI_RE.search(base):
            pieces.append(piece)
            pos += len(base)
            continue

        # 先看这一段里有没有需要补的汉字
        matches = []
        for offset, ch in enumerate(base):
            if not KANJI_RE.match(ch):
                matches.append((ch, ""))
                continue
            occ = text.count(ch, 0, pos + offset + 1) - 1
            matches.append((ch, manual.get((ch, occ), "")))

        if not any(reading for _ch, reading in matches):
            pieces.append(piece)
            pos += len(base)
            continue

        # 有手动读音：拆成单字，命中的字用手动读音。
        # 已经自动注音的多字片段无法按字拆开原读音，其它字就不再重复标注，
        # 保证"手动结果优先"且不会张冠李戴。
        for ch, reading in matches:
            pieces.append(RubyPiece(
                ch, reading,
                word="" if reading else piece.word,
                word_reading="" if reading else piece.word_reading,
                pos=piece.pos,
                # 保留"这个词在本行第几次出现"，右键才能继续定位到这一处
                word_occ=piece.word_occ,
            ))
        pos += len(base)
    line.pieces = pieces
    return line


def serialize_pieces(pieces) -> str:
    """把注音结果压成一行字，方便肉眼比对和自动校验。

    规则：有注音的写成「汉字(读音)」，没注音的原样输出。
    例：食(た)べる
    """
    parts = []
    for piece in pieces:
        if piece.ruby:
            parts.append(f"{piece.base}({piece.ruby})")
        else:
            parts.append(piece.base)
    return "".join(parts)
