# -*- coding: utf-8 -*-
"""
内置读音表：常用多音字候选 + 外来语英文对照。

为什么单独一个模块：
- 这两份表是"程序资源"（只读），和用户改出来的纠错库分开存，
  这样清理用户数据时不会把内置表一起删掉；
- 只在这里做一次读盘 + 缓存，注音和弹窗都来问它，避免每次重算歌词都读文件。

两个文件：
- data/reading_candidates.json：{"words": {"生": ["せい", "しょう", ...]}}
  只收常用多音词，用来在「修改读音」弹窗里给可点的小胶囊候选。
- data/loanwords_en.json：{"words": {"ラブ": "love", ...}}
  片假名 → 英文小写。查不到就返回空字符串，绝不猜、也不回落成平假名。

稳定性约定：文件缺失/写坏时只打一行日志，然后按"空表"运行（没有候选、没有英文），
绝不能让整个程序启动不了。
"""

import json
import os

import app_paths

# 和 japanese_variants 一样放在只读资源目录：
# 源码版是 src/data，打包版是 _internal/data
_DATA_DIR = os.path.join(app_paths.RES_DIR, "data")
_CANDIDATES_PATH = os.path.join(_DATA_DIR, "reading_candidates.json")
_LOANWORDS_PATH = os.path.join(_DATA_DIR, "loanwords_en.json")

# 进程内缓存：None = 还没加载过
_candidates = None
_loanwords = None


def _load_words(path: str, label: str):
    """读一个 {"words": {...}} 结构的数据文件，返回字典；失败返回空字典。"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        print(f"[读音表] 找不到{label}，按空表运行：{path}", flush=True)
        return {}
    except Exception as exc:
        print(f"[读音表] {label}读取失败，按空表运行：{exc}", flush=True)
        return {}

    raw = data.get("words", {}) if isinstance(data, dict) else {}
    return raw if isinstance(raw, dict) else {}


def _candidate_table() -> dict:
    """加载（并缓存）多音字候选表。"""
    global _candidates
    if _candidates is None:
        _candidates = _load_words(_CANDIDATES_PATH, "多音字候选表")
        if _candidates:
            print(f"[读音表] 已载入多音字候选 {len(_candidates)} 条", flush=True)
    return _candidates


def _loanword_table() -> dict:
    """加载（并缓存）外来语英文表。"""
    global _loanwords
    if _loanwords is None:
        _loanwords = _load_words(_LOANWORDS_PATH, "外来语英文表")
        if _loanwords:
            print(f"[读音表] 已载入外来语英文 {len(_loanwords)} 条", flush=True)
    return _loanwords


def candidates_for(word: str) -> list:
    """返回一个词/字的内置候选读音（只来自内置表，不含本曲/全局纠错库）。

    只认整词精确匹配：表里没有这个词就返回空列表，
    交给调用方去用"本曲 / 全局"里已有的读音当候选。
    """
    if not word:
        return []
    value = _candidate_table().get(word)
    if not isinstance(value, list):
        return []
    # 过滤掉非字符串和空串，防止手改 JSON 写坏导致界面出现空胶囊
    return [item.strip() for item in value
            if isinstance(item, str) and item.strip()]


def english_for(katakana: str) -> str:
    """片假名 → 英文（小写）。

    需求明确：表里查不到就留空，不猜、也不回落到平假名。
    """
    if not katakana:
        return ""
    value = _loanword_table().get(katakana)
    if not isinstance(value, str):
        return ""
    return value.strip().lower()
