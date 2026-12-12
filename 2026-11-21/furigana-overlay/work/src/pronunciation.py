# -*- coding: utf-8 -*-
"""
读音纠错库：把"用户改过的读音"存下来，下次注音时优先使用。

为什么需要单独一个模块：
- 注音本身由 furigana.py 算；"用户想怎么读"是另一回事，两者不能混在一起；
- 纠错要能存盘、能导出、能按歌曲区分，这些都属于"数据管理"，放在这里最清楚。

三种作用范围（优先级：当前这一处 > 本曲 > 全局 > 词典默认）：
- 当前这一处：只对「这一行的这一个词」生效，用来修"同一个词在同一首歌里
  不同位置读法不同"的情况（例如「傀儡」一处读 かいらい、另一处读 くぐつ）；
- 仅本曲：只对「歌名|歌手」这一首生效，用来修"只有这首歌才这么读"的词；
- 全局    ：对所有歌生效，用来修"这个词在哪儿都该这么读"。

存盘格式（data/pronunciations.json）：
{
  "schema_version": 5,
  "global": {"君": "きみ"},
  "global_kinds": {"君": "hiragana"},
  "songs": {
    "助演男優賞|Creepy Nuts": {"君": "きみ"}
  },
  "song_kinds": {
    "助演男優賞|Creepy Nuts": {"君": "hiragana"}
  },
  "romaji": {
    "助演男優賞|Creepy Nuts": {"12": "kimi no koe"}
  },
  "manual": {
    "global": [
      {"text": "雨音响くそんな夜は", "char": "响", "occ": 0, "reading": "ひび"}
    ],
    "songs": {
      "crack|りぶ": [
        {"line": 0, "text": "雨音响くそんな夜は", "char": "响", "occ": 0, "reading": "ひび"}
      ]
    }
  },
  "occurrences": {
    "傀儡のうっつー|狮子志司": [
      {"line": 12, "text": "傀儡が笑う", "word": "傀儡", "occ": 0,
       "reading": "くぐつ", "kind": "hiragana"}
    ]
  }
}

版本 4 给每条自定义读音增加了类型（hiragana / english）。
罗马音和假名一样归入 hiragana，在「平假名」模式下显示；
纯英文单词归入 english，在「英文」模式下显示。
老版本（1/2/3）没有类型字段，读取时按内容自动补：
含假名或带连字符的拉丁字母（ru-ru）→平假名，其它拉丁字母→英文。

manual 是"手动补读音"：给词典查不到读音的汉字单独补一条。
occ 是这个汉字在同一行里第几次出现（从 0 开始），
所以同一行出现两个相同的字时，只改点中的那一处。

读音纠错和罗马音纠错放在同一份文件里，但分两个顶层字段
（"songs" 存词→读音，"romaji" 存歌曲+行号→整行罗马音），互不干扰。
罗马音条目的优先级：用户手改 > 自动转写；改读音只会影响自动转写的结果。

稳定性约定（很重要）：
- 文件坏了、字段类型不对、版本号看不懂，都**不能崩**，只记日志并退回"没有纠错"；
- 保存时先写临时文件再替换，避免写到一半断电把原文件写坏。
"""

import json
import os
import re
import tempfile

# 当前数据格式版本。以后字段结构变化时 +1，并在 _parse 里做兼容处理。
# v4：给每条自定义读音增加“类型”（平假名/英文），老库自动补类型。
# 罗马音不单独占一种类型，统一归入平假名，跟着「平假名」模式显示。
# v5：新增 occurrences（只在当前这一处生效的读音）。
SCHEMA_VERSION = 5

# 三种作用范围的名字（界面上、日志里都用这几个值）
SCOPE_OCCURRENCE = "occurrence"   # 只在当前这一行这一处的这个词生效
SCOPE_SONG = "song"               # 只对当前这首歌生效
SCOPE_GLOBAL = "global"           # 对所有歌生效

# 自定义读音的两种类型：决定它在哪个“片假名标注”模式下显示。
# 罗马音不单独占一种类型，按平假名处理；用户可以用拉丁字母输入罗马音。
KIND_HIRAGANA = "hiragana"
KIND_ENGLISH = "english"
READING_KINDS = (KIND_HIRAGANA, KIND_ENGLISH)


