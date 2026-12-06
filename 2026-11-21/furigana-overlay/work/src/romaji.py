# -*- coding: utf-8 -*-
"""
日语罗马音转写（平文式 Hepburn）。

为什么自己转：
- 网易云的 romalrc 读音可能和我们注音用的读音不一致；
- 统一用"本程序已经算好的假名读音"转写，用户改了某个词的读音，
  罗马音会跟着一起变，不会出现上下两套读音打架。

长音规则（用户确认）：全部写成字母，不用 ō / ū：
    コーヒー → koohii、東京 → toukyou、おおきい → ookii
    长音符「ー」重复前一个音节的元音。

「ん」一律写 n（不在 b/p/m 前改成 m），这是"改良平文式"的常见写法，
也和我们显示的假名读音一一对应，用户更容易对照。
"""

import re

# 汉字 / 假名识别
KANJI_RE = re.compile(r"[\u4e00-\u9fff]")
KANA_RE = re.compile(r"[\u3041-\u3096\u30a1-\u30fa]")

# 五十音（平假名）→ 罗马音
BASIC = {
    "あ": "a", "い": "i", "う": "u", "え": "e", "お": "o",
    "か": "ka", "き": "ki", "く": "ku", "け": "ke", "こ": "ko",
    "が": "ga", "ぎ": "gi", "ぐ": "gu", "げ": "ge", "ご": "go",
    "さ": "sa", "し": "shi", "す": "su", "せ": "se", "そ": "so",
    "ざ": "za", "じ": "ji", "ず": "zu", "ぜ": "ze", "ぞ": "zo",
    "た": "ta", "ち": "chi", "つ": "tsu", "て": "te", "と": "to",
    "だ": "da", "ぢ": "ji", "づ": "zu", "で": "de", "ど": "do",
    "な": "na", "に": "ni", "ぬ": "nu", "ね": "ne", "の": "no",
    "は": "ha", "ひ": "hi", "ふ": "fu", "へ": "he", "ほ": "ho",
    "ば": "ba", "び": "bi", "ぶ": "bu", "べ": "be", "ぼ": "bo",
    "ぱ": "pa", "ぴ": "pi", "ぷ": "pu", "ぺ": "pe", "ぽ": "po",
    "ま": "ma", "み": "mi", "む": "mu", "め": "me", "も": "mo",
    "や": "ya", "ゆ": "yu", "よ": "yo",
    "ら": "ra", "り": "ri", "る": "ru", "れ": "re", "ろ": "ro",
    "わ": "wa", "ゐ": "i", "ゑ": "e", "を": "o", "ん": "n",
    "ゔ": "vu",
    "ぁ": "a", "ぃ": "i", "ぅ": "u", "ぇ": "e", "ぉ": "o",
    "ゃ": "ya", "ゅ": "yu", "ょ": "yo", "ゎ": "wa",
}

# 拗音 / 外来音（两个假名合成一个音节）
COMBOS = {
    "きゃ": "kya", "きゅ": "kyu", "きょ": "kyo",
    "しゃ": "sha", "しゅ": "shu", "しょ": "sho",
    "ちゃ": "cha", "ちゅ": "chu", "ちょ": "cho",
    "にゃ": "nya", "にゅ": "nyu", "にょ": "nyo",
    "ひゃ": "hya", "ひゅ": "hyu", "ひょ": "hyo",
    "みゃ": "mya", "みゅ": "myu", "みょ": "myo",
    "りゃ": "rya", "りゅ": "ryu", "りょ": "ryo",
    "ぎゃ": "gya", "ぎゅ": "gyu", "ぎょ": "gyo",
    "じゃ": "ja", "じゅ": "ju", "じょ": "jo",
    "びゃ": "bya", "びゅ": "byu", "びょ": "byo",
    "ぴゃ": "pya", "ぴゅ": "pyu", "ぴょ": "pyo",
    "ふぁ": "fa", "ふぃ": "fi", "ふぇ": "fe", "ふぉ": "fo",
    "ゔぁ": "va", "ゔぃ": "vi", "ゔぇ": "ve", "ゔぉ": "vo",
    "てぃ": "ti", "でぃ": "di",
}

