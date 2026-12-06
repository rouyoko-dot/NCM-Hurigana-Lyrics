# -*- coding: utf-8 -*-
"""
探底实验 4（补充）：再取 3 组更难的歌词片段 + 数字单位组合，
把样本凑到 50 个含汉字的词以上，并单独验证 8月/10年/二人 这类高频坑。
"""
import re
from janome.tokenizer import Tokenizer

KANJI = re.compile(r"[\u4e00-\u9fff\u3005]")

def kata2hira(s: str) -> str:
    out = []
    for ch in s:
        o = ord(ch)
        out.append(chr(o - 0x60) if 0x30A1 <= o <= 0x30F6 else ch)
    return "".join(out)

LINES = [
    ("夜に駆ける", "沈むように溶けてゆくように 二人だけの空が広がる夜に"),
    ("Lemon", "夢ならばどれほどよかったでしょう 未だにあなたのことを夢にみる"),
    ("千本桜", "千本桜 夜ニ紛レ 君ノ声モ届カナイヨ"),
]

tk = Tokenizer()
for title, line in LINES:
    print("♪", title)
    print("原文:", line)
    for t in tk.tokenize(line):
        if KANJI.search(t.surface):
            r = kata2hira(t.reading) if t.reading != "*" else "(无)"
            print(f"   {t.surface:<8} {t.part_of_speech.split(',')[0]:<4} {r}")
    print()

print("=== 数字+单位 / 高频坑 单独验证 ===")
CASES = ["8月", "3月", "10年後", "二人", "一人", "一昨日", "今日", "明日", "昨日",
         "何日", "日本", "一日中", "大人", "大人しい", "空", "空く", "心中"]
for c in CASES:
    toks = tk.tokenize(c)
    got = " + ".join(f"{t.surface}({kata2hira(t.reading) if t.reading!='*' else '?'})" for t in toks)
    print(f"{c:<8} -> {got}")