def infer_kind(reading: str) -> str:
    """没有明确类型时，按读音内容猜一个默认类型。

    - 含假名 → 平假名；
    - 带连字符的拉丁字母（ru-ru 这种罗马音写法）→ 平假名；
    - 其它拉丁字母 → 英文（rule / speed 这种单词）。
    猜不准时用户可以在修改窗口里手动改类型。
    """
    value = (reading or "").strip()
    if not value:
        return ""
    if re.search(r"[\u3040-\u30ff]", value):
        return KIND_HIRAGANA
    lower = value.lower()
    if re.fullmatch(r"[a-z]+(?:-[a-z]+)+", lower):
        return KIND_HIRAGANA
    if re.search(r"[A-Za-z]", value):
        return KIND_ENGLISH
    return KIND_HIRAGANA


def _coerce_kind(kind: str) -> str:
    """把旧数据里的类型转成当前支持的两种；romaji 统一归入平假名。"""
    value = (kind or "").strip().lower()
    if value == "romaji":
        return KIND_HIRAGANA
    return value if value in READING_KINDS else ""


def _song_key(title: str, artist: str) -> str:
    """把「歌名 + 歌手」拼成稳定的 key。

    和播放同步里记补偿用的是同一种写法，避免同一个词在两处被当成两首歌。
    """
    return f"{(title or '').strip()}|{(artist or '').strip()}"