VOWELS = "aiueo"


def _to_hiragana(text: str) -> str:
    """片假名转平假名（ー 等符号保持原样）。"""
    out = []
    for ch in text:
        code = ord(ch)
        if 0x30A1 <= code <= 0x30F6:
            out.append(chr(code - 0x60))
        else:
            out.append(ch)
    return "".join(out)


def _last_vowel(romaji: str) -> str:
    for ch in reversed(romaji.lower()):
        if ch in VOWELS:
            return ch
    return ""


class _Converter:
    """带状态的转写器：长音和促音要跨音节处理，所以不能逐字独立转换。"""

    def __init__(self):
        self.last_vowel = ""
        self.pending_sokuon = False

    def convert(self, text: str) -> str:
        hira = _to_hiragana(text)
        out = []
        i = 0
        while i < len(hira):
            ch = hira[i]

            # 促音：记住，等下一个辅音来了再双写
            if ch == "っ":
                self.pending_sokuon = True
                i += 1
                continue

            # 长音符：重复前一个音节的元音
            if ch == "ー":
                if self.last_vowel:
                    out.append(self.last_vowel)
                i += 1
                continue

            two = hira[i:i + 2]
            if len(two) == 2 and two in COMBOS:
                romaji = COMBOS[two]
                i += 2
            elif ch in BASIC:
                romaji = BASIC[ch]
                i += 1
            else:
                # 英文、数字、标点等原样保留；它们不参与长音/促音状态
                out.append(ch)
                if ch.isalnum():
                    self.last_vowel = _last_vowel(ch)
                else:
                    self.last_vowel = ""
                i += 1
                continue

            if self.pending_sokuon:
                first = romaji[0]
                if first not in VOWELS:
                    # ち 开头的促音按 Hepburn 写成 tch（ちょっと → chotto）
                    if romaji.startswith("ch"):
                        out.append("t")
                    out.append(first)
                self.pending_sokuon = False

            out.append(romaji)
            self.last_vowel = _last_vowel(romaji)

        return "".join(out)


def kana_to_romaji(text: str) -> str:
    """假名/混合文本 → 罗马音（纯英文符号原样保留）。"""
    return _Converter().convert(text)


# 哪些词性应该"贴在上一个词后面写"，而不是用空格隔开。
# 例：なっ(動詞) + て(助詞,接続助詞) → natte；食べ + た(助動詞) → tabeta。
# 格助詞（の / に / を）仍然单独成词，写成 "kono sekai no katasumi" 更自然。
JOIN_POS_PREFIXES = (
    "助動詞",
    "記号",
    "助詞,接続助詞",
    "動詞,非自立",
)
# 「名詞,接尾」一般跟着前一个词（さん / たち），但「そう」这种助動詞语干的接尾要单独成词
JOIN_POS_EXACT = ("名詞,接尾,助動詞語幹",)


def _should_join(pos: str) -> bool:
    """按词性判断这个词要不要和上一个词连写。"""
    if not pos:
        return False
    if pos.startswith(JOIN_POS_EXACT):
        return False
    if pos.startswith("名詞,接尾"):
        return True
    return pos.startswith(JOIN_POS_PREFIXES)


