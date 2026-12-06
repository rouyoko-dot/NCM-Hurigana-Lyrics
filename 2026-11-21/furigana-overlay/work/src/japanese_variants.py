# -*- coding: utf-8 -*-
"""
日文字形对照表：把简体/繁体汉字还原成日文通用字形，**只用于查读音**。

为什么需要这一层：
- 网易云有些日文歌词混进了简体/繁体写法（例如「响」「结」「學」）；
- 分词器按日文词典查这些字时会给不出读音（reading="*"）；
- 还原成日文写法后再分词，就能正常查读音；屏幕上仍然画原字。

约束：
- 对照表放在 data/japanese_variants.json，启动时加载，方便以后扩充；
- 只接受"一个字 → 一个字"的映射，长度不一致的条目直接忽略；
- 表里没有的字保持原样，绝不猜读音。
"""

import json
import os

import app_paths

# 对照表属于"程序资源"：源码版在 src/data，打包版在 _internal/data，
# 不放到 exe 同级 data（那里是用户数据，可能被清理缓存等操作动到）
DATA_PATH = os.path.join(app_paths.RES_DIR, "data", "japanese_variants.json")

# 进程内只加载一次；表很小，没必要每次注音都读盘
_MAP = {}
_LOADED = False


def load_variants(force: bool = False) -> dict:
    """加载对照表；失败时返回空表（程序继续按原字查读音，不会崩）。"""
    global _MAP, _LOADED
    if _LOADED and not force:
        return _MAP

    mapping = {}
    try:
        with open(DATA_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        raw = data.get("map", {}) if isinstance(data, dict) else {}
        if isinstance(raw, dict):
            for src, dst in raw.items():
                # 只认单字对单字：多字/空值/自映射一律不要，避免注音错位
                if (isinstance(src, str) and isinstance(dst, str)
                        and len(src) == 1 and len(dst) == 1 and src != dst):
                    mapping[src] = dst
    except FileNotFoundError:
        print(f"[字形] 找不到对照表，按原字查读音：{DATA_PATH}", flush=True)
    except Exception as exc:
        print(f"[字形] 对照表读取失败，按原字查读音：{exc}", flush=True)

    _MAP = mapping
    _LOADED = True
    if mapping:
        print(f"[字形] 已载入日文字形对照 {len(mapping)} 条", flush=True)
    return _MAP


def normalize_text(text: str):
    """把一行文字里的非日文字形换成日文写法。

    返回 (还原后的文本, 改动列表)。
    改动列表形如 [("响", "響"), ("结", "結")]，用于日志排障。
    长度严格保持一字对一字，所以注音位置不会错位。
    """
    if not _LOADED:
        load_variants()
    if not _MAP or not text:
        return text, []

    out = []
    changes = []
    for ch in text:
        repl = _MAP.get(ch, ch)
        out.append(repl)
        if repl != ch:
            changes.append((ch, repl))
    return "".join(out), changes
