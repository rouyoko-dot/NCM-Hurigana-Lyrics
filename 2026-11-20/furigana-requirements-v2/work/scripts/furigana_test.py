# -*- coding: utf-8 -*-
"""
探底实验 4：用 janome（纯 Python 的日语分词器）对三首日文歌词做分词 + 取读音，
并按"分词单位注音 + 剥离送假名"的规则生成 ruby 片段，供人工核对准确率。

只做本地计算，不联网。
"""
import re
from janome.tokenizer import Tokenizer

# 三首歌词的短片段（仅用于测试读音准确率）
SONGS = {
    "secret base～君がくれたもの～": [
        "君と夏の終わり 将来の夢 大きな希望 忘れない",
        "10年後の8月 また出会えるのを 信じて",
        "最高の思い出を ありがとう 大好きだった",
    ],
    "残酷な天使のテーゼ": [
        "残酷な天使のように 少年よ 神話になれ",
        "蒼い風がいま 胸のドアを叩いても",
        "私は何も知らない まだ何も知らない",
    ],
    "打上花火": [
        "パッと光って咲いた 花火を見ていた",
        "きっとまだ 終わらない夏が",
        "曖昧なハートを 溶かして繋いだ",
    ],
}

KANJI = re.compile(r"[\u4e00-\u9fff\u3005]")

def kata2hira(s: str) -> str:
    """片假名转平假名（读音统一用平假名展示）"""
    out = []
    for ch in s:
        o = ord(ch)
        if 0x30A1 <= o <= 0x30F6:
            out.append(chr(o - 0x60))
        else:
            out.append(ch)
    return "".join(out)

def align(surface: str, reading: str):
    """
    把「词面」和「读音」对齐，切成 (汉字段, 假名段) 列表。
    规则：假名字符必须和读音里对应位置一模一样；连续的汉字整体消费一段读音。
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
        if not KANJI.match(ch):
            # 假名字符：必须逐字对上
            if reading[j] == ch:
                sub = rec(i + 1, j + 1)
                if sub is not None:
                    memo[key] = [("", ch)] + sub
                    return memo[key]
            memo[key] = None
            return None

        # 汉字：找下一个假名字符，用它的位置来定这一段读音的长度
        nxt = None
        for k in range(i + 1, n):
            if not KANJI.match(surface[k]):
                nxt = (k, surface[k])
                break

        if nxt is None:
            # 后面没有假名了，剩下的读音全归这段汉字
            memo[key] = [(surface[i:], reading[j:])]
            return memo[key]

        nk, nch = nxt
        for k in range(1, m - j + 1):
            if j + k < m and reading[j + k] == nch:
                sub = rec(nk, j + k)
                if sub is not None:
                    memo[key] = [(surface[i:nk], reading[j:j + k])] + sub
                    return memo[key]
            if j + k == m:
                break
        memo[key] = None
        return None

    return rec(0, 0) or [(surface, reading)]

def ruby_string(surface, reading, segments):
    """生成 漢字(かんじ) 形式；假名部分原样保留"""
    parts = []
    for base, rub in segments:
        if base:
            parts.append(f"{base}({rub})" if rub else base)
        else:
            parts.append(rub)
    return "".join(parts)

tk = Tokenizer()
stats = {"tokens": 0, "kanji_tokens": 0, "unknown": 0, "kana_only": 0}

for title, lines in SONGS.items():
    print("=" * 70)
    print("♪", title)
    print("=" * 70)
    for line in lines:
        print("原文:", line)
        out = []
        for t in tk.tokenize(line):
            stats["tokens"] += 1
            surf = t.surface
            pos = t.part_of_speech.split(",")[0]
            reading = t.reading if t.reading != "*" else ""
            if not KANJI.search(surf):
                stats["kana_only"] += 1
                out.append(surf)
                continue
            stats["kanji_tokens"] += 1
            if not reading:
                stats["unknown"] += 1
                print(f"  [!] 无读音: {surf} ({pos})")
                out.append(surf)
                continue
            hira = kata2hira(reading)
            segs = align(surf, hira)
            rb = ruby_string(surf, hira, segs)
            print(f"  {surf:<8} {pos:<4} 读音={hira:<12} ruby={rb}")
            out.append(rb)
        print("注音版:", "".join(out))
        print()

print("=" * 70)
print("统计:", stats)

# 单独测一批"多音字/当て字/混排"的典型词，看默认读音是否会错
STRESS = ["明日", "空", "一人", "永遠", "運命", "日々", "大人", "今日", "今", "何",
          "大好き", "10年後", "ハート", "I love you", "1000年", "繋いだ", "咲いた", "叩いて",
          "神話", "天使", "残酷", "曖昧", "花火", "光って", "溶かして"]
print("\n=== 压力测试词 ===")
for w in STRESS:
    toks = tk.tokenize(w)
    pieces = []
    for t in toks:
        r = kata2hira(t.reading) if t.reading != "*" else "?"
        pieces.append(f"{t.surface}[{t.part_of_speech.split(',')[0]}:{r}]")
    print(f"{w:<12} -> " + " ".join(pieces))
