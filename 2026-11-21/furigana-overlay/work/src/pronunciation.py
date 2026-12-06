# -*- coding: utf-8 -*-
"""
读音纠错库：把"用户改过的读音"存下来，下次注音时优先使用。

为什么需要单独一个模块：
- 注音本身由 furigana.py 算；"用户想怎么读"是另一回事，两者不能混在一起；
- 纠错要能存盘、能导出、能按歌曲区分，这些都属于"数据管理"，放在这里最清楚。

两种作用范围（优先级：本曲 > 全局 > 词典默认）：
- 仅本曲：只对「歌名|歌手」这一首生效，用来修"只有这首歌才这么读"的词；
- 全局    ：对所有歌生效，用来修"这个词在哪儿都该这么读"。

存盘格式（data/pronunciations.json）：
{
  "schema_version": 3,
  "global": {"君": "きみ"},
  "songs": {
    "助演男優賞|Creepy Nuts": {"君": "きみ"}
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
  }
}

版本 3 与版本 2 的结构完全相同，只是把"读音可以是拉丁字母"这件事正式写进约定：
数字、标点、图形也可以右键指定读音（例如 "1" → "one"），英文注音统一小写显示。
老版本（1/2）的纠错库照常读取，不需要迁移；导出时统一写成 3。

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
import tempfile

# 当前数据格式版本。以后字段结构变化时 +1，并在 _parse 里做兼容处理。
# v3：读音允许拉丁字母（数字/标点/图形的英文读音），结构与 v2 相同，老库照常读。
SCHEMA_VERSION = 3

# 两种作用范围的名字（界面上、日志里都用这两个值）
SCOPE_SONG = "song"
SCOPE_GLOBAL = "global"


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
        # 分曲纠错：{"歌名|歌手": {词: 读音}}
        self.song_maps = {}
        # 罗马音按行覆盖：{"歌名|歌手": {"行号": "整行罗马音"}}
        # 行号从 0 开始，和 main.view_lines 的下标一致；存成字符串方便 JSON 读写。
        self.romaji_maps = {}
        # 手动补读音：给"词典查不到/整行被跳过"的汉字单独补一个读音。
        # 全局条目按「行文本 + 汉字 + 出现序号」匹配，本曲条目再加行号。
        # 列表元素：{"text": 行文本, "char": 汉字, "occ": 第几次出现, "reading": 读音}
        # 本曲条目额外有 "line": 行号（从 0 开始）。
        self.manual_global = []
        self.manual_songs = {}
        # 上一次读盘是否失败（调试面板/日志用）
        self.load_error = ""
        self.load()

    # ------------------------------------------------------------------
    # 读 / 写
    # ------------------------------------------------------------------
    def load(self):
        """从磁盘读纠错库。任何异常都只记日志，绝不影响程序启动。"""
        self.global_map = {}
        self.song_maps = {}
        self.romaji_maps = {}
        self.manual_global = []
        self.manual_songs = {}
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
        (self.global_map, self.song_maps, self.romaji_maps,
         self.manual_global, self.manual_songs) = parsed
        romaji_lines = sum(len(t) for t in self.romaji_maps.values())
        manual_count = len(self.manual_global) + sum(
            len(t) for t in self.manual_songs.values())
        print(
            f"[纠错] 已载入纠错库：全局 {len(self.global_map)} 条 / "
            f"分曲 {len(self.song_maps)} 首 / "
            f"罗马音 {len(self.romaji_maps)} 首共 {romaji_lines} 行 / "
            f"手动补读音 {manual_count} 条",
            flush=True,
        )

    @staticmethod
    def _parse(data):
        """把读进来的 JSON 变成 (全局表, 分曲表, 罗马音表)。

        校验原则：能用的字段就用，不能用的逐条丢弃并记日志；
        整体结构不对（比如根节点不是对象）才返回 None 让调用方降级。
        """
        if not isinstance(data, dict):
            return None

        # 版本号：本版认识 1 / 2 / 3（1、2 的结构和 3 一致：三个顶层表 + manual）。
        # 将来如果出现 4，这里要加转换逻辑。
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

        return (global_map, song_maps, romaji_maps,
                manual_global, manual_songs)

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

    def save(self):
        """落盘。先写临时文件再替换，避免中途失败留下半个坏文件。"""
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        payload = {
            "schema_version": SCHEMA_VERSION,
            "global": self.global_map,
            "songs": self.song_maps,
            "romaji": self.romaji_maps,
            "manual": {
                "global": self.manual_global,
                "songs": self.manual_songs,
            },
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

    def set_manual_reading(self, char: str, reading: str, occ: int,
                           line_index: int, line_text: str, scope: str,
                           title: str, artist: str) -> bool:
        """写入/更新一条手动补读音并立刻落盘。"""
        char = (char or "").strip()
        reading = (reading or "").strip()
        line_text = line_text or ""
        if not char or not reading or not line_text:
            return False
        occ = max(0, int(occ))
        if scope == SCOPE_GLOBAL:
            self.manual_global = [
                e for e in self.manual_global
                if not (e["text"] == line_text and e["char"] == char
                        and e["occ"] == occ)
            ]
            self.manual_global.append({
                "text": line_text, "char": char, "occ": occ, "reading": reading,
            })
        else:
            key = _song_key(title, artist)
            table = self.manual_songs.setdefault(key, [])
            table[:] = [
                e for e in table
                if not (e["line"] == line_index and e["char"] == char
                        and e["occ"] == occ)
            ]
            table.append({
                "line": line_index, "text": line_text,
                "char": char, "occ": occ, "reading": reading,
            })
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
                    title: str, artist: str) -> bool:
        """写入一条纠错并立刻落盘。返回是否保存成功。"""
        word = (word or "").strip()
        reading = (reading or "").strip()
        if not word or not reading:
            return False
        if scope == SCOPE_GLOBAL:
            self.global_map[word] = reading
        else:
            key = _song_key(title, artist)
            self.song_maps.setdefault(key, {})[word] = reading
        return self.save()

    def counts(self):
        """给调试面板显示用：(全局条数, 分曲首数, 分曲词条总数)。"""
        return (
            len(self.global_map),
            len(self.song_maps),
            sum(len(t) for t in self.song_maps.values()),
        )

    def clear_all(self):
        """清空全局 + 分曲纠错 + 罗马音覆盖 + 手动补读音，并落盘。"""
        self.global_map.clear()
        self.song_maps.clear()
        self.romaji_maps.clear()
        self.manual_global.clear()
        self.manual_songs.clear()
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
                "songs": self.song_maps,
                "romaji": self.romaji_maps,
                "manual": {
                    "global": self.manual_global,
                    "songs": self.manual_songs,
                },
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

        imported_global, imported_songs, imported_romaji, \
            imported_manual_global, imported_manual_songs = parsed
        added = 0
        for word, reading in imported_global.items():
            self.global_map[word] = reading
            added += 1
        for song_key, table in imported_songs.items():
            target = self.song_maps.setdefault(song_key, {})
            for word, reading in table.items():
                target[word] = reading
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
        self.save()
        return added, 0
