# -*- coding: utf-8 -*-
"""
用户设置：字号、颜色、背景透明度、副行内容（无 / 中文翻译 / 罗马音）。

为什么单独一个文件：
这些值既要给"绘制"用，又要给"设置窗口"改，还要存盘。集中在一个小的
数据类里，谁都能读写，比散落在各处好维护。

存储位置：work/src/data/settings.json
存的是纯文本 JSON，用户想手动改也可以（改坏了会自动回退到默认值）。
"""

import json
import os
import tempfile
from dataclasses import asdict, dataclass, fields

import app_paths

# 设置文件放在 data 目录下（和歌词库同级）
# 源码版：work/src/data；打包版：exe 同级 data（随文件夹搬走）
DATA_DIR = app_paths.DATA_DIR
SETTINGS_PATH = os.path.join(DATA_DIR, "settings.json")


@dataclass
class Settings:
    """所有可调项。默认值改这里即可。"""
    font_scale: float = 1.0          # 字号倍率：1.0 = 默认大小
    lyric_font: str = "Yu Gothic UI"          # 日文歌词字体
    translation_font: str = "Microsoft YaHei UI"  # 中文翻译字体
    current_color: str = "#ffa0a0"   # 播放中：正在唱的这一行颜色
    next_color: str = "#d8e2f0"      # 未播放：待唱（另一槽）这一行颜色
    translation_color: str = "#AFC8E8"  # 译文：中文翻译 / 罗马音共用（默认浅蓝）
    ruby_color: str = "#ffd182"      # 注音：当前行的假名颜色（默认淡黄）
    bg_opacity: int = 78             # 背景不透明度（0~100，0=完全透明）
    outline: bool = True             # 文字是否描边（关掉后是纯色字，适合浅色背景）
    layout_mode: str = "double"      # 排版样式：double=双行，single=单行
    orientation: str = "horizontal"  # 文字方向：horizontal=横排（vertical 竖排下一版支持）
    align: str = "center"            # 对齐：center/left/right/split（split=左右分离）
    # 副行内容三选一：none=无、translation=中文翻译、romaji=罗马音
    secondary_content: str = "translation"
    # 片假名标注模式：off=关（默认）、hiragana=平假名、english=英文。
    # 罗马音不单独占一档，按平假名类型的自定义读音显示。
    katakana_mode: str = "off"
    auto_fetch: bool = True          # 本地没有 LRC 时，是否联网向网易云抓词
    # 网易云直连：用客户端进度条上的真实位置校正秒表。
    # 默认关闭；开启需要客户端带调试端口启动（会打断当前播放），
    # 端口对本机所有程序开放，具体取舍见设置页说明。
    ncm_read_progress: bool = False
    # 手动指定的网易云可执行文件路径；空字符串 = 自动识别（运行中的客户端 → 常见安装目录）
    ncm_exe_path: str = ""
    # ---- 更新检查 ----
    # 用户点过「跳过这个版本」后记下的版本号：同一个版本不再提示
    skipped_update_version: str = ""
    # 上次检查更新的 Unix 时间戳（秒），用于启动时静默检查的节流
    last_update_check: int = 0
    always_on_top: bool = True       # 歌词条是否永远置顶（齿轮菜单和更多设置同源）
    # 桌面歌词上次关闭前是否处于锁定状态：下次启动沿用，不再固定为"未锁定"。
    # 这是运行状态而不是外观设置，但为了能跨启动记住，和设置一起存盘。
    locked: bool = False
    # 整体时间补偿（毫秒，负=提前、正=延后）：作用所有歌曲。
    # 实际生效值 = 本曲对准补偿 + 整体补偿。
    global_offset_ms: int = 0
    # 窗口位置与尺寸（逻辑像素）。0 = 还没拖过，按屏幕自动摆放。
    # 拖动/缩放结束后才会写入，所以老版本设置文件里没有这几个字段也能正常启动。
    win_x: int = 0
    win_y: int = 0
    win_w: int = 0
    win_h: int = 0
    # 上面那组尺寸属于哪种方向：横排的矮条和竖排的长条不能混用
    geo_orientation: str = ""

    # ---- 全局快捷键（空字符串 = 未设置）----
    # 没有默认值，全部由用户在「更多设置 → 快捷键」里自己录入。
    # 存的是 Qt 的组合键文本，例如 "Ctrl+Alt+L"。
    hotkey_lock: str = ""       # 锁定/解锁
    hotkey_topmost: str = ""    # 置顶/取消
    hotkey_visible: str = ""    # 显示/隐藏

    # 允许的范围，防止手改 JSON 写出离谱的值
    FONT_SCALE_RANGE = (0.6, 2.0)
    LAYOUT_MODES = ("double", "single")
    ALIGNS = ("center", "left", "right", "split")
    ORIENTATIONS = ("horizontal", "vertical")
    SECONDARY_MODES = ("none", "translation", "romaji")
    # 片假名标注模式：关 / 平假名 / 英文
    KATAKANA_MODES = ("off", "hiragana", "english")
    # 整体时间补偿的允许范围（±10 秒），防止手改 JSON 写出离谱的值
    GLOBAL_OFFSET_RANGE = (-10000, 10000)

    def clamp(self):
        """把数值收进合理范围。"""
        low, high = self.FONT_SCALE_RANGE
        # 设置文件可能被手动改坏（比如写成 null 或一段文字），
        # 这里兜住类型错误，避免一个坏字段让程序整个打不开。
        try:
            self.font_scale = max(low, min(high, float(self.font_scale)))
        except (TypeError, ValueError):
            self.font_scale = 1.0
        try:
            self.bg_opacity = max(0, min(100, int(self.bg_opacity)))
        except (TypeError, ValueError):
            self.bg_opacity = 78
        self.outline = bool(self.outline)
        self.always_on_top = bool(self.always_on_top)
        self.locked = bool(self.locked)
        self.ncm_read_progress = bool(self.ncm_read_progress)
        low_off, high_off = self.GLOBAL_OFFSET_RANGE
        try:
            self.global_offset_ms = max(low_off, min(high_off, int(self.global_offset_ms)))
        except (TypeError, ValueError):
            self.global_offset_ms = 0
        # 颜色只接受 #RRGGBB 这种格式，不合法就回默认
        for name in ("current_color", "next_color", "translation_color", "ruby_color"):
            value = getattr(self, name)
            if not isinstance(value, str) or not _is_hex_color(value):
                setattr(self, name, Settings().__dict__[name])
        # 字体名必须是非空字符串（空字体名会让 Qt 报错）
        for name in ("lyric_font", "translation_font"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                setattr(self, name, "Yu Gothic UI")
        # 枚举值写错就退回默认，别让界面变成未知状态
        if self.layout_mode not in self.LAYOUT_MODES:
            self.layout_mode = "double"
        if self.align not in self.ALIGNS:
            self.align = "center"
        if self.orientation not in self.ORIENTATIONS:
            self.orientation = "horizontal"
        if self.secondary_content not in self.SECONDARY_MODES:
            self.secondary_content = "translation"
        # 旧测试版可能保存过 romaji，取消这一档后按最接近的平假名处理
        if self.katakana_mode == "romaji":
            self.katakana_mode = "hiragana"
        if self.katakana_mode not in self.KATAKANA_MODES:
            self.katakana_mode = "off"
        # 窗口位置/尺寸：位置允许为负（副屏在主屏左侧时坐标是负的），
        # 尺寸必须是非负整数，0 表示"没设置过"
        for name in ("win_x", "win_y", "win_w", "win_h"):
            try:
                value = int(getattr(self, name))
            except (TypeError, ValueError):
                value = 0
            setattr(self, name, value if name in ("win_x", "win_y") else max(0, value))
        if self.geo_orientation not in self.ORIENTATIONS:
            self.geo_orientation = ""
        # 快捷键：只接受字符串；空字符串表示"没设置"
        for name in ("hotkey_lock", "hotkey_topmost", "hotkey_visible"):
            value = getattr(self, name, "")
            if not isinstance(value, str):
                setattr(self, name, "")
        # 更新检查：跳过版本号只接受字符串；时间戳只接受非负整数
        if not isinstance(getattr(self, "skipped_update_version", ""), str):
            self.skipped_update_version = ""
        try:
            self.last_update_check = max(0, int(self.last_update_check))
        except (TypeError, ValueError):
            self.last_update_check = 0

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def bg_alpha(self) -> int:
        """把 0~100 的不透明度换算成 Qt 用的 0~255。"""
        return int(self.bg_opacity * 255 / 100)


def _is_hex_color(text: str) -> bool:
    """检查是不是 #RRGGBB 格式。"""
    if len(text) != 7 or not text.startswith("#"):
        return False
    try:
        int(text[1:], 16)
    except ValueError:
        return False
    return True


def load_settings() -> Settings:
    """读设置。文件不存在、坏掉、缺字段都退回默认值，保证程序一定能启动。"""
    settings = Settings()
    if not os.path.exists(SETTINGS_PATH):
        return settings

    try:
        with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception:
        return settings

    if not isinstance(raw, dict):
        return settings

    # 只取我们认识的字段，多余的忽略（防止旧版本文件带来奇怪的东西）
    known = {f.name for f in fields(Settings)}
    for key, value in raw.items():
        if key in known:
            setattr(settings, key, value)

    # 旧版本用 show_translation（勾选/不勾选）控制中文翻译：
    # 升级时转成新的三档「副行内容」，不勾选就是"无副行"。
    if "secondary_content" not in raw:
        settings.secondary_content = (
            "translation" if raw.get("show_translation", True) else "none"
        )

    # 旧版本用 text_color 表示唯一的歌词颜色：升级时把它沿用给"当前行"和"待唱行"，
    # 免得用户升级后颜色突然变回默认白。
    legacy = raw.get("text_color")
    if isinstance(legacy, str) and _is_hex_color(legacy):
        if "current_color" not in raw:
            settings.current_color = legacy
        if "next_color" not in raw:
            settings.next_color = legacy

    # 最后再兜一层：即使以后新增的字段忘了做类型检查，
    # 也宁可回到默认设置，不让启动过程直接崩掉。
    try:
        settings.clamp()
    except Exception as exc:
        print(f"[设置] 读取到异常值，已回退默认设置：{exc}", flush=True)
        return Settings()
    return settings


def save_settings(settings: Settings):
    """把设置写回磁盘。失败也不抛异常——设置存不下不该影响看歌词。

    写法说明：先写临时文件，再用 os.replace 原子替换。
    这样即使写到一半程序崩溃/断电，原来的 settings.json 还是完整的，
    不会出现"文件被截断，下次启动全部设置丢失"的情况。
    """
    tmp_path = ""
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(
            prefix="settings-", suffix=".tmp", dir=DATA_DIR)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(settings.to_dict(), f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, SETTINGS_PATH)
        tmp_path = ""
    except Exception as exc:
        print(f"[设置] 保存失败：{exc}", flush=True)
    finally:
        # 失败时把临时文件清掉，别在 data 目录里堆垃圾
        if tmp_path:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