def _tokens(line):
    """把注音结果切成"罗马音单词"，返回 [{'source', 'orig', 'join'}, ...]。

    - 同一个整词（word 相同）的多段先合并；
    - 没有 word 的假名/标点，按分词器给出的每一段算一个词；
    - join=True 表示这个词要和上一个词直接相连（て / た / 标点等）。
    """
    tokens = []
    current = None
    prev_pos = ""
    prev_orig = ""
    for piece in getattr(line, "pieces", []) or []:
        base = piece.base or ""
        # 有汉字用注音；假名/英文用原文本身
        source = piece.ruby if (piece.ruby and KANJI_RE.search(base)) else base
        key = piece.word or None
        pos = getattr(piece, "pos", "")

        # 同一个整词的连续分段：拼回一个 token
        if key and current is not None and current["key"] == key:
            current["source"] += source
            current["orig"] += base
            continue

        join = _should_join(pos)
        # 以促音/拗音/长音符开头的段一律贴住上一个词：
        # 「し + って」→ shitatte、「ふ + ぁんたじー」→ fantajii
        if source.startswith(("っ", "ゃ", "ゅ", "ょ", "ぁ", "ぃ", "ぅ", "ぇ", "ぉ", "ー")):
            join = True
        # 前一段以促音结尾（歌っ + て）也要连写，让促音双写落在同一个词里
        if prev_orig.endswith("っ"):
            join = True
        # 连续的"纯假名名词"合成一个词：せん + ぱい → senpai
        # （分词器常把片假名/假名复合词硬切开，不加这条会出现 sen pai）
        if (pos.startswith("名詞") and not pos.startswith("名詞,非自立")
                and prev_pos.startswith("名詞")
                and not prev_pos.startswith("名詞,非自立")
                and not KANJI_RE.search(base)
                and not KANJI_RE.search(prev_orig)):
            join = True

        if current is not None:
            tokens.append(current)
        current = {
            "key": key,
            "source": source,
            "orig": base,
            "join": join,
        }
        prev_pos = pos
        prev_orig = base
    if current is not None:
        tokens.append(current)
    return tokens


def line_to_romaji(line) -> str:
    """把一行注音结果转成罗马音。

    - 纯英文 / 纯符号行：直接返回原文（不做任何转换）；
    - 词与词之间用空格分隔，助词/助动词按词性贴写（natte / tabeta）；
    - 标点保留原样，并且紧贴前一个词，不额外加空格；
    - 行内英文单词原样保留。

    先按 join 把相邻小段合并成"词"，再整词转写：
    这样「ふ + ぁんたじー」这种被分词器切开的拗音组合也能合成 fantajii。
    """
    if line is None:
        return ""
    text = (getattr(line, "text", "") or "").strip()
    if not text:
        return ""

    # 整行没有假名也没有汉字 → 纯英文/符号，原样显示
    if not KANA_RE.search(text) and not KANJI_RE.search(text):
        return text

    # ---- 第一步：按 join 合并成词，并记下"前面要不要空格" ----
    groups = []
    force_space = False
    for token in _tokens(line):
        orig = token["orig"]
        if not orig:
            continue
        if orig.isspace():
            force_space = True
            continue
        if groups and token["join"]:
            groups[-1]["source"] += token["source"]
            groups[-1]["orig"] += orig
        else:
            groups.append({
                "source": token["source"],
                "orig": orig,
                "space": bool(groups) or force_space,
                "forced": force_space,      # 原文里本来就有的空格
            })
            force_space = False

    # ---- 第二步：逐个"词"转写，按需加空格 ----
    converter = _Converter()
    out = []
    prev_is_word = False
    for group in groups:
        romaji = converter.convert(group["source"])
        if not romaji:
            continue
        is_punct = not any(ch.isalnum() for ch in romaji)
        if is_punct:
            # 标点直接贴在前一个词后面
            out.append(romaji)
            prev_is_word = False
        else:
            if out and out[-1] != " " and group["space"] and (prev_is_word or group["forced"]):
                out.append(" ")
            out.append(romaji)
            # 句末标点后不再额外加空格（「katasumi、maruku」而不是「katasumi、 maruku」）；
            # 原文本身就带空格的英文仍然保留空格（见上面的 forced）。
            prev_is_word = romaji[-1].isalnum()

    return re.sub(r"\s+", " ", "".join(out)).strip()
