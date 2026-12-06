# -*- coding: utf-8 -*-
"""
13 条注音样例校验。

这 13 条来自需求文档 v2 的 3.2.2「注音单位规范」样例对照表，
是注音模块的验收用例：全过才算这一块做完。

两种用法：
1. 命令行：python samples.py   （会打印表格，全过返回 0，有失败返回 1）
2. 调试面板：点「运行 13 条样例校验」按钮（用的是同一个函数）
"""

import sys
import unicodedata
from dataclasses import dataclass

from furigana import FuriganaEngine, serialize_pieces


@dataclass
class SampleCase:
    source: str        # 输入原文
    expected: str      # 期望的注音结果（有注音写成 汉字(读音)）
    note: str = ""     # 备注（比如"依赖规则补丁"）


# 这 13 条顺序与需求文档保持一致
CASES = [
    SampleCase("食べる", "食(た)べる", "送假名不注音"),
    SampleCase("終わり", "終(お)わり", "送假名不注音"),
    SampleCase("忘れない", "忘(わす)れない", "只盖汉字部分"),
    SampleCase("大人", "大人(おとな)", "熟字训整词注音，不按字拆"),
    SampleCase("漢字", "漢字(かんじ)", "连续汉字共用一段注音"),
    SampleCase("走り出す", "走(はし)り出(だ)す", "中间夹假名时按假名切开"),
    SampleCase("思い出", "思(おも)い出(で)", "同上"),
    SampleCase("時々", "時々(ときどき)", "「々」并入前一个汉字"),
    SampleCase("カタカナ", "カタカナ", "片假名词不注音"),
    SampleCase("ハート", "ハート", "片假名词不注音"),
    SampleCase("ー", "ー", "长音符不注音"),
    SampleCase("I love you", "I love you", "拉丁字母不注音"),
    SampleCase("10年後の8月", "10年(ねん)後(ご)の8月(がつ)", "数字+单位：靠规则补丁达成"),
]


def run_all(engine: FuriganaEngine = None):
    """跑全部样例，返回 [(用例, 实际结果, 是否通过), ...]。"""
    engine = engine or FuriganaEngine()
    results = []
    for case in CASES:
        line = engine.annotate_line(case.source)
        actual = serialize_pieces(line.pieces)
        results.append((case, actual, actual == case.expected))
    return results


def _display_width(text: str) -> int:
    """算一段文字"占几个格子"。

    为什么要自己算：日文/中文是全角字符，占 2 格，而 Python 的 ljust 按"字符数"补齐，
    混排时表格会错位（这也是中文命令行表格常见的坑）。
    """
    width = 0
    for ch in text:
        # W=宽（汉字/假名） F=全角 S=宽符号，都按 2 格算
        width += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return width


def _pad(text: str, width: int) -> str:
    """按显示宽度右补空格，保证列对齐。"""
    return text + " " * max(0, width - _display_width(text))


def format_report(results) -> str:
    """把结果排成一张对齐的表，方便一眼看出哪条没过。"""
    lines = []
    passed = sum(1 for _, _, ok in results if ok)
    lines.append(f"13 条样例校验：通过 {passed}/{len(results)}")
    lines.append("")

    # 各列宽度（按显示格子数，不是字符数）
    w_no, w_src, w_exp, w_act = 3, 16, 32, 32
    lines.append(
        _pad("#", w_no) + _pad("原文", w_src) + _pad("期望", w_exp) + _pad("实际", w_act) + "结果"
    )
    lines.append("-" * (w_no + w_src + w_exp + w_act + 4))
    for i, (case, actual, ok) in enumerate(results, start=1):
        mark = "√" if ok else "×"  # 失败用醒目的叉；√ 比 ✔ 更常见（字体都有，不会触发回退）
        lines.append(
            _pad(str(i), w_no) + _pad(case.source, w_src)
            + _pad(case.expected, w_exp) + _pad(actual, w_act) + mark
        )
        if not ok:
            lines.append(f"   └ 规则说明：{case.note}")
    lines.append("-" * (w_no + w_src + w_exp + w_act + 4))
    lines.append("图例：√ = 通过，× = 未通过")
    return "\n".join(lines)


def main() -> int:
    results = run_all()
    print(format_report(results))
    return 0 if all(ok for _, _, ok in results) else 1


if __name__ == "__main__":
    sys.exit(main())