class PronStore:
    """内存里的纠错库；改动后调用 save() 落盘。"""

    def __init__(self, path: str):
        self.path = path
        # 全局纠错：{词: 读音}
        self.global_map = {}
        # 全局读音类型：{词: hiragana/english}
        self.global_kinds = {}
        # 分曲纠错：{"歌名|歌手": {词: 读音}}
        self.song_maps = {}
        # 分曲读音类型：{"歌名|歌手": {词: hiragana/english}}
        self.song_kinds = {}
        # 罗马音按行覆盖：{"歌名|歌手": {"行号": "整行罗马音"}}
        # 行号从 0 开始，和 main.view_lines 的下标一致；存成字符串方便 JSON 读写。
        self.romaji_maps = {}
        # 手动补读音：给"词典查不到/整行被跳过"的汉字单独补一个读音。
        # 全局条目按「行文本 + 汉字 + 出现序号」匹配，本曲条目再加行号。
        # 列表元素：{"text": 行文本, "char": 汉字, "occ": 第几次出现, "reading": 读音}
        # 本曲条目额外有 "line": 行号（从 0 开始）。
        self.manual_global = []
        self.manual_songs = {}
        # 只在当前这一处生效的读音：{"歌名|歌手": [条目, ...]}
        # 条目：{"line": 行号, "text": 行文本, "word": 词, "occ": 该词在本行第几次出现,
        #        "reading": 读音, "kind": 类型}
        # 行号和整行文本都要对得上才算命中，歌词换版本后不会把读音套到别的行。
        self.occurrence_maps = {}
        # 上一次读盘是否失败（调试面板/日志用）
        self.load_error = ""
        self.load()

    # ------------------------------------------------------------------
    # 读 / 写
    # ------------------------------------------------------------------
    def load(self):
        """从磁盘读纠错库。任何异常都只记日志，绝不影响程序启动。"""
        self.global_map = {}
        self.global_kinds = {}
        self.song_maps = {}
        self.song_kinds = {}
        self.romaji_maps = {}
        self.manual_global = []
        self.manual_songs = {}
        self.occurrence_maps = {}
        self.load_error = ""
        if not os.path.isfile(self.path):
            return  # 第一次用，还没有文件，正常
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as exc:
            # JSON 写坏了 / 编码不对 / 没权限：降级为"没有纠错"，并保留原文件方便排查
            self.load_error = f"读取失败：{exc}"
            print(f"[纠错] 纠错库读取失败，已按空库运行：{exc}", flush=True)
            return

        parsed = self._parse(data)
        if parsed is None:
            self.load_error = "格式不正确（不是 JSON 对象）"
            print(f"[纠错] 纠错库格式不正确，已按空库运行：{self.path}", flush=True)
            return
        (self.global_map, self.global_kinds, self.song_maps,
         self.song_kinds, self.romaji_maps,
         self.manual_global, self.manual_songs,
         self.occurrence_maps) = parsed
        romaji_lines = sum(len(t) for t in self.romaji_maps.values())
        manual_count = len(self.manual_global) + sum(
            len(t) for t in self.manual_songs.values())
        occurrence_count = sum(len(t) for t in self.occurrence_maps.values())
        print(
            f"[纠错] 已载入纠错库：全局 {len(self.global_map)} 条 / "
            f"分曲 {len(self.song_maps)} 首 / "
            f"罗马音 {len(self.romaji_maps)} 首共 {romaji_lines} 行 / "
            f"手动补读音 {manual_count} 条 / "
            f"单处读音 {occurrence_count} 条",
            flush=True,
        )

    @staticmethod
    def _parse(data):
        """把读进来的 JSON 变成
        (全局表, 分曲表, 罗马音表, 手动补读音, 单处读音)。

        校验原则：能用的字段就用，不能用的逐条丢弃并记日志；
        整体结构不对（比如根节点不是对象）才返回 None 让调用方降级。
        """
        if not isinstance(data, dict):
            return None

        # 版本号：本版认识 1 ~ 5（老版本没有类型/单处读音字段，下面会自动补）。
        version = data.get("schema_version", SCHEMA_VERSION)
        if not isinstance(version, int) or version > SCHEMA_VERSION:
            print(
                f"[纠错] 纠错库版本 {version!r} 无法识别（本程序支持 {SCHEMA_VERSION}），"
                f"仍尝试按旧格式读取",
                flush=True,
            )

        global_map = {}
        raw_global = data.get("global", {})
        if isinstance(raw_global, dict):
            for word, reading in raw_global.items():
                if isinstance(word, str) and isinstance(reading, str) and word.strip():
                    global_map[word] = reading.strip()
        elif raw_global not in (None, {}):
            print("[纠错] 全局纠错字段不是对象，已忽略", flush=True)

        song_maps = {}
        raw_songs = data.get("songs", {})
        if isinstance(raw_songs, dict):
            for key, table in raw_songs.items():
                if not isinstance(key, str) or not isinstance(table, dict):
                    print(f"[纠错] 分曲条目 {key!r} 格式不对，已跳过", flush=True)
                    continue
                clean = {}
                for word, reading in table.items():
                    if isinstance(word, str) and isinstance(reading, str) and word.strip():
                        clean[word] = reading.strip()
                if clean:
                    song_maps[key] = clean
        elif raw_songs not in (None, {}):
            print("[纠错] 分曲纠错字段不是对象，已忽略", flush=True)

        # 读音类型：{"global": {词: 类型}, "songs": {"歌名|歌手": {词: 类型}}}
        global_kinds = {}
        raw_gk = data.get("global_kinds", {})
        if isinstance(raw_gk, dict):
            for word, kind in raw_gk.items():
                if isinstance(word, str) and word.strip() and isinstance(kind, str):
                    normalized = _coerce_kind(kind)
                    if normalized:
                        global_kinds[word] = normalized
        song_kinds = {}
        raw_sk = data.get("song_kinds", {})
        if isinstance(raw_sk, dict):
            for key, table in raw_sk.items():
                if not isinstance(key, str) or not isinstance(table, dict):
                    continue
                clean = {}
                for word, kind in table.items():
                    if not isinstance(word, str) or not word.strip() \
                            or not isinstance(kind, str):
                        continue
                    normalized = _coerce_kind(kind)
                    if normalized:
                        clean[word] = normalized
                if clean:
                    song_kinds[key] = clean

        # 老版本没有类型字段：按读音内容补默认类型
        global_kinds = {
            word: global_kinds.get(word) or infer_kind(reading)
            for word, reading in global_map.items()
        }
        for key, table in song_maps.items():
            old = song_kinds.get(key, {})
            song_kinds[key] = {
                word: old.get(word) or infer_kind(reading)
                for word, reading in table.items()
            }
        song_kinds = {key: table for key, table in song_kinds.items() if table}

        # 罗马音覆盖：{"歌名|歌手": {"行号": "整行罗马音"}}
        romaji_maps = {}
        raw_romaji = data.get("romaji", {})
        if isinstance(raw_romaji, dict):
            for key, table in raw_romaji.items():
                if not isinstance(key, str) or not isinstance(table, dict):
                    print(f"[纠错] 罗马音条目 {key!r} 格式不对，已跳过", flush=True)
                    continue
                clean = {}
                for line_no, text in table.items():
                    # 用 isdecimal 而不是 isdigit：「²」这类字符 isdigit 为真，
                    # 但 int("²") 会抛 ValueError，后面读罗马音时程序会崩。
                    if (isinstance(line_no, str) and line_no.isdecimal()
                            and isinstance(text, str) and text.strip()):
                        clean[line_no] = text.strip()
                if clean:
                    romaji_maps[key] = clean
        elif raw_romaji not in (None, {}):
            print("[纠错] 罗马音字段不是对象，已忽略", flush=True)

        # 手动补读音：{"global": [...], "songs": {"歌名|歌手": [...]}}
        manual_global = []
        manual_songs = {}
        raw_manual = data.get("manual", {})
        if isinstance(raw_manual, dict):
            manual_global = PronStore._clean_manual(
                raw_manual.get("global", []), with_line=False)
            raw_ms = raw_manual.get("songs", {})
            if isinstance(raw_ms, dict):
                for key, table in raw_ms.items():
                    if isinstance(key, str) and isinstance(table, list):
                        clean = PronStore._clean_manual(table, with_line=True)
                        if clean:
                            manual_songs[key] = clean
        elif raw_manual not in (None, {}):
            print("[纠错] 手动补读音字段不是对象，已忽略", flush=True)

        # 只在当前这一处生效的读音：{"歌名|歌手": [条目, ...]}
        occurrence_maps = {}
        raw_occurrences = data.get("occurrences", {})
        if isinstance(raw_occurrences, dict):
            for key, table in raw_occurrences.items():
                if not isinstance(key, str) or not isinstance(table, list):
                    print(f"[纠错] 单处读音条目 {key!r} 格式不对，已跳过",
                          flush=True)
                    continue
                clean = PronStore._clean_occurrences(table)
                if clean:
                    occurrence_maps[key] = clean
        elif raw_occurrences not in (None, {}):
            print("[纠错] 单处读音字段不是对象，已忽略", flush=True)

        return (global_map, global_kinds, song_maps, song_kinds,
                romaji_maps, manual_global, manual_songs, occurrence_maps)

    @staticmethod
    def _clean_manual(raw, with_line: bool):
        """校验并去重手动补读音条目。

        同一条记录只认 (行号/行文本, 汉字, 出现序号)；
        reading 为空的条目直接丢掉，避免出现"补了个空读音"。
        """
        out = []
        if not isinstance(raw, list):
            return out
        by_key = {}
        order = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            char = item.get("char")
            reading = item.get("reading")
            text = item.get("text")
            occ = item.get("occ", 0)
            if not isinstance(char, str) or not char.strip():
                continue
            if not isinstance(reading, str) or not reading.strip():
                continue
            if not isinstance(text, str) or not text:
                continue
            if not isinstance(occ, int) or occ < 0:
                continue
            entry = {
                "text": text,
                "char": char.strip(),
                "occ": occ,
                "reading": reading.strip(),
            }
            if with_line:
                line = item.get("line")
                if not isinstance(line, int) or line < 0:
                    continue
                entry["line"] = line
                key = (line, entry["char"], occ)
            else:
                key = (text, entry["char"], occ)
            if key not in by_key:
                order.append(key)
            # 同一位置重复出现时以最后一条为准（导入合并时"导入文件覆盖旧值"）
            by_key[key] = entry
        return [by_key[key] for key in order]

    @staticmethod
    def _clean_occurrences(raw):
        """校验并去重"只在当前这一处生效"的读音条目。

        同一条记录只认 (行号, 词, 该词在本行的出现序号)；
        读音为空的条目直接丢掉，避免出现"改了个空读音"。
        """
        out = []
        if not isinstance(raw, list):
            return out
        by_key = {}
        order = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            line = item.get("line")
            text = item.get("text")
            word = item.get("word")
            occ = item.get("occ", 0)
            reading = item.get("reading")
            if not isinstance(line, int) or line < 0:
                continue
            if not isinstance(text, str) or not text:
                continue
            if not isinstance(word, str) or not word.strip():
                continue
            if not isinstance(occ, int) or occ < 0:
                continue
            if not isinstance(reading, str) or not reading.strip():
                continue
            kind = _coerce_kind(item.get("kind")) or infer_kind(reading)
            entry = {
                "line": line,
                "text": text,
                "word": word.strip(),
                "occ": occ,
                "reading": reading.strip(),
                "kind": kind,
            }
            key = (line, entry["word"], occ)
            if key not in by_key:
                order.append(key)
            by_key[key] = entry
        return [by_key[key] for key in order]

    def save(self):
        """落盘。先写临时文件再替换，避免中途失败留下半个坏文件。"""
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        payload = {
            "schema_version": SCHEMA_VERSION,
            "global": self.global_map,
            "global_kinds": self.global_kinds,
            "songs": self.song_maps,
            "song_kinds": self.song_kinds,
            "romaji": self.romaji_maps,
            "manual": {
                "global": self.manual_global,
                "songs": self.manual_songs,
            },
            "occurrences": self.occurrence_maps,
        }
        try:
            directory = os.path.dirname(self.path) or "."
            fd, tmp_path = tempfile.mkstemp(
                prefix=".pron_", suffix=".tmp", dir=directory
            )
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, self.path)
            return True
        except Exception as exc:
            print(f"[纠错] 保存失败：{exc}", flush=True)
            return False

    # ------------------------------------------------------------------
    # 查询：三种范围怎么合并
    # ------------------------------------------------------------------
    def maps_for(self, title: str, artist: str):
        """返回 (本曲表, 全局表) 两份**副本**。

        为什么要分开返回：合并后的结果只够"拿来用"，
        而日志里需要分别说明"本曲命中几个词、全局命中几个词"，
        调试时才能分清是哪个范围的纠错在起作用。
        """
        key = _song_key(title, artist)
        return dict(self.song_maps.get(key, {})), dict(self.global_map)

    def merged_for(self, title: str, artist: str) -> dict:
        """合并成"最终生效"的表：先放全局，再用本曲覆盖。

        合并顺序就是优先级：
        1. 全局纠错（对所有歌生效）；
        2. 本曲纠错（只对当前这首歌生效）——后写入，所以同名词会覆盖全局。
        词典默认值不在这张表里：表里查不到时，注音引擎自然用词典读音，
        于是实际优先级正好是「本曲 > 全局 > 词典默认」。
        """
        song_map, global_map = self.maps_for(title, artist)
        merged = dict(global_map)
        merged.update(song_map)
        return merged

    def get_reading(self, word: str, title: str, artist: str) -> str:
        """查一个词最终该读什么；没有纠错时返回空字符串。"""
        song_map, global_map = self.maps_for(title, artist)
        return song_map.get(word) or global_map.get(word) or ""

    def reading_scope(self, word: str, title: str, artist: str) -> str:
        """查一个词的自定义读音存在哪个范围。

        返回 SCOPE_SONG / SCOPE_GLOBAL；没有自定义时返回空字符串。
        修改读音窗口用它预选范围，避免用户想删除时删错地方。
        """
        word = (word or "").strip()
        if not word:
            return ""
        song_map, global_map = self.maps_for(title, artist)
        if word in song_map:
            return SCOPE_SONG
        if word in global_map:
            return SCOPE_GLOBAL
        return ""

    def reading_kind(self, word: str, title: str, artist: str) -> str:
        """查一个词的自定义读音类型：平假名 / 英文（罗马音归平假名）。

        没有自定义读音时返回空字符串。优先级和读音一样：本曲 > 全局。
        """
        word = (word or "").strip()
        if not word:
            return ""
        key = _song_key(title, artist)
        song_map, global_map = self.maps_for(title, artist)
        if word in song_map:
            return (self.song_kinds.get(key, {}).get(word)
                    or infer_kind(song_map[word]))
        if word in global_map:
            return (self.global_kinds.get(word)
                    or infer_kind(global_map[word]))
        return ""

    def merged_kinds_for(self, title: str, artist: str) -> dict:
        """返回当前这首歌最终生效的「词 → 读音类型」表（本曲覆盖全局）。"""
        merged = self.merged_for(title, artist)
        return {
            word: self.reading_kind(word, title, artist) or infer_kind(reading)
            for word, reading in merged.items()
        }

    # ------------------------------------------------------------------
    # 只在当前这一处生效的读音：按「行号 + 整行文本 + 词 + 本行出现序号」定位
    # ------------------------------------------------------------------
    def occurrences_for(self, title: str, artist: str, line_index: int,
                        line_text: str):
        """返回这一行生效的单处读音，供注音时逐行套用。

        返回 (overrides, kinds)：
          overrides: {(词, 本行出现序号): 读音}
          kinds:     {(词, 本行出现序号): hiragana/english}
        只认行号和整行文本都对得上的条目，歌词换版本后不会套到别的行。
        """
        key = _song_key(title, artist)
        overrides = {}
        kinds = {}
        for entry in self.occurrence_maps.get(key, []):
            if entry["line"] == line_index and entry["text"] == line_text:
                pair = (entry["word"], entry["occ"])
                overrides[pair] = entry["reading"]
                kinds[pair] = entry["kind"]
        return overrides, kinds

    def occurrence_reading(self, word: str, occ: int, title: str,
                           artist: str, line_index: int,
                           line_text: str) -> str:
        """查某个位置的单处读音；没有返回空字符串。"""
        word = (word or "").strip()
        if not word:
            return ""
        key = _song_key(title, artist)
        for entry in self.occurrence_maps.get(key, []):
            if (entry["line"] == line_index and entry["text"] == line_text
                    and entry["word"] == word and entry["occ"] == occ):
                return entry["reading"]
        return ""

    def occurrence_kind(self, word: str, occ: int, title: str,
                        artist: str, line_index: int, line_text: str) -> str:
        """查某个位置的单处读音类型；没有返回空字符串。"""
        word = (word or "").strip()
        if not word:
            return ""
        key = _song_key(title, artist)
        for entry in self.occurrence_maps.get(key, []):
            if (entry["line"] == line_index and entry["text"] == line_text
                    and entry["word"] == word and entry["occ"] == occ):
                return entry["kind"]
        return ""

    def occurrence_scope_for(self, title: str, artist: str, line_index: int,
                             line_text: str, word: str, occ: int) -> str:
        """查这个位置当前生效的自定义读音存在哪个范围。

        优先级：单处 > 本曲 > 全局；都没有返回空字符串。
        修改窗口用它预选范围，避免用户想删除时删错地方。
        """
        word = (word or "").strip()
        if not word:
            return ""
        key = _song_key(title, artist)
        for entry in self.occurrence_maps.get(key, []):
            if (entry["line"] == line_index and entry["text"] == line_text
                    and entry["word"] == word and entry["occ"] == occ):
                return SCOPE_OCCURRENCE
        song_map, global_map = self.maps_for(title, artist)
        if word in song_map:
            return SCOPE_SONG
        if word in global_map:
            return SCOPE_GLOBAL
        return ""

    def set_occurrence_reading(self, word: str, reading: str, occ: int,
                               line_index: int, line_text: str, scope: str,
                               title: str, artist: str,
                               kind: str = "") -> bool:
        """写入/更新一条读音，作用范围可以是单处 / 本曲 / 全局。

        - 单处：只改这一行这一处的这个词；
        - 本曲 / 全局：交给 set_reading 按词生效，同时删掉这一处可能残留的
          单处记录，否则单处记录会继续盖住整首/全局的设置。
        reading 为空时表示删除当前范围的这条记录。
        """
        word = (word or "").strip()
        reading = (reading or "").strip()
        if not word or not line_text:
            return False
        occ = max(0, int(occ))
        key = _song_key(title, artist)
        if scope == SCOPE_OCCURRENCE:
            table = self.occurrence_maps.get(key, [])
            # 先删同一位置的旧记录；有内容时再写回新值
            table[:] = [
                e for e in table
                if not (e["line"] == line_index and e["word"] == word
                        and e["occ"] == occ)
            ]
            if reading:
                table.append({
                    "line": line_index,
                    "text": line_text,
                    "word": word,
                    "occ": occ,
                    "reading": reading,
                    "kind": _coerce_kind(kind) or infer_kind(reading),
                })
            if table:
                self.occurrence_maps[key] = table
            else:
                self.occurrence_maps.pop(key, None)
            return self.save()
        # 本曲 / 全局：先清掉这一处可能存在的单处记录，再按词写入
        table = self.occurrence_maps.get(key, [])
        table[:] = [
            e for e in table
            if not (e["line"] == line_index and e["word"] == word
                    and e["occ"] == occ)
        ]
        if table:
            self.occurrence_maps[key] = table
        else:
            self.occurrence_maps.pop(key, None)
        return self.set_reading(word, reading, scope, title, artist, kind)

    def occurrence_count(self) -> int:
        """单处读音总条数（调试面板用）。"""
        return sum(len(t) for t in self.occurrence_maps.values())

    # ------------------------------------------------------------------
    # 手动补读音：按「行 + 汉字 + 出现序号」定位
    # ------------------------------------------------------------------
    def manual_for(self, title: str, artist: str, line_index: int,
                   line_text: str) -> dict:
        """返回这一行生效的手动补读音：{(汉字, 出现序号): 读音}。

        优先级：本曲 > 全局。本曲条目要求行号和行文本都对得上，
        避免歌词文件换版本后把读音补到别的行上；全局条目按行文本匹配。
        """
        result = {}
        for entry in self.manual_global:
            if entry["text"] == line_text:
                result[(entry["char"], entry["occ"])] = entry["reading"]
        key = _song_key(title, artist)
        for entry in self.manual_songs.get(key, []):
            if entry["line"] == line_index and entry["text"] == line_text:
                result[(entry["char"], entry["occ"])] = entry["reading"]
        return result

    def manual_scope_for(self, title: str, artist: str, line_index: int,
                         line_text: str, char: str, occ: int) -> str:
        """查一条手动补读音存在哪个范围：本曲 / 全局；没有返回空。

        优先级和 manual_for 一致：本曲优先于全局。
        """
        char = (char or "").strip()
        key = _song_key(title, artist)
        for entry in self.manual_songs.get(key, []):
            if (entry["line"] == line_index and entry["text"] == line_text
                    and entry["char"] == char and entry["occ"] == occ):
                return SCOPE_SONG
        for entry in self.manual_global:
            if (entry["text"] == line_text and entry["char"] == char
                    and entry["occ"] == occ):
                return SCOPE_GLOBAL
        return ""

    def set_manual_reading(self, char: str, reading: str, occ: int,
                           line_index: int, line_text: str, scope: str,
                           title: str, artist: str) -> bool:
        """写入/更新一条手动补读音并立刻落盘。

        reading 为空时表示删除当前作用范围的这条记录，恢复默认。
        """
        char = (char or "").strip()
        reading = (reading or "").strip()
        line_text = line_text or ""
        if not char or not line_text:
            return False
        occ = max(0, int(occ))
        if scope == SCOPE_GLOBAL:
            # 先删掉同一位置的旧记录；有内容时再写回新值
            self.manual_global = [
                e for e in self.manual_global
                if not (e["text"] == line_text and e["char"] == char
                        and e["occ"] == occ)
            ]
            if reading:
                self.manual_global.append({
                    "text": line_text, "char": char, "occ": occ,
                    "reading": reading,
                })
        else:
            key = _song_key(title, artist)
            table = self.manual_songs.get(key, [])
            table[:] = [
                e for e in table
                if not (e["line"] == line_index and e["char"] == char
                        and e["occ"] == occ)
            ]
            if reading:
                table.append({
                    "line": line_index, "text": line_text,
                    "char": char, "occ": occ, "reading": reading,
                })
            # 本曲表空了就删掉整首，避免留下空壳
            if table:
                self.manual_songs[key] = table
            else:
                self.manual_songs.pop(key, None)
        return self.save()

    def manual_count(self) -> int:
        """手动补读音总条数（调试面板用）。"""
        return len(self.manual_global) + sum(
            len(t) for t in self.manual_songs.values())

    # ------------------------------------------------------------------
    # 罗马音：按「歌曲 + 行号」覆盖自动转写
    # ------------------------------------------------------------------
    def romaji_for(self, title: str, artist: str) -> dict:
        """返回本曲的罗马音覆盖表 {行号(int): 整行罗马音}。"""
        key = _song_key(title, artist)
        raw = self.romaji_maps.get(key, {})
        # 再兜一层：纠错库文件可能被手动改过，遇到无法转成整数的键就跳过，
        # 不能让一条坏记录导致整首歌加载失败。
        result = {}
        for line_no, text in raw.items():
            try:
                result[int(line_no)] = text
            except (TypeError, ValueError):
                continue
        return result

    def set_romaji(self, text: str, line_index: int, title: str,
                   artist: str) -> bool:
        """保存/清除某一行的罗马音覆盖，并立刻落盘。

        text 为空 → 删掉这条覆盖，回到自动转写。
        返回是否保存成功。
        """
        key = _song_key(title, artist)
        line_key = str(int(line_index))
        text = (text or "").strip()
        if text:
            self.romaji_maps.setdefault(key, {})[line_key] = text
        else:
            table = self.romaji_maps.get(key)
            if table is not None:
                table.pop(line_key, None)
                if not table:
                    self.romaji_maps.pop(key, None)
        return self.save()

    def romaji_count(self):
        """给调试面板显示用：(有罗马音覆盖的歌曲数, 覆盖总行数)。"""
        return (
            len(self.romaji_maps),
            sum(len(t) for t in self.romaji_maps.values()),
        )

    # ------------------------------------------------------------------
    # 修改
    # ------------------------------------------------------------------
    def set_reading(self, word: str, reading: str, scope: str,
                    title: str, artist: str, kind: str = "") -> bool:
        """写入一条纠错并立刻落盘。返回是否保存成功。

        reading 为空时表示删除当前作用范围的这条纠错，恢复默认读音。
        kind 是读音类型（平假名/英文）；为空时按内容自动判断，罗马音归平假名。
        """
        word = (word or "").strip()
        reading = (reading or "").strip()
        if not word:
            return False
        kind = _coerce_kind(kind) or infer_kind(reading)
        if scope == SCOPE_GLOBAL:
            if reading:
                self.global_map[word] = reading
                self.global_kinds[word] = kind
            else:
                self.global_map.pop(word, None)
                self.global_kinds.pop(word, None)
        else:
            key = _song_key(title, artist)
            table = self.song_maps.get(key)
            if reading:
                self.song_maps.setdefault(key, {})[word] = reading
                self.song_kinds.setdefault(key, {})[word] = kind
            elif table is not None:
                table.pop(word, None)
                # 本曲表空了就删掉整首，避免留下空壳
                if not table:
                    self.song_maps.pop(key, None)
                kinds = self.song_kinds.get(key)
                if kinds is not None:
                    kinds.pop(word, None)
                    if not kinds:
                        self.song_kinds.pop(key, None)
        return self.save()

    def counts(self):
        """给调试面板显示用：(全局条数, 分曲首数, 分曲词条总数)。"""
        return (
            len(self.global_map),
            len(self.song_maps),
            sum(len(t) for t in self.song_maps.values()),
        )

    def clear_all(self):
        """清空全局 + 分曲纠错 + 罗马音覆盖 + 手动补读音 + 单处读音，并落盘。"""
        self.global_map.clear()
        self.global_kinds.clear()
        self.song_maps.clear()
        self.song_kinds.clear()
        self.romaji_maps.clear()
        self.manual_global.clear()
        self.manual_songs.clear()
        self.occurrence_maps.clear()
        return self.save()

    # ------------------------------------------------------------------
    # 导入 / 导出（JSON，方便备份和换机）
    # ------------------------------------------------------------------
    def export_to(self, path: str) -> bool:
        """把当前纠错库另存为一个 JSON 文件。"""
        try:
            payload = {
                "schema_version": SCHEMA_VERSION,
                "global": self.global_map,
                "global_kinds": self.global_kinds,
                "songs": self.song_maps,
                "song_kinds": self.song_kinds,
                "romaji": self.romaji_maps,
                "manual": {
                    "global": self.manual_global,
                    "songs": self.manual_songs,
                },
                "occurrences": self.occurrence_maps,
            }
            with open(path, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            return True
        except Exception as exc:
            print(f"[纠错] 导出失败：{exc}", flush=True)
            return False

    def import_from(self, path: str):
        """从 JSON 导入并**合并**进当前库（同名条目以导入文件为准）。

        为什么合并而不是覆盖：用户可能只是想从旧机器补几条，
        直接覆盖会把当前机器上已有的纠错抹掉，风险太大。
        返回 (导入词条数, 跳过条目数)。
        """
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as exc:
            print(f"[纠错] 导入失败（文件读不了）：{exc}", flush=True)
            return 0, 0

        parsed = self._parse(data)
        if parsed is None:
            print("[纠错] 导入失败：文件不是有效的纠错库", flush=True)
            return 0, 0

        imported_global, imported_global_kinds, imported_songs, \
            imported_song_kinds, imported_romaji, \
            imported_manual_global, imported_manual_songs, \
            imported_occurrences = parsed
        added = 0
        for word, reading in imported_global.items():
            self.global_map[word] = reading
            self.global_kinds[word] = (
                imported_global_kinds.get(word) or infer_kind(reading))
            added += 1
        for song_key, table in imported_songs.items():
            target = self.song_maps.setdefault(song_key, {})
            target_kinds = self.song_kinds.setdefault(song_key, {})
            imported_kinds = imported_song_kinds.get(song_key, {})
            for word, reading in table.items():
                target[word] = reading
                target_kinds[word] = (
                    imported_kinds.get(word) or infer_kind(reading))
                added += 1
        for song_key, table in imported_romaji.items():
            target = self.romaji_maps.setdefault(song_key, {})
            for line_no, text in table.items():
                target[line_no] = text
                added += 1
        # 手动补读音按 (行/文本, 汉字, 序号) 合并，同位置以导入文件为准
        self.manual_global = PronStore._clean_manual(
            self.manual_global + imported_manual_global, with_line=False)
        added += len(imported_manual_global)
        for song_key, table in imported_manual_songs.items():
            merged = self.manual_songs.get(song_key, []) + table
            self.manual_songs[song_key] = PronStore._clean_manual(
                merged, with_line=True)
            added += len(table)
        # 单处读音按 (行号, 词, 出现序号) 合并，同位置以导入文件为准
        for song_key, table in imported_occurrences.items():
            merged = self.occurrence_maps.get(song_key, []) + table
            self.occurrence_maps[song_key] = PronStore._clean_occurrences(merged)
            added += len(table)
        self.save()
        return added, 0
