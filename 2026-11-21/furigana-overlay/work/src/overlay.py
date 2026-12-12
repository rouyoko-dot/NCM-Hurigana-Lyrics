# -*- coding: utf-8 -*-
"""
覆盖层窗口：一条浮在所有窗口上面的歌词条。

按使用者的要求，这一版**只显示歌词**：
顶部那行"状态 + 歌名 + 歌手"已经去掉（状态改在托盘提示和调试面板里看）。

可调项（由 settings.py 提供）：
- 字号倍率、正文颜色、注音颜色、背景不透明度、中文翻译开关。

几个容易翻车的点：
- 无边框 + 透明背景（少一个属性就会出现黑底方块）；
- 解锁时可交互、上锁后完全点击穿透；
- 不抢焦点；
- DPI 与字号缩放；
- 注音画在基字上方，每行都要预留注音高度。
"""

import math
import time

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QTimer, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetricsF,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QApplication, QWidget

import ruby_layout
import settings as settings_store
import win_utils

# 屏幕上一屏显示几行歌词（和 main.py 里的 LINES_PER_PAGE 保持一致）
VISIBLE_ROWS = 2

# 中文翻译的字号 = 日文原文的 75%（用户指定的比例）
TRANSLATION_FONT_RATIO = 0.75

# ---- 超长歌词的"跟着演唱进度平移"参数 ----
# 任何一行都不允许折行：放不下时按这一句的演唱时长缓慢平移，
# 唱到前半句看前半、唱到后半句看后半（横排从左到右，竖排从上到下）。
# 进度由 main 每拍传过来，覆盖层只负责按进度贴图；这里只控制动画帧率。
MARQUEE_FPS = 30                 # 只在需要平移时启动的动画帧率

# ---- ± 按钮长按微调 ----
# 短按（不到 OFFSET_HOLD_ENTER_MS）仍然是 ±500ms；
# 按住超过这个时间进入微调：每 OFFSET_HOLD_STEP_MS 发一次 ±OFFSET_HOLD_STEP_DELTA。
OFFSET_HOLD_ENTER_MS = 500
OFFSET_HOLD_STEP_MS = 100
OFFSET_HOLD_STEP_DELTA = 100

# ---- 偏移值提示 ----
# 点一次 ± 后显示约 1.3 秒，再用 250ms 淡出；只画在调整菜单栏下方的空白带，
# 不参与歌词排版，所以不会推动文字。
OFFSET_HINT_HOLD_MS = 1300
OFFSET_HINT_FADE_MS = 250
OFFSET_HINT_TICK_MS = 40

# ---- 锁定态解锁按钮 ----
# 鼠标停在歌词条上要满 1 秒，解锁按钮才浮现（避免鼠标只是路过就弹出来）；
# 移走时仍然立刻淡出，不额外等待。
UNLOCK_HOVER_DELAY_S = 1.0


class OverlayWindow(QWidget):
    """半透明置顶歌词条（纯歌词）。"""

    # 用户在歌词上右键了某个词：参数是
    # (整词原文, 当前读音, 行号, 该词在本行第几次出现[从 0 开始])。
    # 行号和出现序号用来支持"只改这一处"的读音（同一个词不同位置读法不同）。
    # 覆盖层只负责"告诉我点了哪个词"，改读音、存盘、重绘都由 main 里的 App 处理，
    # 这样界面和业务逻辑分开，覆盖层不需要知道纠错库的存在。
    word_edit_requested = Signal(str, str, int, int)

    # 右键一个"没有注音"的汉字：参数是
    # (行号, 整行原文, 汉字, 该汉字在这一行第几次出现[从 0 开始])。
    manual_ruby_requested = Signal(int, str, str, int)

    # 用户在罗马音副行上右键：只发"要改这一行"，具体改哪一行/怎么存由 main 决定。
    romaji_edit_requested = Signal()

    # 拖动/缩放结束：位置、尺寸、字号都写回设置了，通知 main 存盘 + 打日志。
    # 拖动过程中每帧都发会频繁写盘，所以只在鼠标松开时发一次。
    layout_committed = Signal()

    # ---- 顶部调整菜单栏 ----
    # 覆盖层只负责"用户点了哪个按钮"，具体做什么交给 main：
    # 这样选句、时间偏移、复位、菜单、锁定、隐藏都能复用 main 里已有的逻辑。
    # ♪（仅左键）：打开「跳到这一句」选句窗。
    # 参数是 ♪ 按钮的全局矩形（QRect），main 用它决定弹窗放在音符左边还是右边。
    line_picker_requested = Signal(object)
    offset_step_requested = Signal(int)        # -0.5s / +0.5s：毫秒
    offset_fine_step_requested = Signal(int)   # 长按微调：每次 ±100ms
    offset_reset_requested = Signal()          # 复位：清掉本曲偏移（不动秒表/整体补偿）
    settings_menu_requested = Signal(object)   # ⚙：齿轮菜单（参数是屏幕坐标 QPoint）
    play_pause_requested = Signal()             # ▶/⏸：同一个按钮位，点击发一次切换键
    lock_requested = Signal()                  # 🔒：上锁
    unlock_requested = Signal()                # 🔓：锁定态悬停点击解锁（步骤 3 接线）
    hide_requested = Signal()                  # ✕：隐藏歌词条

    def __init__(self, settings):
        flags = (
            Qt.WindowType.FramelessWindowHint           # 无边框、无标题栏
            | Qt.WindowType.WindowStaysOnTopHint        # 永远置顶
            | Qt.WindowType.Tool                        # 不进任务栏、不进 Alt+Tab
            | Qt.WindowType.WindowDoesNotAcceptFocus    # 点击不抢焦点
            # 注意：这里**故意不用** Qt.WindowTransparentForInput。
            # 用了之后 Qt 会把"透明输入"记在窗口自己的状态里，运行时再改
            # WS_EX_TRANSPARENT 也收不到鼠标（实测右键完全没反应）。
            # 改为只用下面的 Win32 样式位控制点击穿透，上锁/解锁都生效。
        )
        super().__init__(None, flags)

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)

        self.settings = settings

        # ---- 锁定 / 拖动 / 缩放 ----
        # 解锁时窗口可以接收鼠标（拖动、缩放、右键改读音）；
        # 上锁后完全点击穿透，鼠标事件直接落到下面的窗口。
        # 拖动过程中只改窗口几何，不写盘；松手时才把位置/尺寸/字号存进设置。
        self._locked = False
        self._dragging = False
        self._resize_corner = ""      # "tl"/"tr"/"bl"/"br"，空 = 没在缩放
        self._press_global = None     # 按下时的屏幕坐标
        self._press_rect = None       # 按下时的窗口几何（全局坐标）
        self._press_base_px = 0       # 按下时的字号（缩放按"原字号 × 比例"算，避免累积误差）
        self.setMouseTracking(True)   # 不按键也要收到鼠标移动，才能变角柄光标

        # ---- 顶部调整菜单栏 ----
        # 鼠标进入歌词条 → 淡入；移出约 1 秒后淡出。锁定时永远不显示。
        # 淡入淡出用一个 33ms 的定时器推进透明度，避免硬切造成闪烁。
        self._bar_alpha = 0.0
        self._bar_target = 0.0
        self._bar_hide_at = None
        self._bar_hover = ""
        self._pressed_bar = ""   # 按下时命中的按钮（松开才真正执行，避免锁定瞬间误点下层）
        # 播放/暂停按钮的图标状态：True=播放中（画 ⏸）/ False=暂停或未知（画 ▶）。
        # 由 main 每 250ms 按音频判定调用 set_play_state() 刷新；点击时先乐观翻转。
        self._play_state = False
        self._bar_timer = QTimer(self)
        self._bar_timer.setInterval(33)
        self._bar_timer.timeout.connect(self._tick_bar)

        # ---- 0% 背景的悬停提示 ----
        # 用户把背景不透明度调到 0% 时，鼠标移到某一行文字的范围内，
        # 临时把背景淡到 50%，移出再淡回 0%。
        # 这里只是"画的时候用的临时值"，绝不写回 settings.json。
        # _hover_zones 记录每一行文字的实际矩形（横排=横向范围，竖排=纵向范围），
        # 每次重绘都会重建，所以字号/对齐/平移变化后判定仍然准确。
        self._bg_hover_alpha = 0.0
        self._bg_hover_target = 0.0
        # 是否已经"浮现"：进球文字或调整菜单栏后置为 True；
        # 之后只要鼠标还在窗口里（含四角、条内空白）就一直保持，
        # 只有移出整个窗口、锁定或拖动松手后才复位。
        self._bg_hover_sticky = False
        self._hover_zones = []
        # 0% 背景时窗口大部分像素是透明的，Windows 的逐像素 alpha 命中会让
        # 空白处的鼠标消息直接穿透（词与词之间的空隙也收不到移动事件）。
        # 所以额外用一个 100ms 的轮询读取系统光标位置来判定悬停，
        # 只在"可见 + 解锁 + 背景 0%"时运行，开销可以忽略。
        self._hover_poll = QTimer(self)
        self._hover_poll.setInterval(100)
        self._hover_poll.timeout.connect(self._poll_hover)

        # ---- 锁定态悬停探测（浮现解锁按钮）----
        # 上锁后窗口完全点击穿透，enterEvent / mouseMoveEvent 全部收不到，
        # 只能像 0% 背景那样主动轮询系统光标位置。
        # 注意：现有 _hover_poll 的 _sync_hover_poll 明确排除 _locked，
        # 所以这里单独用一个定时器，只在 "可见 + 锁定" 时运行。
        # 本步骤只做探测 + 绘制；点击解锁在步骤 3 接 unlock_requested。
        self._lock_hover_active = False   # 光标是否在歌词条矩形内
        self._unlock_hover = False        # 光标是否悬在解锁按钮上
        self._unlock_alpha = 0.0          # 解锁按钮当前透明度（淡入淡出）
        self._unlock_target = 0.0
        # 光标是什么时候进入歌词条的（monotonic 秒）；离开立刻清空。
        # 用它判断"已经悬停够 1 秒没有"：不到 1 秒不浮现解锁按钮。
        self._lock_hover_since = None
        # 光标压在解锁按钮上时，临时解除穿透以便接收点击；离开立刻恢复。
        # 这样歌词其余区域在锁定态始终穿透，只有那一小块按钮会短暂拦截点击。
        self._unlock_click_armed = False
        # 左键按下边沿检测：锁定态穿透时 mousePressEvent 收不到，
        # 用 GetAsyncKeyState 轮询，"上次未按 + 这次按下"才算一次点击。
        self._unlock_prev_down = False
        # 解锁态调整菜单栏的上锁按钮兜底：同样用全局读键轮询，
        # 避免悬停菜单淡入时序/命中问题导致 🔒 点不下去。lock_overlay 幂等，
        # 与 mouseRelease 的正常路径重复触发也只会真正上锁一次。
        self._bar_prev_down = False
        self._lock_hover_poll = QTimer(self)
        # 40ms 而非 100ms：点击检测靠读全局左键状态的边沿，间隔太大可能漏掉
        # 快速点击（按下时长短于两次采样间隔）。40ms 只在锁定+可见时运行，
        # 读一次光标/按键开销可忽略，能明显提高捕获率。
        self._lock_hover_poll.setInterval(40)
        self._lock_hover_poll.timeout.connect(self._poll_lock_hover)
        # 淡入淡出用独立的 33ms 节拍，避免复用 _bar_timer 时与菜单栏状态互相干扰
        self._unlock_timer = QTimer(self)
        self._unlock_timer.setInterval(33)
        self._unlock_timer.timeout.connect(self._tick_unlock)

        # ---- ± 按钮长按微调 ----
        # 按下先等 OFFSET_HOLD_ENTER_MS；到时间还没松开才进入微调。
        # 这样短按不会先跳 0.5s 再跳 0.1s，观感是"按多久、走多少"。
        self._hold_target = ""       # "minus" / "plus"
        self._hold_active = False    # 是否已经进入微调
        self._hold_enter_timer = QTimer(self)
        self._hold_enter_timer.setSingleShot(True)
        self._hold_enter_timer.setInterval(OFFSET_HOLD_ENTER_MS)
        self._hold_enter_timer.timeout.connect(self._begin_hold_adjust)
        self._hold_step_timer = QTimer(self)
        self._hold_step_timer.setInterval(OFFSET_HOLD_STEP_MS)
        self._hold_step_timer.timeout.connect(self._hold_step)

        # ---- 条内轻提示（偏移值 / 对准结果 / 操作引导）----
        # 显示时不改任何布局尺寸，只在调整菜单栏下方的空白带画一行小字，
        # 到时间自动淡出，不需要用户点任何"关闭"。
        self._offset_hint_text = ""
        self._offset_hint_alpha = 0.0
        self._offset_hint_hide_at = 0.0
        # True = 成功类提示（文字带绿色 + ✓），False = 普通提示（白字）
        self._offset_hint_ok = False
        self._offset_hint_timer = QTimer(self)
        self._offset_hint_timer.setInterval(OFFSET_HINT_TICK_MS)
        self._offset_hint_timer.timeout.connect(self._tick_offset_hint)

        # 歌词与注音：furigana.AnnotatedLine 列表
        # 显示规则改成"固定槽位"后，一次只摆两行：slot0=上行，slot1=下行。
        # 哪一行放进哪个槽由 main 决定（按行号奇偶/是否翻译），这里只负责画。
        self._slot0 = None
        self._slot1 = None
        self._current_slot = 0
        self._lyric_hint = "尚未载入歌词"

        # 最近一次绘制时每个"词"占的矩形：[(QRectF, 词, 读音), ...]
        # 右键命中靠它。每次重绘都会重建（字号、换行一变，位置就变了）。
        self._hit_units = []
        # 手动补读音的"单字命中区"：[(矩形, 汉字, 出现序号, 行号, 行文本, 当前读音)]
        # 只记录没有整词注音的字；已经有注音的词仍走 word_edit_requested。
        self._manual_hits = []
        # 罗马音副行的整行命中区：右键它 → 修改本行罗马音
        self._romaji_hits = []

        # 字号（reposition 里按屏幕缩放 + 用户倍率算出来）
        self._scale = 1.0
        self._base_px = 34
        self._ruby_px = 18
        self._fm_cache = {}

        # ---- 超长行的平移状态 ----
        # {槽位: {"progress": 0~1, "rate": 每秒进度, "set_at": 收到进度的时刻}}
        # 进度由 main 按"这一句唱到几成"给出；两次刷新之间用 rate 平滑外推。
        # 不溢出时完全用不到，定时器也不会开。
        self._line_progress = {0: None, 1: None}
        self._overflowing = False     # 本帧有没有需要平移的行
        self._motion_paused = False   # 播放暂停时冻结平移（省电）
        self._line_cache = {}         # 排版结果缓存，避免动画每帧重算
        self._marquee_timer = QTimer(self)
        self._marquee_timer.setInterval(max(16, int(1000 / MARQUEE_FPS)))
        self._marquee_timer.timeout.connect(self.update)

        self.setWindowTitle("网易云振假名桌面歌词")
        self.reposition()
        # 默认解锁（和网易云桌面歌词一致：悬停能出调整菜单栏、可拖动）。
        # 用 Win32 样式位实现点击穿透，上锁/解锁运行时切换，不重建窗口。
        self.set_locked(False)

    # ------------------------------------------------------------------
    # 字体与测量
    # ------------------------------------------------------------------
    def _ui_family(self) -> str:
        """中文提示用的字体族（和 _make_ui_font 保持一致）。"""
        return self.settings.translation_font or "Microsoft YaHei UI"

    def _make_ui_font(self, px: int) -> QFont:
        """歌词条里的中文提示用字体（"已启动，等待网易云播放…" 这类）。

        为什么不用歌词字体：歌词字体是日文字体（默认 Yu Gothic UI），
        中文提示里的字形日文字体没有，Qt 会去加载整套餐回退字体，
        实测让工作集多约 140MB。中文提示改用翻译字体（默认微软雅黑）就只占几 MB。
        """
        name = self._ui_family()
        font = QFont()
        font.setFamilies([name])
        font.setPixelSize(max(8, px))
        return font

    def _make_font(self, px: int, weight=QFont.Weight.Normal, family=None) -> QFont:
        """按"像素"建字体。

        这里**只用用户选的一个字体族**，绝不在 setFamilies 里追加日文兜底字体。
        实测（Windows + DirectWrite）：字体族列表一旦超过 1 个，Qt 会把整套
        字体回退集合加载进来，常驻多约 140MB 工作集；只留一个族只要几 MB。
        Qt6 自己会为缺失字形做逐字回退（实测 Arial 也能正常显示日文），
        所以单字体族既省内存，也不会出现"整行方框"。
        """
        name = family or self.settings.lyric_font
        font = QFont()
        font.setFamilies([name])
        font.setPixelSize(max(8, px))
        font.setWeight(weight)
        return font

    def _metrics(self, px: int, family=None) -> QFontMetricsF:
        # 缓存键要带字体名：中文字体和日文字体的度量不一样，不能混用
        key = (px, family or self.settings.lyric_font)
        if key not in self._fm_cache:
            self._fm_cache[key] = QFontMetricsF(self._make_font(px, family=key[1]))
        return self._fm_cache[key]

    def _measure(self, text: str, px: int, family=None) -> float:
        """量一段文字多宽（给排版模块用）。"""
        return self._metrics(px, family).horizontalAdvance(text)

    # ------------------------------------------------------------------
    # 位置与尺寸
    # ------------------------------------------------------------------
    def _layout_metrics(self):
        """返回 (内边距, 单行高度)。绘制与窗口尺寸共用，避免差几像素少一行。"""
        pad = int(26 * self._scale)
        row_h = ruby_layout.row_height(
            self._base_px, self._ruby_px,
            # 用真实字体度量：Yu Gothic UI 的实际行高比字号大不少，
            # 按字号猜会把注音和上一行字脚挤在一起（这次修复的核心）
            base_h=self._metrics(self._base_px).height(),
            ruby_h=self._metrics(self._ruby_px).height(),
        )
        return pad, row_h

    # ------------------------------------------------------------------
    # 顶部调整菜单栏的几何
    # ------------------------------------------------------------------
    def _bar_height(self) -> int:
        """调整菜单栏高度（跟着屏幕缩放走；至少 34，保证命中区域够大）。"""
        return max(34, int(26 * self._scale))

    def _bar_band_height(self) -> int:
        """调整菜单栏占用的整条高度（含上下留白），歌词从这条下面开始，不会被压住。

        按钮实际占 y = 6*scale ~ (6*scale + _bar_height)。这里给出恰好容下
        按钮条带的最小高度，歌词紧贴其下方，避免按钮与歌词之间空一大块。
        """
        return int(6 * self._scale) + self._bar_height() + int(2 * self._scale)

    def _content_top(self, pad: float) -> float:
        """歌词内容的起始 y：紧贴顶部调整菜单栏下方，不再叠加整个 pad。

        旧版是 pad + bar_band（pad≈26 让歌词被顶得很低，按钮与歌词间空隙大）。
        现在只留一个很小的顶部呼吸位 bar_band + 2*scale，左右边距仍用 pad。
        """
        return self._bar_band_height() + int(2 * self._scale)

    def _bar_band_zone(self) -> QRectF:
        """调整菜单栏的整条悬停范围（只在 0% 背景的临时提示里用到）。

        横向铺满整条窗口，纵向从顶部到歌词内容起始线：
        鼠标压在任意一个按钮上、或压在这条带的空白处，都算"在调整菜单栏上"。
        """
        pad, _row_h = self._layout_metrics()
        return QRectF(0.0, 0.0, float(self.width()), self._content_top(pad))

    def set_play_state(self, playing):
        """更新播放状态，只影响 ▶/⏸ 图标，不触发任何媒体操作。

        playing=True → 画 ⏸（正在播放，点一下是暂停）；
        playing=False / None → 画 ▶（暂停或状态未知，点一下是播放）。
        """
        state = bool(playing) if playing is not None else False
        if state != self._play_state:
            self._play_state = state
            self.update()

    def flip_play_state(self):
        """点击播放/暂停按钮后先乐观翻转图标，给用户即时反馈。

        真实状态由 main 的 250ms 音频轮询在下一拍校正（如果媒体键没被响应，
        图标会在一瞬间后自己复原）。
        """
        self._play_state = not self._play_state
        self.update()

    def _bar_text_font(self) -> QFont:
        """±0.5s 文字按钮用的字体：测量宽度和实际绘制必须共用这一套参数。"""
        font = QFont("Segoe UI")
        # ±0.5s 是文字按钮，用户要求比图标粗一点：字号略增、字重 Bold
        font.setPixelSize(max(13, int(self._bar_height() * 0.50)))
        font.setWeight(QFont.Weight.Bold)
        return font

    def _bar_text_slot_width(self) -> float:
        """±0.5s 文字按钮需要的槽位宽度：两段文字取更宽的 + 左右最小内边距。

        这两个按钮是文字而不是图标，等宽槽位（36px）装不下 "−0.5s"，
        末尾的 s 会被裁掉，所以单独按实测文字宽度放宽。
        """
        fm = QFontMetricsF(self._bar_text_font())
        widest = max(fm.horizontalAdvance("−0.5s"), fm.horizontalAdvance("+0.5s"))
        pad = max(5.0, 2.0 * self._scale)   # 左右各留一点，别让字贴边
        return widest + pad * 2

    def _bar_button_rects(self):
        """返回 [(按钮名, 矩形), ...]，按从左到右的顺序。

        整排按背景宽度水平居中；图标按钮用等宽的"槽位"，
        ±0.5s 两个文字按钮按文字实际宽度单独放宽，其余间距保持紧凑规格。
        槽位只是命中区域，不画底色；窗口太窄时整体等比缩小。
        """
        # 8 项：♪ / ▶⏸播放暂停 / −0.5s / 复位 / +0.5s / ⚙ / 🔒 / ✕
        # 播放/暂停共用一个按钮位：暂停时画 ▶、播放中画 ⏸（图标由 set_play_state 驱动）。
        names = ("align", "playpause", "minus", "reset", "plus", "menu",
                 "lock", "hide")
        band_h = self._bar_height()
        # 紧凑规格（用户两次要求收紧）：槽位 1.05×条高、间距 0.10×条高。
        # 注意：图标大小取 min(槽位宽, 条高)*0.60，条高固定 34 时图标不随槽位变窄，
        # 所以整排更紧凑但图标不会糊成一小团。
        slot = max(36.0, band_h * 1.05)   # 图标按钮的槽位宽
        gap = max(3.0, band_h * 0.10)
        text_slot = max(slot, self._bar_text_slot_width())   # 文字按钮单独放宽

        def widths(_slot, _text_slot):
            return [_text_slot if n in ("minus", "plus") else _slot for n in names]

        sizes = widths(slot, text_slot)
        total = sum(sizes) + gap * (len(names) - 1)
        avail = max(40.0, self.width() - 16 * self._scale)
        scale = min(1.0, avail / total)
        if scale < 1.0:
            # 窗口太窄时整体缩小图标槽位和间距；文字按钮最多缩到"文字 + 最小内边距"，
            # 否则又会把字裁掉（宁可稍微挤一点，也不能显示不全）。
            slot *= scale
            gap *= scale
            text_slot = max(self._bar_text_slot_width(), text_slot * scale)
            sizes = widths(slot, text_slot)
            total = sum(sizes) + gap * (len(names) - 1)

        x = (self.width() - total) / 2.0
        y = float(int(6 * self._scale))
        rects = []
        for name, w in zip(names, sizes):
            rects.append((name, QRectF(x, y, w, band_h)))
            x += w + gap
        return rects

    def _screen_geo(self):
        screen = self.screen() or QApplication.primaryScreen()
        return screen.availableGeometry()

    @staticmethod
    def _rect_on_any_screen(x, y, w, h) -> bool:
        """窗口矩形和任意一块屏幕是否存在可见交集。

        用途：换显示器、分辨率变小或多人共用 settings.json 后，
        保存的窗口位置可能整块落在屏幕外，表现就是"启动后什么都没出现"。
        """
        rect = QRect(int(x), int(y), int(w), int(h))
        for screen in QApplication.screens():
            if screen.availableGeometry().intersects(rect):
                return True
        return False

    def _scale_for(self, geo) -> float:
        """以 1920 宽为基准的屏幕缩放（高 DPI 下字要大一些）。"""
        return max(1.0, min(2.0, geo.width() / 1920.0))

    def _base_from_font_scale(self) -> int:
        """设置里的字号倍率 → 实际像素字号。"""
        return max(14, int(34 * self._scale * self.settings.font_scale))

    def min_size(self):
        """窗口能缩到的最小尺寸（至少放得下一行字，防止拖成 0 字）。"""
        pad = int(26 * self._scale)
        base = max(14, int(34 * self._scale * settings_store.Settings.FONT_SCALE_RANGE[0]))
        ruby = max(9, int(base * ruby_layout.RUBY_RATIO))
        if self.settings.orientation == "vertical":
            cell = base * 1.06
            col_w = cell + self._ruby_box_w(ruby) + base * 0.18
            col_gap = base * 0.45
            return (int(pad * 2 + col_w * 2 + col_gap) + 2,
                    int(pad * 2 + self._bar_band_height() + base * 4))
        row_h = ruby_layout.row_height(
            base, ruby,
            base_h=self._metrics(base).height(),
            ruby_h=self._metrics(ruby).height(),
        )
        # 与 _auto_size 同一套紧凑公式，避免 min_size 反而把窗口撑大
        return (int(pad * 2 + base * 8) + 2,
                int(self._content_top(pad) + row_h * 2
                    + ruby_layout.line_gap(base) + int(14 * self._scale)) + 2)

    def _content_height_need(self) -> int:
        """横排时"两行歌词 + 注音 + 底部留白"真正需要的高度。

        用于兜底：用户把窗口拖矮（或从旧版本带来一个偏矮的尺寸）后，
        第二排会被窗口底边裁掉。这里按当前字号算一遍，矮了就自动长回去。
        竖排返回 0（不参与这个兜底）。
        """
        if self.settings.orientation != "horizontal":
            return 0
        pad, row_h = self._layout_metrics()
        return int(self._content_top(pad) + row_h * VISIBLE_ROWS
                   + ruby_layout.line_gap(self._base_px)
                   + int(14 * self._scale)) + 2

    def resizeEvent(self, event):
        """窗口尺寸变化后检查：高度不够放下两排时自动补高。"""
        super().resizeEvent(event)
        need = self._content_height_need()
        if need and self.height() < need:
            print(
                f"[排版] 窗口高度 {self.height()}px 不足以放下两排，"
                f"已自动补到 {need}px",
                flush=True,
            )
            self.setGeometry(self.x(), self.y(), self.width(), need)

    def _auto_size(self, base_px: int, geo):
        """按字号算"刚好装下内容"的窗口尺寸。

        横排：宽度取屏幕的 66%，高度按两行算；
        竖排：高度取屏幕的 90%，宽度至少能放下两列，且不小于屏幕的 24%
        （留一点余量，左/中/右对齐才有可见差别）。
        """
        pad = int(26 * self._scale)
        ruby_px = max(9, int(base_px * ruby_layout.RUBY_RATIO))
        if self.settings.orientation == "vertical":
            height = int(geo.height() * 0.90)
            cell = base_px * 1.06
            col_w = cell + self._ruby_box_w(ruby_px) + base_px * 0.18
            col_gap = base_px * 0.45
            block_w = col_w * 2 + col_gap
            width = max(int(geo.width() * 0.24), int(pad * 2 + block_w) + 2)
        else:
            width = int(geo.width() * 0.66)
            # 行高按真实字体度量算：正文行高 + 注音行高（+ 行间空隙）
            row_h = ruby_layout.row_height(
                base_px, ruby_px,
                base_h=self._metrics(base_px).height(),
                ruby_h=self._metrics(ruby_px).height(),
            )
            gap = ruby_layout.line_gap(base_px)
            # 高度贴合实际内容：顶部 content_top（按钮条带紧贴歌词）
            # + 两行行高 + 行间空隙 + 一个底部小留白。
            # 旧版用 pad*2 造成底部一大块空白，这里收紧底部留白。
            bottom_pad = int(14 * self._scale)
            height = math.ceil(self._content_top(pad)
                               + row_h * VISIBLE_ROWS
                               + gap * (VISIBLE_ROWS - 1)
                               + bottom_pad) + 2
        return width, height

    def reposition(self, fit_to_font: bool = False):
        """按屏幕大小 + 用户字号倍率 + 上次拖动的位置，重算字号与窗口尺寸。

        三种来源的优先级：
        1. fit_to_font=True（设置里改了字号/方向）：按新字号重新算尺寸，左上角不动；
        2. 设置里存过窗口几何且方向一致：原样恢复（重启后位置/尺寸都还在）；
        3. 其它：按屏幕自动摆放。

        横排和竖排的尺寸不能混用：横排是矮条、竖排是长条，
        切换方向时会自动重算，不会把矮条硬拉成长条。
        """
        geo = self._screen_geo()
        self._scale = self._scale_for(geo)
        base_px = self._base_from_font_scale()
        ruby_px = max(9, int(base_px * ruby_layout.RUBY_RATIO))
        s = self.settings
        saved = (s.win_w > 0 and s.win_h > 0
                 and s.geo_orientation == s.orientation)

        if saved and not fit_to_font:
            width, height = s.win_w, s.win_h
            x, y = s.win_x, s.win_y
        else:
            width, height = self._auto_size(base_px, geo)
            keep_pos = (fit_to_font and self.isVisible()
                        and s.geo_orientation == s.orientation)
            if keep_pos:
                # 用户只是改字号：保留当前左上角，别让窗口整条跳走
                # （换了方向则照常按屏幕重新摆放，免得矮条/长条互相套用位置）
                x, y = self.x(), self.y()
            elif s.orientation == "vertical":
                x = geo.x() + (geo.width() - width) // 2
                y = geo.y() + int(geo.height() * 0.04)
            else:
                x = geo.x() + (geo.width() - width) // 2
                y = geo.y() + int(geo.height() * 0.10)

        # 旧版本保存的窗口高度可能装不下"顶部调整菜单栏 + 两行字"，
        # 这里兜底放大到最小尺寸，避免底部歌词被裁掉。
        min_w, min_h = self.min_size()
        width = max(width, min_w)
        height = max(height, min_h)
        # 横排：高度按当前字号的内容量"贴合"，不再被历史保存的大高度撑着。
        # 用户反馈底部空白太多（旧 win_h=323，内容其实只要 ~200 出头），
        # 所以直接采用 auto_size 的内容高度；宽度/位置仍沿用保存值，
        # 这样用户手动拖宽仍保留，但纵向不再留一大块空白。
        if s.orientation == "horizontal":
            height = self._auto_size(base_px, geo)[1]

        # 兜底：保存的位置整块落在所有屏幕之外时拉回主屏，
        # 否则歌词条会"启动了但屏幕上什么都看不到"。
        if not self._rect_on_any_screen(x, y, width, height):
            x = geo.x() + (geo.width() - width) // 2
            y = geo.y() + int(geo.height() * 0.10)

        self._base_px = base_px
        self._ruby_px = ruby_px
        self.setGeometry(x, y, width, height)
        self._fm_cache.clear()   # 字号变了，缓存的度量作废

        # 把当前几何记进设置：用户之后随便动一下（比如切翻译）就会存盘，
        # 重启后窗口保持原样。
        s.win_x, s.win_y = x, y
        s.win_w, s.win_h = width, height
        s.geo_orientation = s.orientation
        # 打一行排障日志：字号只由"用户倍率 + 屏幕缩放"决定，换歌不会变
        print(f"[排版] {'竖排' if s.orientation == 'vertical' else '横排'} "
              f"字号={base_px}px 窗口={width}x{height}", flush=True)
        # 记下"这一次真正应用的"字号/方向：设置窗口是就地修改同一个对象，
        # 必须在改之前留一份快照，否则判断不出"字号变没变"。
        self._applied_font_scale = float(s.font_scale)
        self._applied_orientation = s.orientation

    def apply_settings(self, settings):
        """设置变化时调用：字号/方向变了才重算窗口尺寸，改颜色不动窗口。"""
        fit = (abs(float(settings.font_scale) - self._applied_font_scale) > 1e-6
               or settings.orientation != self._applied_orientation)
        self.settings = settings
        # 背景不透明度可能刚从 0% 改成别的值：清掉临时提示，避免残留
        self._bg_hover_alpha = 0.0
        self._bg_hover_target = 0.0
        self._bg_hover_sticky = False
        # 只有字号/方向这种"几何相关"的改动才重算窗口。
        # 其它设置（颜色、透明度、片假名模式、副行内容…）只影响画什么，
        # 不能顺手 reposition——那会按屏幕重算尺寸，把用户手动拖好的
        # 背景大小/位置打回默认值。
        if fit:
            self.reposition(fit_to_font=True)
        self.set_always_on_top(settings.always_on_top)
        self._sync_hover_poll()
        self.update()

    def set_always_on_top(self, enabled: bool):
        """歌词置顶开关：直接改窗口层级，不重建窗口。"""
        if int(self.winId()):
            win_utils.set_topmost(int(self.winId()), bool(enabled))

    # ------------------------------------------------------------------
    # 内容更新
    # ------------------------------------------------------------------
    def set_slots(self, slot0, slot1, current_slot: int = 0):
        """摆好两个固定槽位：slot0=上行，slot1=下行（None 表示这一槽留空）。

        固定槽位的好处：换行时只有一槽的内容被替换，另一槽原地不动，
        整条歌词不会随着每一行上移（这是用户明确要求的体感）。
        current_slot 指出哪一槽是"正在唱"的行，用来取播放中颜色。
        """
        # 这一槽换了内容 → 清掉旧的排版缓存（进度由 main 随播放位置持续更新）
        if slot0 is not self._slot0:
            self._line_cache.pop(0, None)
        if slot1 is not self._slot1:
            self._line_cache.pop(1, None)
        self._slot0 = slot0
        self._slot1 = slot1
        self._current_slot = 1 if current_slot == 1 else 0
        self.update()

    def set_line_progress(self, slot0, slot1):
        """告诉覆盖层"两个槽位各自唱到几成"，供超长行按演唱时长平移。

        参数是 (进度 0~1, 这一句的总秒数) 或 None（这一槽不在唱 / 没有时间轴）。
        250ms 一拍的实测进度当锚点，两拍之间按 rate 线性外推，
        这样 30fps 平移不会一顿一顿；暂停时外推停止，文字自然冻在原地。
        """
        now = time.monotonic()
        for slot, info in ((0, slot0), (1, slot1)):
            if info is None:
                self._line_progress[slot] = None
                continue
            progress, duration = info
            # 时长太短会让文字"刷"地跑完，给个下限
            duration = max(0.5, float(duration or 0.0))
            self._line_progress[slot] = {
                "progress": max(0.0, min(1.0, float(progress))),
                "rate": 1.0 / duration,
                "set_at": now,
            }

    def set_motion_paused(self, paused: bool):
        """播放暂停 / 停止时冻结平移（定时器停掉，不占 CPU）。

        进度锚点由 main 每拍更新；暂停时不再外推，文字就停在当前进度，
        恢复播放后从同一进度继续，不需要额外补偿时间。
        """
        paused = bool(paused)
        if paused == self._motion_paused:
            return
        self._motion_paused = paused
        if paused:
            self._marquee_timer.stop()
        else:
            self.update()       # 下一帧绘制时按需重启定时器

    def _marquee_shift(self, slot: int, dist: float) -> float:
        """算出这一槽当前应该平移多少像素（0 = 从开头显示，dist = 到结尾）。

        节奏完全跟着演唱进度：这一句刚开始显示开头，唱完刚好显示结尾，
        不再匀速循环来回。没有时间轴（进度为 None）时保持不动。
        """
        info = self._line_progress.get(slot)
        if info is None:
            return 0.0
        progress = info["progress"]
        if not self._motion_paused:
            progress += (time.monotonic() - info["set_at"]) * info["rate"]
        progress = max(0.0, min(1.0, progress))
        return progress * dist

    def _sync_motion_timer(self):
        """按"本帧有没有溢出 + 有没有暂停 + 进度还没走完"决定动画定时器开/关。"""
        moving = any(
            info is not None and info["progress"] < 0.999
            for info in self._line_progress.values())
        need = self._overflowing and not self._motion_paused and moving
        if need and not self._marquee_timer.isActive():
            self._marquee_timer.start()
        elif not need and self._marquee_timer.isActive():
            self._marquee_timer.stop()

    def set_lyric_hint(self, text: str):
        self._lyric_hint = text
        self.update()

    # ------------------------------------------------------------------
    # 锁定开关
    # ------------------------------------------------------------------
    def set_locked(self, locked: bool):
        """上锁 / 解锁。

        - 上锁：窗口完全点击穿透，鼠标点到的是下面的窗口；
          同时清掉拖动/缩放状态和悬停光标，免得解锁后残留。
        - 解锁：窗口能接收鼠标，可以拖动、缩放、右键改读音。
        """
        self._locked = bool(locked)
        # 锁定/解锁切换时，把两套"上一次左键状态"都同步成当前真实值，
        # 避免切换瞬间残留的旧边沿被另一条轮询路径误判成一次新点击。
        cur_down = win_utils.is_left_button_down()
        self._unlock_prev_down = cur_down
        self._bar_prev_down = cur_down
        if self._locked:
            self._dragging = False
            self._resize_corner = ""
            self._press_global = None
            self._press_rect = None
            # 上锁后调整菜单栏立刻消失，并且不再响应任何鼠标悬停
            self._bar_alpha = 0.0
            self._bar_target = 0.0
            self._bar_hide_at = None
            self._bar_hover = ""
            self._pressed_bar = ""
            self._stop_hold()
            self._bar_timer.stop()
            # 锁定后背景悬停提示必须立刻归零，不能留下半透明背景
            self._bg_hover_alpha = 0.0
            self._bg_hover_target = 0.0
            self._bg_hover_sticky = False
            # 锁定：解锁按钮状态清零，由下面 _sync_lock_hover_poll 启动探测
            self._reset_unlock_button()
            self.unsetCursor()
        win_utils.set_click_through(int(self.winId()), self._locked)
        # 从托盘解锁时鼠标很可能已经停在歌词条上：主动把调整菜单栏淡入，
        # 不必等用户先移出去再移回来。背景提示也同样按当前位置算一次。
        if not self._locked and self.isVisible() \
                and self.rect().contains(self.mapFromGlobal(QCursor.pos())):
            self._show_bar()
            self._update_bg_hover(self.mapFromGlobal(QCursor.pos()))
        self._sync_hover_poll()
        self._sync_lock_hover_poll()
        self.update()

    def is_locked(self) -> bool:
        return self._locked

    # ------------------------------------------------------------------
    # 绘制
    # ------------------------------------------------------------------
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        # 每次重绘都重新记录右键命中区（位置随字号/平移变化，旧记录必须丢掉）
        self._hit_units = []
        self._manual_hits = []
        self._romaji_hits = []
        # 同样重建"文字悬停范围"，供 0% 背景的临时提示使用
        self._hover_zones = []
        # 本帧先假设没有超长行；画的时候发现溢出会置 True
        self._overflowing = False

        pad, _row_h = self._layout_metrics()
        rect = QRectF(self.rect()).adjusted(2, 2, -2, -2)

        # 1) 背景：不透明度由设置决定；调到 0 就完全不画，只剩文字。
        #    0% 时如果鼠标正悬在歌词文字上，临时淡入到 50%（只影响这一帧的绘制，
        #    不改设置、不写盘），移出后由定时器淡回 0。
        alpha = self.settings.bg_alpha
        if alpha <= 0 and not self._locked and self._bg_hover_alpha > 0.01:
            alpha = int(round(128 * self._bg_hover_alpha))   # 50% ≈ 128
        # 解锁时先铺满整个窗口一层 alpha=1 的"隐形底"。
        # 原因：Windows 对分层窗口里 alpha=0 的像素会让鼠标直接穿透，
        # 四角缩放区、空白拖动区、光标跟随就全都收不到鼠标事件了。
        # 必须铺满整块矩形（不能用圆角/内缩）：圆角外侧的像素仍是透明，
        # 鼠标压在最角上那几像素还是会穿透。
        # 1/255 的黑色肉眼看不出来，但足以让整块窗口接住鼠标。
        # 上锁时不铺，保持完全穿透。
        if not self._locked:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(0, 0, 0, 1))
            painter.drawRect(self.rect())
        if alpha > 0:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(0, 0, 0, alpha))
            painter.drawRoundedRect(rect, 18, 18)

        # 2) 顶部调整菜单栏：解锁 + 鼠标在歌词条内时淡入；锁定时完全不画
        if not self._locked and self._bar_alpha > 0.01:
            self._paint_bar(painter)
        # 2b) 锁定态：鼠标悬停在歌词条上时，在顶部条带中央浮现一枚解锁按钮。
        #     这只是"画出来"，点击响应在步骤 3 接 unlock_requested。
        if self._locked and self._unlock_alpha > 0.01:
            self._paint_unlock_button(painter)

        # 3) 没歌词时显示提示（中文提示用中文字体，避免触发日文字体的大回退）
        if self._slot0 is None and self._slot1 is None:
            hint_px = max(14, int(18 * self._scale * self.settings.font_scale))
            painter.setFont(self._make_ui_font(hint_px))
            painter.setPen(QColor(self.settings.current_color))
            tip_y = (self._content_top(pad)
                     + self._metrics(hint_px, family=self._ui_family()).ascent())
            painter.drawText(pad, tip_y, self._lyric_hint)
        else:
            # 3) 歌词：固定槽位
            self._paint_slots(painter, pad)

        # 角柄不画出来，光标也用系统默认箭头（用户要求），画面干净；
        # 四角缩放仍可用，只是不再有视觉提示。

        # 4) 偏移值提示：画在最上层，但不参与排版（窗口尺寸/歌词位置都不变）
        self._paint_offset_hint(painter)

        painter.end()

        # 每次绘制后校准一次悬停轮询状态：显示/解锁/背景值变化都可能需要启停它，
        # 放在这里可以保证"只要画面在画，状态就不会漏"。
        self._sync_hover_poll()
        self._sync_lock_hover_poll()

        # 需要平移才开 30fps 定时器；不溢出 / 暂停时立刻停掉，避免白占 CPU
        self._sync_motion_timer()

    # ------------------------------------------------------------------
    # 顶部调整菜单栏（纯手绘矢量图标，不用 emoji）
    # ------------------------------------------------------------------
    BAR_WHITE = QColor("#FFFFFF")      # 默认纯白
    BAR_HOVER = QColor("#B9B9B9")      # 悬停：变灰
    BAR_PRESS = QColor("#9C9C9C")      # 按下：再暗一点点

    def _bar_hover_color(self, name: str) -> QColor:
        """按钮当前该用什么颜色：按下 > 悬停 > 默认白。"""
        if self._pressed_bar == name:
            return self.BAR_PRESS
        if self._bar_hover == name:
            return self.BAR_HOVER
        return self.BAR_WHITE

    def _bar_pen_width(self) -> float:
        """图标线宽：比文字细一档，避免几个图标糊成一块。

        用户反馈图标太粗、线条糊在一起。目标从 2.8 逻辑像素降到 1.6；
        仍按设备像素取整（最低 2 设备像素）保证 100%/125% 缩放下都清晰，
        不会因半像素抗锯齿发虚。±0.5s 是文字不走这里，单独加粗。
        """
        dpr = float(self.devicePixelRatioF() or 1.0)
        device_px = max(2, int(round(1.6 * dpr)))
        return device_px / dpr

    def _paint_bar(self, painter: QPainter):
        """画顶部调整菜单栏：白字/白线 + 1px 轻投影，悬停只变灰、不画方框。"""
        rects = self._bar_button_rects()
        if not rects:
            return
        painter.save()
        painter.setOpacity(self._bar_alpha)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        for name, rect in rects:
            color = self._bar_hover_color(name)
            if name in ("minus", "plus"):
                self._paint_bar_text(painter, name, rect, color)
            else:
                self._paint_bar_icon(painter, name, rect, color)

        painter.restore()

    def _paint_bar_text(self, painter: QPainter, name: str, rect: QRectF, color: QColor):
        """±0.5s 用文字画，字号和图标高度相称，并带同样的轻投影。"""
        # 字体统一从 _bar_text_font() 取：测量槽位宽和实际绘制必须是同一套参数
        painter.setFont(self._bar_text_font())

        text = "−0.5s" if name == "minus" else "+0.5s"
        # 两遍很淡的投影：越往下越淡，浅色壁纸上有一点点托底感
        for dy, alpha in ((1, 120), (2, 55)):
            painter.setPen(QColor(0, 0, 0, alpha))
            painter.drawText(QRectF(rect.x(), rect.y() + dy,
                                    rect.width(), rect.height()),
                             int(Qt.AlignmentFlag.AlignCenter), text)
        painter.setPen(color)
        painter.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), text)

    def _paint_bar_icon(self, painter: QPainter, name: str, rect: QRectF, color: QColor):
        """线条/实心图标：先画下方 1px 的浅黑影子，再用当前颜色画一遍。

        ♪、▶/⏸ 是实心图标：影子与本体都用同色"填充 + 描边"，
        其余（↺/⚙/🔒/✕）仍是纯描边，所以整排观感一致、不会一新一旧。
        """
        size = min(rect.width(), rect.height()) * 0.60
        box = QRectF(rect.center().x() - size / 2,
                     rect.center().y() - size / 2, size, size)
        pen = QPen(color, self._bar_pen_width(),
                   Qt.PenStyle.SolidLine,
                   Qt.PenCapStyle.RoundCap,
                   Qt.PenJoinStyle.RoundJoin)
        filled = name in ("align", "playpause")

        # 投影：极淡、只往下偏 1~3px，越往下越淡。
        # 多画两遍让它有一点柔和的托底感，但不会变成发光或硬黑边。
        for dy, alpha in ((1, 100), (2, 45), (3, 18)):
            painter.save()
            painter.translate(0, dy)
            shadow = QColor(0, 0, 0, alpha)
            painter.setPen(QPen(shadow, pen.widthF(),
                                Qt.PenStyle.SolidLine,
                                Qt.PenCapStyle.RoundCap,
                                Qt.PenJoinStyle.RoundJoin))
            painter.setBrush(shadow if filled else Qt.BrushStyle.NoBrush)
            self._draw_bar_symbol(painter, name, box)
            painter.restore()

        painter.setPen(pen)
        painter.setBrush(color if filled else Qt.BrushStyle.NoBrush)
        self._draw_bar_symbol(painter, name, box)

    def _draw_bar_symbol(self, painter: QPainter, name: str, box: QRectF):
        """按归一化坐标画图标，尺寸由 box 决定（矢量，任何 DPI 都清晰）。"""
        size = box.width()

        def p(x, y):
            return QPointF(box.x() + x * size, box.y() + y * size)

        if name == "align":
            # ♪：实心符头 + 符干 + 实心符尾（填充色跟当前按钮颜色/阴影一致）
            painter.save()
            painter.translate(p(0.34, 0.72))
            painter.rotate(-18)
            painter.drawEllipse(QRectF(-0.15 * size, -0.12 * size,
                                       0.30 * size, 0.24 * size))
            painter.restore()
            painter.drawLine(p(0.462, 0.72), p(0.462, 0.15))
            flag = QPainterPath(p(0.462, 0.13))
            flag.cubicTo(p(0.62, 0.13), p(0.74, 0.24), p(0.81, 0.40))
            flag.cubicTo(p(0.70, 0.33), p(0.58, 0.31), p(0.462, 0.35))
            flag.closeSubpath()
            painter.drawPath(flag)

        elif name == "reset":
            # ↺：逆时针开口圆环 + 左端箭头，表示"回到起点 / 归零"。
            # 纯描边、无填充，和 ♪、⚙、🔒 是同一套线条风格。
            arc = QRectF(p(0.21, 0.21), p(0.79, 0.79))
            painter.drawArc(arc, 110 * 16, 280 * 16)   # 缺口留在顶部
            tip = p(0.330, 0.200)                      # 箭头尖（指向左）
            painter.drawLine(tip, p(0.455, 0.270))
            painter.drawLine(tip, p(0.430, 0.130))

        elif name == "menu":
            # ⚙：六边形外框 + 正中一个小圆，纯线条镂空（不填充）
            hexagon = QPainterPath()
            for i in range(6):
                # 从正上方开始，每个顶点间隔 60°，半径 0.44 的绘制盒
                a = math.radians(60 * i - 90)
                pt = p(0.5 + math.cos(a) * 0.44,
                       0.5 + math.sin(a) * 0.44)
                if i == 0:
                    hexagon.moveTo(pt)
                else:
                    hexagon.lineTo(pt)
            hexagon.closeSubpath()
            painter.drawPath(hexagon)
            # 中心圆：直径约为外框的 26%，和六边形共用同一支描边笔
            painter.drawEllipse(p(0.5, 0.5), 0.13 * size, 0.13 * size)

        elif name == "lock":
            # 🔒：锁体圆角矩形 + 上方半圆锁梁 + 中间小锁孔
            body = QRectF(p(0.24, 0.45), p(0.76, 0.87))
            painter.drawRoundedRect(body, 0.08 * size, 0.08 * size)
            shackle = QPainterPath(p(0.35, 0.47))
            shackle.lineTo(p(0.35, 0.33))
            shackle.cubicTo(p(0.35, 0.10), p(0.65, 0.10), p(0.65, 0.33))
            shackle.lineTo(p(0.65, 0.47))
            painter.drawPath(shackle)
            painter.drawLine(p(0.5, 0.58), p(0.5, 0.70))

        elif name == "unlock":
            # 🔓：锁体 + 抬起的开锁梁（锁梁左上断开、向右上翘起）。
            # 和 🔒 同一套线条风格，锁梁缺口一眼能看出是"开"。
            body = QRectF(p(0.24, 0.48), p(0.76, 0.90))
            painter.drawRoundedRect(body, 0.08 * size, 0.08 * size)
            lifted = QPainterPath(p(0.35, 0.50))
            lifted.lineTo(p(0.35, 0.30))
            lifted.cubicTo(p(0.35, 0.06), p(0.74, 0.02), p(0.78, 0.26))
            painter.drawPath(lifted)   # 不画回锁体：右端悬空 = 已打开
            painter.drawLine(p(0.5, 0.62), p(0.5, 0.74))

        elif name == "playpause":
            # 同一个按钮位随播放状态换图标（都是实心）：
            #   暂停 / 状态未知 → ▶（按一下开始播放）
            #   播放中         → ⏸（按一下暂停）
            painter.setPen(Qt.PenStyle.NoPen)
            if self._play_state:
                # ⏸：两根实心竖条，四角带一点点圆角，和 ▶ 的体量一致
                left_bar = QRectF(p(0.30, 0.18), p(0.44, 0.82))
                right_bar = QRectF(p(0.56, 0.18), p(0.70, 0.82))
                radius = box.width() * 0.05
                painter.drawRoundedRect(left_bar, radius, radius)
                painter.drawRoundedRect(right_bar, radius, radius)
            else:
                # ▶：实心播放三角（和 ♪ 一样用填充，不用描边）
                play = QPainterPath(p(0.28, 0.18))
                play.lineTo(p(0.80, 0.50))
                play.lineTo(p(0.28, 0.82))
                play.closeSubpath()
                painter.drawPath(play)

        elif name == "hide":
            # ✕：两条对角圆头线
            painter.drawLine(p(0.23, 0.23), p(0.77, 0.77))
            painter.drawLine(p(0.77, 0.23), p(0.23, 0.77))

    def _bar_button_at(self, pos) -> str:
        """鼠标位置命中了哪个按钮；没命中返回空串。锁定/淡出时不响应。"""
        if self._locked or self._bar_alpha <= 0.05:
            return ""
        for name, rect in self._bar_button_rects():
            if rect.contains(pos):
                return name
        return ""

    def _show_bar(self):
        """鼠标进入歌词条：淡入调整菜单栏。"""
        if self._locked:
            return
        self._bar_target = 1.0
        self._bar_hide_at = None
        if not self._bar_timer.isActive():
            self._bar_timer.start()

    def _schedule_bar_hide(self):
        """鼠标移出：延迟约 1 秒再淡出，避免在边缘抖动时一闪一闪。"""
        self._bar_hide_at = time.monotonic() + 1.0
        if not self._bar_timer.isActive():
            self._bar_timer.start()

    def _tick_bar(self):
        """定时推进透明度：淡入快、淡出慢一点，视觉上更自然。"""
        if self._bar_hide_at is not None and time.monotonic() >= self._bar_hide_at:
            self._bar_target = 0.0
            # 鼠标离开窗口：背景提示和调整菜单栏在同一刻开始淡出，不会一个先走
            self._bg_hover_target = 0.0
            self._bar_hide_at = None
        step = 0.20 if self._bar_target > self._bar_alpha else 0.12
        if abs(self._bar_target - self._bar_alpha) <= step:
            self._bar_alpha = self._bar_target
        elif self._bar_target > self._bar_alpha:
            self._bar_alpha += step
        else:
            self._bar_alpha -= step
        # 0% 背景的临时提示：和调整菜单栏共用同一个 33ms 节拍与同样的步长
        if self._bg_hover_alpha != self._bg_hover_target:
            bg_step = 0.20 if self._bg_hover_target > self._bg_hover_alpha else 0.12
            if abs(self._bg_hover_target - self._bg_hover_alpha) <= bg_step:
                self._bg_hover_alpha = self._bg_hover_target
            elif self._bg_hover_target > self._bg_hover_alpha:
                self._bg_hover_alpha += bg_step
            else:
                self._bg_hover_alpha -= bg_step
        self.update()
        # 已经到目标且没有"等待淡出"的任务时停表，避免一直空转重绘
        if (self._bar_alpha == self._bar_target
                and self._bg_hover_alpha == self._bg_hover_target
                and self._bar_hide_at is None):
            self._bar_timer.stop()

    def _update_bg_hover(self, pos):
        """0% 背景时：判断背景是否要临时浮现到 50%。

        触发：鼠标进入歌词文字或顶部调整菜单栏。
        保持：触发后只要还在窗口里（空白、四角都算）就一直保持。
        收回：移出整个窗口，或拖动/缩放松手后已经在窗口外。
        只在"背景不透明度 = 0"且未锁定时生效；>0 时完全不参与任何计算，
        保证用户设定的背景值原样显示（不叠加、不增亮）。
        """
        # 调用方可能传 QPoint（enterEvent / set_locked）也可能传 QPointF（轮询），
        # 统一转成浮点坐标，后面按矩形包含判断才通用。
        if not isinstance(pos, QPointF):
            pos = QPointF(pos)
        if self._locked or self.settings.bg_opacity > 0:
            self._bg_hover_sticky = False
            target = 0.0
        elif self._dragging or self._resize_corner:
            # 拖动/缩放过程中即使鼠标被甩到窗口外，也保持浮现，松手后再判断
            self._bg_hover_sticky = True
            target = 1.0
        elif QRectF(self.rect()).contains(pos):
            # 已经浮现过：只要还在窗口里（文字、空白、四角都算）就一直保持
            if self._bg_hover_sticky or self._bg_hover_target > 0:
                self._bg_hover_sticky = True
                # 又回到窗口里：取消之前安排的淡出
                self._bar_hide_at = None
                target = 1.0
            else:
                # 还没浮现：只有进入歌词文字或调整菜单栏才触发
                over_text = any(zone.contains(pos) for zone in self._hover_zones)
                over_bar = self._bar_band_zone().contains(pos)
                if over_text or over_bar:
                    self._bg_hover_sticky = True
                    target = 1.0
                else:
                    target = 0.0
        else:
            # 移出整条歌词：复位"已浮现"，背景立刻归零（不做淡出）。
            # 0% 背景时窗口透明区没有真实的 leaveEvent，只能靠这里收尾。
            self._bg_hover_sticky = False
            if self._bg_hover_alpha != 0.0 or self._bg_hover_target != 0.0:
                self._bg_hover_alpha = 0.0
                self._bg_hover_target = 0.0
                self.update()
            if self._bar_hide_at is None \
                    and (self._bg_hover_target > 0 or self._bar_target > 0):
                self._schedule_bar_hide()
            return
        if target != self._bg_hover_target:
            self._bg_hover_target = target
            # 背景一旦开始淡入，调整菜单栏也同时淡入，两者节奏保持一致
            if target > 0:
                self._show_bar()
            if not self._bar_timer.isActive():
                self._bar_timer.start()

    def _poll_hover(self):
        """轮询系统光标：0% 背景时透明像素收不到鼠标事件，只能主动读位置。"""
        self._update_bg_hover(QPointF(self.mapFromGlobal(QCursor.pos())))

    def _sync_hover_poll(self):
        """按当前状态启停悬停轮询：可见 + 解锁 + 背景 0% 才需要。"""
        need = (self.isVisible() and not self._locked
                and self.settings.bg_opacity <= 0)
        if need and not self._hover_poll.isActive():
            self._hover_poll.start()
        elif not need and self._hover_poll.isActive():
            self._hover_poll.stop()
            # 停掉轮询时把临时背景收回，避免留下半透明
            self._bg_hover_target = 0.0
            if not self._bar_timer.isActive():
                self._bar_timer.start()

    # ------------------------------------------------------------------
    # 锁定态：悬停浮现解锁按钮（探测 + 淡入淡出 + 绘制）
    # ------------------------------------------------------------------
    def _sync_lock_hover_poll(self):
        """可见时就轮询光标：锁定态探解锁按钮，解锁态兜底探上锁按钮。

        以前的逻辑只在锁定时运行，但解锁态上锁按钮曾出现"点了没反应"
        （点击落在菜单栏淡入时序/命中的缝里）。现在解锁态也保留这个轻量
        轮询，用全局读键状态兜底捕获 🔒 点击；lock_overlay 幂等，与
        mouseRelease 的正常路径重复触发也只会真正上锁一次。
        """
        need = self.isVisible()
        if need and not self._lock_hover_poll.isActive():
            self._lock_hover_poll.start()
        elif not need and self._lock_hover_poll.isActive():
            self._lock_hover_poll.stop()
            self._reset_unlock_button()
            self._bar_prev_down = False

    def _reset_unlock_button(self):
        """清空解锁按钮的悬停/淡入状态并停表（上锁初始化、解锁、隐藏时都调）。"""
        # 若此前为点击按钮临时解除了穿透，这里必须恢复，避免锁定态意外拦截鼠标。
        # 仅在"仍然锁定"时恢复：解锁态的穿透位由 set_locked(False) 统一设为不穿透，
        # 若这里再设一次 True，会把刚解锁的窗口重新变成穿透、导致无法交互。
        if self._unlock_click_armed:
            if self._locked:
                win_utils.set_click_through(int(self.winId()), True)
            self._unlock_click_armed = False
        self._lock_hover_active = False
        self._unlock_hover = False
        self._unlock_alpha = 0.0
        self._unlock_target = 0.0
        self._lock_hover_since = None
        self._unlock_timer.stop()

    def _poll_lock_hover(self):
        """轮询系统光标：锁定态探解锁按钮；解锁态兜底探调整菜单栏的上锁按钮。"""
        if not self.isVisible():
            return

        left_down = win_utils.is_left_button_down()

        if not self._locked:
            # ---- 解锁态：兜底捕获调整菜单栏 🔒 的点击 ----
            # 正常路径在 mousePress/mouseRelease；这里用全局读键补一个保险，
            # 解决"上锁按钮点了没反应"的问题。lock_overlay 幂等，重复无害。
            click_edge = left_down and not self._bar_prev_down
            self._bar_prev_down = left_down
            if click_edge:
                pos_bar = QPointF(self.mapFromGlobal(QCursor.pos()))
                # 必须用 _bar_button_at 判断：它会同时检查菜单栏是否真的可见。
                # 只比对矩形的话，菜单栏淡出后那块"看不见的锁按钮"仍会吃掉点击，
                # 用户在顶部空白处一按就会莫名上锁。
                if self._bar_button_at(pos_bar) == "lock":
                    print("[调整菜单栏] 轮询捕获上锁点击", flush=True)
                    self.lock_requested.emit()
            return

        # ---- 锁定态 ----
        pos = QPointF(self.mapFromGlobal(QCursor.pos()))
        inside = QRectF(self.rect()).contains(pos)
        self._lock_hover_active = inside
        # 只有解锁按钮真的浮现出来（透明度够高）才算命中。
        # 否则按钮还是隐形的时候，鼠标扫过那个角落就会解除穿透、甚至误触解锁。
        over_btn = (
            inside
            and self._unlock_alpha > 0.9
            and self._unlock_button_rect().contains(pos)
        )

        # ---- 淡入淡出 ----
        now = time.monotonic()
        if inside:
            # 还在歌词条里：先记下进入时刻，悬停满 1 秒后才浮现解锁按钮。
            # 40ms 的轮询保证"到点就出现"，不需要用户再动一下鼠标。
            if self._lock_hover_since is None:
                self._lock_hover_since = now
            elif (self._unlock_target != 1.0
                  and now - self._lock_hover_since >= UNLOCK_HOVER_DELAY_S):
                self._unlock_target = 1.0
                if not self._unlock_timer.isActive():
                    self._unlock_timer.start()
        else:
            # 移出歌词条：清掉进入时刻，下次进来重新等 1 秒
            self._lock_hover_since = None
            if self._unlock_target != 0.0 or self._unlock_alpha > 0.01:
                # 移开歌词条：立即淡出，不再等 1 秒（那段静止等待会让人觉得卡住了）。
                # 淡出本身是渐变的一两帧，很快，不会突变闪烁。
                self._unlock_target = 0.0
                if not self._unlock_timer.isActive():
                    self._unlock_timer.start()

        # ---- 点击检测（不依赖 Qt 鼠标事件）----
        # 锁定态窗口完全穿透，Windows 不会把点击投递给本窗口，mousePressEvent
        # 收不到；所以直接读全局左键状态（方法开头已读），用"上次松开 + 这次按下"
        # 的边沿判定。
        click_edge = left_down and not self._unlock_prev_down
        self._unlock_prev_down = left_down
        if over_btn and click_edge:
            print("[覆盖层] 悬停解锁按钮：轮询捕获左键点击", flush=True)
            # 触发后立刻发信号，剩下的穿透恢复由 set_locked(False) 的 reset 负责；
            # 这里直接 return，避免同一次点击又被 mouseReleaseEvent 分支重复处理。
            self.unlock_requested.emit()
            return

        # 光标压在解锁按钮上：临时解除穿透，减少点击被下层窗口吞掉的概率；
        # 一离开按钮立刻恢复穿透，保证锁定态歌词其余区域始终点得到下层窗口。
        # 注意：这只是"减少误触"的辅助，解锁本身靠上面的轮询边沿，不依赖它。
        if over_btn and not self._unlock_click_armed:
            win_utils.set_click_through(int(self.winId()), False)
            self._unlock_click_armed = True
        elif not over_btn and self._unlock_click_armed:
            win_utils.set_click_through(int(self.winId()), True)
            self._unlock_click_armed = False

        if over_btn != self._unlock_hover:
            self._unlock_hover = over_btn
            self.setCursor(Qt.CursorShape.PointingHandCursor if over_btn
                           else Qt.CursorShape.ArrowCursor)
            self.update()

    def _tick_unlock(self):
        """淡入淡出节拍：淡入快、淡出也快（移开即消失，不留静止等待）。"""
        # 淡出步长 0.34：约 3 帧（~100ms）从 1 降到 0，几乎立刻消失；
        # 淡入步长 0.20：稍缓一点，浮现更自然。
        step = 0.20 if self._unlock_target > self._unlock_alpha else 0.34
        if abs(self._unlock_target - self._unlock_alpha) <= step:
            self._unlock_alpha = self._unlock_target
        elif self._unlock_target > self._unlock_alpha:
            self._unlock_alpha += step
        else:
            self._unlock_alpha -= step
        self.update()
        if self._unlock_alpha == self._unlock_target:
            self._unlock_timer.stop()

    def _unlock_button_rect(self) -> QRectF:
        """解锁按钮矩形：顶部条带中央，尺寸和调整菜单栏图标一致。"""
        band_h = self._bar_height()
        size = float(band_h)
        x = (self.width() - size) / 2.0
        y = float(int(6 * self._scale))
        return QRectF(x, y, size, size)

    def _paint_unlock_button(self, painter: QPainter):
        """画锁定态的解锁按钮：只画开锁矢量图标，不带背景框。

        图标本身在 _paint_bar_icon 里带了几层淡黑投影，浅色壁纸上也看得清；
        按用户要求不再画圆角底色，避免和歌词背景重叠成一块。
        """
        rect = self._unlock_button_rect()
        painter.save()
        painter.setOpacity(self._unlock_alpha)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        self._paint_bar_icon(painter, "unlock", rect,
                             self.BAR_WHITE if self._unlock_hover
                             else QColor("#E8E8E8"))
        painter.restore()

    # ------------------------------------------------------------------
    # 偏移值提示（+0.5s / -0.3s / 0.0s）
    # ------------------------------------------------------------------
    def _paint_offset_hint(self, painter: QPainter):
        """在调整菜单栏下方的空白带居中画一行小字。

        这个位置在歌词起始线（_content_top）之上，所以不会压住当前行；
        绘制也不改变窗口尺寸/槽位，提示出现和淡出都不会推动歌词。
        """
        if self._offset_hint_alpha <= 0.01 or not self._offset_hint_text:
            return
        px = max(13, int(15 * self._scale))
        # 提示文字是中文，用中文字体；用日文字体会触发整套字体回退（+140MB）
        painter.setFont(self._make_ui_font(px))
        # 量宽也必须用中文提示的字体：拿日文字体去量中文同样会触发字体回退
        metrics = self._metrics(px, family=self._ui_family())
        text = self._offset_hint_text
        text_w = metrics.horizontalAdvance(text)
        h = metrics.height()
        top = float(int(6 * self._scale) + self._bar_height() + 2)
        box = QRectF((self.width() - text_w) / 2.0 - 9, top, text_w + 18, h + 4)
        alpha = self._offset_hint_alpha
        # 深色小胶囊 + 亮色字：深壁纸、浅壁纸都能看清；
        # 成功类提示用浅绿色字，和普通提示区分开
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, int(135 * alpha)))
        painter.drawRoundedRect(box, box.height() / 2.0, box.height() / 2.0)
        if self._offset_hint_ok:
            painter.setPen(QColor(140, 240, 165, int(255 * alpha)))
        else:
            painter.setPen(QColor(255, 255, 255, int(255 * alpha)))
        painter.drawText(box, Qt.AlignmentFlag.AlignCenter, text)

    def show_message(self, text: str, hold_ms: int = 1600, ok: bool = False):
        """在歌词条内显示一条自动消失的轻提示（不弹窗、不用点关闭）。

        text：要显示的一句话；ok=True 时前面自动加 √ 并用绿色字，
              用于"已对准"这类成功反馈。
        hold_ms：停留多久（毫秒），之后 250ms 淡出。
        """
        if not text:
            return
        # 勾号用「√」而不是「✓」：实测微软雅黑没有 ✓（U+2713）字形，
        # Qt 会去加载整套回退字体（+140MB）；√（U+221A）是字体自带的，几 MB 就够。
        self._offset_hint_text = ("√ " + text) if ok else text
        self._offset_hint_ok = bool(ok)
        self._offset_hint_alpha = 1.0
        self._offset_hint_hide_at = time.monotonic() + max(300, int(hold_ms)) / 1000.0
        if not self._offset_hint_timer.isActive():
            self._offset_hint_timer.start()
        self.update()

    def show_offset_hint(self, offset_ms: float):
        """显示/刷新本曲偏移提示。

        参数是"本曲偏移的绝对值"（不是本次增量），所以长按微调时
        数字会从 +0.5s 连续涨到 +0.6s、+0.7s…，而不是每次都显示 +0.1s。
        """
        value = float(offset_ms)
        text = "0.0s" if abs(value) < 50 else f"{value / 1000.0:+.1f}s"
        self.show_message(text, OFFSET_HINT_HOLD_MS, ok=False)

    def _tick_offset_hint(self):
        """到时间后淡出；完全透明就停表，避免一直空转重绘。"""
        if time.monotonic() >= self._offset_hint_hide_at:
            self._offset_hint_alpha -= OFFSET_HINT_TICK_MS / float(OFFSET_HINT_FADE_MS)
            if self._offset_hint_alpha <= 0.0:
                self._offset_hint_alpha = 0.0
                self._offset_hint_text = ""
                self._offset_hint_timer.stop()
        self.update()

    # ------------------------------------------------------------------
    # ± 按钮长按微调
    # ------------------------------------------------------------------
    def _begin_hold_adjust(self):
        """按住超过门槛：进入微调，先走一步，之后每 100ms 走一步。"""
        if not self._pressed_bar or self._pressed_bar != self._hold_target:
            return
        self._hold_active = True
        self._hold_step()
        self._hold_step_timer.start()

    def _hold_step(self):
        """发一次 ±100ms；main 里仍然只做"读绝对值 + delta"的一次性写入。"""
        if not self._hold_active or not self._hold_target:
            return
        delta = (-OFFSET_HOLD_STEP_DELTA if self._hold_target == "minus"
                 else OFFSET_HOLD_STEP_DELTA)
        self.offset_fine_step_requested.emit(delta)

    def _stop_hold(self):
        """停止长按计时和步进（松开、滑出、上锁、隐藏时都要调）。"""
        self._hold_enter_timer.stop()
        self._hold_step_timer.stop()
        self._hold_target = ""
        self._hold_active = False

    def enterEvent(self, event):
        self._show_bar()
        self._update_bg_hover(self.mapFromGlobal(QCursor.pos()))
        super().enterEvent(event)

    def hideEvent(self, event):
        # 窗口被隐藏（停止 / ✕）时把调整菜单栏状态清干净，下次显示不会残留半透明
        self._bar_alpha = 0.0
        self._bar_target = 0.0
        self._bar_hide_at = None
        self._bar_hover = ""
        self._pressed_bar = ""
        self._stop_hold()
        self._bar_timer.stop()
        # 背景悬停提示同样清零，避免下次显示时残留
        self._bg_hover_alpha = 0.0
        self._bg_hover_target = 0.0
        self._bg_hover_sticky = False
        self._hover_poll.stop()
        # 锁定态解锁按钮：停轮询并清零，下次显示不会残留
        self._lock_hover_poll.stop()
        self._reset_unlock_button()
        # 隐藏时不跑平移动画，避免空转
        self._marquee_timer.stop()
        # 条内轻提示也一起收掉：只停表不清内容的话，
        # 下次显示时会残留一条不会自动消失的提示。
        self._offset_hint_timer.stop()
        self._offset_hint_alpha = 0.0
        self._offset_hint_text = ""
        super().hideEvent(event)

    def _paint_slots(self, painter: QPainter, pad: float):
        """排版方向的入口：横排 / 竖排各走一套绘制。

        槽位（slot0/slot1）和颜色规则两种方向完全一致，只有"怎么摆字"不同。
        以后要加第三种方向，也只在这里加分叉。
        """
        if self.settings.orientation == "vertical":
            self._paint_slots_vertical(painter, pad)
        else:
            self._paint_slots_horizontal(painter, pad)

    def _paint_slots_horizontal(self, painter: QPainter, pad: float):
        """横排：两个槽位按**固定行高**摆放，第二排位置不随内容浮动。

        用户反馈：第二排如果没有需要注音的字，整行会往上移，两排基线错位。
        原因是旧实现按"每行实际注音高度"依次累加槽位——无注音行少了注音带，
        自然就贴上去了，而且上一行有没有注音也会推动下一行。
        现在统一用 _layout_metrics() 的 row_h（正文行高 + 注音行高 + 行间空隙），
        第二排永远落在 content_top + row_h 处；每行内部也在 _paint_line 里
        预留固定注音带，所以同一行唱到有注音/没注音的句子时基线都不跳。
        """
        _, row_h = self._layout_metrics()
        max_width = max(10.0, self.width() - pad * 2)
        top = self._content_top(pad)

        # 第二排的落点只由固定行高决定，和第一排实际画了多高无关。
        if self._slot0 is not None:
            self._paint_line(painter, self._slot0, top, 0, pad, max_width)
        if self._slot1 is not None:
            self._paint_line(painter, self._slot1, top + row_h,
                             1, pad, max_width)

    def _paint_line(self, painter: QPainter, line, top: float, slot: int,
                    pad: float, max_width: float) -> float:
        """画一槽的内容：原文或译文，含注音与对齐。

        不再按"这一槽实际占了多高"决定下一槽的位置（那是第二排错位的根源），
        下一槽的落点由调用方按固定行高算；这里返回实际占用高度仅供排版参考。
        """
        base_px = self._base_px
        ruby_px = self._ruby_px
        is_translation = line.is_translation

        if is_translation:
            # 译文：75% 字号、中文字体、独立颜色（译文永远不注音）
            line_px = max(10, int(base_px * TRANSLATION_FONT_RATIO))
            family = self.settings.translation_font
            color = QColor(self.settings.translation_color)
        elif line.is_romaji:
            # 罗马音副行：和译文同字号、同译文色，但用日文字体（字母形状更统一）
            line_px = max(10, int(base_px * TRANSLATION_FONT_RATIO))
            family = self.settings.lyric_font
            color = QColor(self.settings.translation_color)
        else:
            line_px = base_px
            family = self.settings.lyric_font
            # 当前行 / 待唱行用两个独立颜色（可在设置里分别改）
            color = QColor(self.settings.current_color if slot == self._current_slot
                           else self.settings.next_color)

        # 注音颜色跟随行状态：
        # 正在播放的行用「注音」色；未播放的行跟待唱文字同色，不再单独突出。
        ruby_color = QColor(self.settings.ruby_color if slot == self._current_slot
                            else self.settings.next_color)

        # 注音带高度：原文行**永远预留满一整条注音带**（即使这一行没有注音），
        # 这样同一排唱到有注音/没注音的句子时，基字基线不会上下跳。
        # 译文 / 罗马音行默认不整行注音（只有用户手动补读音才画），按实际注音算。
        if is_translation or line.is_romaji:
            reserved_ruby_h = None
        else:
            reserved_ruby_h = self._metrics(ruby_px).height()

        # ---- 排版（永远不折行）+ 整行离屏缓存 ----
        # 动画每秒重画 30 次。如果每帧都用 QPainter 重新画注音和描边，
        # 实测会吃掉一个 CPU 核；这里先把整行渲染成一张透明位图，
        # 之后每帧只是"贴图 + 换一个偏移"，CPU 才压得住。
        key = (
            id(line), line.text, len(line.pieces), line_px, ruby_px, family,
            color.rgba(), ruby_color.rgba(),
            bool(self.settings.outline), round(self.devicePixelRatioF(), 2),
            # 注音字号比例也算进缓存标识：切换片假名模式（英文 0.8）后必须重画
            tuple(round(getattr(p, "ruby_scale", 1.0), 2) for p in line.pieces),
            # 预留注音带高度也要算进去：它决定基字画在哪个基线
            round(reserved_ruby_h or 0.0, 1),
        )
        entry = self._line_cache.get(slot)
        if entry is None or entry["key"] != key:
            entry = self._build_line_pixmap(line, line_px, ruby_px, family,
                                            color, ruby_color, key,
                                            reserved_ruby_h)
            self._line_cache[slot] = entry

        natural_w = entry["natural_w"]
        total_h = entry["total_h"]

        # 超出可用宽度 → 按这一句的演唱进度从左往右平移；没超出 → 按设置对齐、静止
        overflow = natural_w > max_width + 0.5
        shift = 0.0
        if overflow:
            self._overflowing = True
            shift = self._marquee_shift(slot, natural_w - max_width)
            offset = 0.0          # 平移时从最左边开始，先把前半句露出来
        else:
            offset = self._align_offset(self.settings.align, slot,
                                        natural_w, max_width)

        # 位图内留了 4px/2px 边距给描边，贴图时补回去
        dx = pad + offset - shift - 4
        dy = top - 2
        painter.drawPixmap(QPointF(dx, dy), entry["pixmap"])

        # 记录这一行的"文字横向范围"：左右空白不触发 0% 背景的悬停提示。
        # 平移时用实际可见范围裁一下，避免把窗口外的部分也算进来。
        zone_left = max(pad, dx + 4)
        zone_right = min(self.width() - pad, dx + 4 + natural_w)
        zone_top = max(float(pad), top)
        zone_bottom = min(self.height() - pad, top + total_h)
        if zone_right - zone_left > 4 and zone_bottom - zone_top > 4:
            zone = QRectF(zone_left, zone_top, zone_right - zone_left,
                          zone_bottom - zone_top)
            self._hover_zones.append(zone)

        # ---- 右键命中区：跟着同一偏移走，平移时不会错位 ----
        for rect, word, reading, word_occ in entry["hits"]:
            hit_rect = rect.translated(dx, dy)
            if line.is_romaji:
                self._romaji_hits.append(hit_rect)
            elif word:
                self._hit_units.append(
                    (hit_rect, word, reading, line.line_index, word_occ))
        # 没有注音的汉字：单字命中区，供"手动补读音"
        for rect, ch, occ, idx, text, reading in entry.get("manual_hits", []):
            self._manual_hits.append(
                (rect.translated(dx, dy), ch, occ, idx, text, reading))

        return total_h

    def _build_line_pixmap(self, line, line_px: int, ruby_px: int,
                           family: str, color: QColor, ruby_color: QColor,
                           key, reserved_ruby_h: float = None) -> dict:
        """把一整行（注音 + 基字 + 描边）渲染到一张透明位图里。

        返回的 dict 里有位图、自然宽度、总高度和右键命中矩形。
        只有内容/字体/颜色变化时才会重新渲染，平移动画只负责贴图。

        reserved_ruby_h：原文行固定预留的注音带高度。即使这一行没有任何注音，
        基字也从"注音带下方"开始画，保证每行基线一致（第二排不再上移）。
        """
        line_fm = self._metrics(line_px, family)
        if line.is_romaji:
            # 罗马音按实际绘制字体（DemiBold）量宽，避免末尾被裁
            bold_fm = QFontMetricsF(
                self._make_font(line_px, QFont.Weight.DemiBold, family))
            measure = lambda t, p, fm=bold_fm: fm.horizontalAdvance(t)
        else:
            measure = lambda t, p, f=family: self._measure(t, p, f)

        # max_width 传无穷大：排版层永远不折行
        placed = ruby_layout.layout_pieces(line.pieces, line_px, ruby_px,
                                           float("inf"), measure)

        natural_w = 0.0
        ruby_h = 0.0
        for unit in placed:
            natural_w = max(natural_w, unit.x + max(unit.base_w, unit.ruby_w))
            if unit.ruby:
                ruby_h = max(ruby_h, self._metrics(unit.ruby_px).height())
        # 原文行即使整行都没有注音，也把注音带补满：
        # 基字的绘制基线 = 2 + ruby_h + ascent，ruby_h 固定后基线就固定了。
        if reserved_ruby_h is not None and reserved_ruby_h > ruby_h:
            ruby_h = reserved_ruby_h
        total_h = ruby_h + line_fm.height()

        # 4px 左边距 / 2px 上边距，给描边留出位置
        box_w = max(1.0, natural_w) + 8
        box_h = max(1.0, total_h) + 4
        dpr = max(1.0, self.devicePixelRatioF())
        pixmap = QPixmap(int(math.ceil(box_w * dpr)), int(math.ceil(box_h * dpr)))
        pixmap.setDevicePixelRatio(dpr)
        pixmap.fill(Qt.GlobalColor.transparent)

        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        hits = []
        manual_hits = []
        char_pos = 0
        for unit in placed:
            x_unit = 4 + unit.x
            ruby_rect = None
            # 注音：基字上方水平居中
            if unit.ruby:
                painter.setFont(self._make_font(unit.ruby_px))
                ruby_fm = self._metrics(unit.ruby_px)
                ruby_rect = QRectF(
                    x_unit + (unit.base_w - unit.ruby_w) / 2,
                    2,
                    unit.ruby_w + 4,
                    ruby_fm.height(),
                )
                self._draw_outlined(painter, ruby_rect, unit.ruby,
                                    ruby_color)

            # 基字：基线让到注音实际高度之下
            painter.setFont(self._make_font(line_px, QFont.Weight.DemiBold, family))
            baseline = 2 + ruby_h + line_fm.ascent()
            base_rect = QRectF(x_unit, baseline - line_fm.ascent(),
                               unit.base_w + 4, line_fm.height())
            self._draw_outlined(painter, base_rect, unit.base, color)

            if line.is_romaji:
                hits.append((QRectF(base_rect), "", "", 0))
            elif unit.word:
                hit = QRectF(base_rect)
                if ruby_rect is not None:
                    hit = hit.united(ruby_rect)
                # 第 4 个值是"这个词在本行第几次出现"，供"只改这一处"定位
                hits.append((hit, unit.word, unit.word_reading, unit.word_occ))
            elif not line.is_romaji:
                # 没有整词注音：给每个汉字一个独立的命中矩形，
                # 用来"右键任意汉字补读音"（译文行也允许手动补）。
                # occurrence 按整行文本计数，同一行同一个字出现多次时不会串。
                prefix = 0.0
                for offset, ch in enumerate(unit.base):
                    adv = line_fm.horizontalAdvance(ch)
                    if self._is_kanji_char(ch):
                        occ = line.text.count(ch, 0, char_pos + offset + 1) - 1
                        manual_hits.append((
                            QRectF(x_unit + prefix, base_rect.y(),
                                   adv + 4, base_rect.height()),
                            ch, occ, line.line_index, line.text,
                            unit.ruby if len(unit.base) == 1 else "",
                        ))
                    prefix += adv

            char_pos += len(unit.base)

        painter.end()
        return {
            "key": key,
            "pixmap": pixmap,
            "natural_w": natural_w,
            "ruby_h": ruby_h,
            "total_h": total_h,
            "hits": hits,
            "manual_hits": manual_hits,
        }

    @staticmethod
    def _is_kanji_char(ch: str) -> bool:
        """是不是一个汉字（含「々」，排除假名/标点/字母）。"""
        return ("\u4e00" <= ch <= "\u9fff") or ch == "々"

    def _align_offset(self, mode: str, slot: int, line_width: float,
                      max_width: float) -> float:
        """算这一行从左边缩进多少。

        - center：居中
        - left：左对齐
        - right：右对齐
        - split（左右分离）：双行时上行左、下行右；单行时没有意义，按居中处理
        """
        spare = max(0.0, max_width - line_width)
        if mode == "left":
            return 0.0
        if mode == "right":
            return spare
        if mode == "split":
            # 单行模式下只有一个槽，左右分离没有意义 → 居中
            if self.settings.layout_mode == "single":
                return spare / 2
            return 0.0 if slot == 0 else spare
        return spare / 2

    # ------------------------------------------------------------------
    # 竖排
    # ------------------------------------------------------------------
    def _ruby_box_w(self, ruby_px: int) -> float:
        """竖排注音单个假名占的宽度（和 _draw_vertical_ruby 里的盒子一致）。

        列宽必须按"实际画出来的注音盒子"预留，否则注音会压到左边那一列。
        """
        return ruby_px * 1.15

    def _vertical_metrics(self, pad: float):
        """竖排的格子尺寸、一列（含右侧注音）的宽度、两列之间空隙。"""
        cell = self._base_px * 1.06
        col_w = cell + self._ruby_box_w(self._ruby_px) + self._base_px * 0.18
        col_gap = self._base_px * 0.45
        return cell, col_w, col_gap

    def _paint_slots_vertical(self, painter: QPainter, pad: float):
        """竖排：slot0 = 右列，slot1 = 左列，列从右往左读。

        对齐的参照物是背景框：右/左边缘就是两列的落点。
        （竖排不按行高做上下居中，整列从顶部开始，换行时列不会上下跳。）
        """
        cell, col_w, col_gap = self._vertical_metrics(pad)
        left_x, right_x = self._vertical_column_x(pad, col_w, col_gap)
        top = self._content_top(pad)

        for slot, line in ((0, self._slot0), (1, self._slot1)):
            if line is None:
                continue
            x = right_x if slot == 0 else left_x
            self._paint_line_vertical(painter, line, x, top, slot, cell, pad)

    def _vertical_column_x(self, pad: float, col_w: float, col_gap: float):
        """按对齐方式算两列的左边缘（以背景框为基准）。

        - 居中：两列作为一整块，水平居中放在框里
        - 左对齐：整块贴框的左边
        - 右对齐：整块贴框的右边
        - 左右分离：右列贴框右边、左列贴框左边（两列尽量拉开）
        """
        block_w = col_w * 2 + col_gap
        mode = self.settings.align
        if mode == "split" and self.settings.layout_mode == "single":
            mode = "center"       # 单行时左右分离没有意义 → 居中
        if mode == "left":
            left_x = pad
        elif mode == "right":
            left_x = self.width() - pad - block_w
        elif mode == "split":
            left_x = pad          # 左列贴左
        else:
            left_x = (self.width() - block_w) / 2
        right_x = left_x + col_w + col_gap
        if mode == "split":
            # 左右分离时右列单独贴右，两列间距跟着框宽变化
            right_x = self.width() - pad - col_w
        return left_x, right_x

    def _paint_line_vertical(self, painter: QPainter, line, x: float, top: float,
                             slot: int, cell: float, pad: float):
        """画一列：基字自上而下排列，注音贴在每个基字的右侧。

        列内放不下时**不折列**，改为整列上下来回平移（注音跟着基字一起走）。
        """
        base_px = self._base_px
        if line.is_translation:
            px = max(10, int(base_px * TRANSLATION_FONT_RATIO))
            family = self.settings.translation_font
            color = QColor(self.settings.translation_color)
            # 自动译文不注音；留出小注音位，用户手动补的读音才画得出来
            ruby_px = max(8, int(self._ruby_px * TRANSLATION_FONT_RATIO))
        elif line.is_romaji:
            # 罗马音副行：和译文同字号、同译文色，不注音
            px = max(10, int(base_px * TRANSLATION_FONT_RATIO))
            family = self.settings.lyric_font
            color = QColor(self.settings.translation_color)
            ruby_px = 0
        else:
            px = base_px
            family = self.settings.lyric_font
            color = QColor(self.settings.current_color if slot == self._current_slot
                           else self.settings.next_color)
            ruby_px = self._ruby_px

        # 竖排同样按行状态取注音色：当前行用注音色，未播放行跟文字同色
        ruby_color = QColor(self.settings.ruby_color if slot == self._current_slot
                            else self.settings.next_color)

        cell_h = px * 1.06

        # 先算每一块（一个注音单元）占多高，才能整列居中/顶/底对齐
        units = []
        for piece in line.pieces:
            chars = list(piece.base)
            base_h = max(1, len(chars)) * cell_h
            # 注音字号按块缩放：英文注音 0.8，普通注音 1.0
            scale = getattr(piece, "ruby_scale", 1.0) or 1.0
            r_px = max(8, int(round(ruby_px * scale))) if ruby_px else 0
            ruby_h = 0.0
            if piece.ruby and r_px:
                ruby_h = len(piece.ruby) * r_px * 1.06
                # 假名比汉字串长很多时缩小字号，避免串行或压到下一块
                if ruby_h > base_h * ruby_layout.RUBY_WIDTH_LIMIT:
                    r_px = max(8, int(px * ruby_layout.RUBY_RATIO_SHRUNK))
                    ruby_h = len(piece.ruby) * r_px * 1.06
            unit_h = max(base_h, ruby_h) + px * 0.12
            units.append((piece, chars, r_px, unit_h, ruby_h))

        # 竖排统一从框顶往下排：换行时列不会因为长短变化而上下移动。
        # 列内超出可用高度 → 按演唱进度从上往下平移；没超出则完全静止。
        total_h = sum(unit[3] for unit in units)
        avail_h = max(1.0, self.height() - top - pad)
        shift = 0.0
        if total_h > avail_h + 0.5:
            self._overflowing = True
            shift = self._marquee_shift(slot, total_h - avail_h)

        # 整列离屏缓存：平移时只贴图，不重画每个字（否则 30fps 会吃满一个核）
        key = ("v", id(line), line.text, len(line.pieces), px, ruby_px,
               family, color.rgba(), ruby_color.rgba(), cell, cell_h,
               round(self.devicePixelRatioF(), 2),
               # 注音字号比例参与缓存标识，切换英文注音后必须重画
               tuple(round(getattr(p, "ruby_scale", 1.0), 2)
                     for p in line.pieces))
        entry = self._line_cache.get(slot)
        if entry is None or entry["key"] != key:
            entry = self._build_vertical_pixmap(units, line.is_romaji, px, ruby_px,
                                                family, color, ruby_color,
                                                cell, cell_h, key)
            self._line_cache[slot] = entry

        # 位图内留了 2px 边距给描边，贴图时补回去
        dx = x - 2
        dy = top - shift - 2
        painter.drawPixmap(QPointF(dx, dy), entry["pixmap"])

        # 竖排的悬停范围：这一列文字的实际纵向范围（含右侧注音），
        # 列外的空白不触发；平移/超出框时只算框内可见部分。
        pix_w = entry["pixmap"].width() / max(1.0, entry["pixmap"].devicePixelRatioF())
        zone_top = max(top, dy + 2)
        zone_bottom = min(self.height() - pad, dy + 2 + total_h)
        if zone_bottom - zone_top > 4 and pix_w > 5:
            zone = QRectF(dx + 2, zone_top, pix_w - 4, zone_bottom - zone_top)
            self._hover_zones.append(zone)

        for rect, word, reading, word_occ in entry["hits"]:
            hit_rect = rect.translated(dx, dy)
            if line.is_romaji:
                self._romaji_hits.append(hit_rect)
            elif word:
                self._hit_units.append(
                    (hit_rect, word, reading, line.line_index, word_occ))

        # 竖排的"手动补读音"单字命中区：没有整词注音的列，每个汉字一个格子
        if not line.is_romaji:
            char_pos = 0
            yy = 2.0
            for piece, chars, r_px, unit_h, ruby_h in units:
                if not piece.word:
                    for i, ch in enumerate(chars):
                        if self._is_kanji_char(ch):
                            occ = line.text.count(ch, 0, char_pos + i + 1) - 1
                            self._manual_hits.append((
                                QRectF(dx + 2, dy + yy + i * cell_h,
                                       cell_h, cell_h),
                                ch, occ, line.line_index, line.text,
                                piece.ruby if len(chars) == 1 else "",
                            ))
                char_pos += len(chars)
                yy += unit_h

    def _build_vertical_pixmap(self, units, is_romaji: bool, px: int, ruby_px: int,
                               family: str, color: QColor, ruby_color: QColor,
                               cell: float, cell_h: float, key) -> dict:
        """把一整列（基字 + 右侧注音）渲染成一张透明位图。"""
        total_h = sum(unit[3] for unit in units)
        widest_ruby = max((unit[2] for unit in units if unit[2]), default=0)
        box_w = cell_h + self._ruby_box_w(widest_ruby) + 8
        box_h = total_h + 4
        dpr = max(1.0, self.devicePixelRatioF())
        pixmap = QPixmap(int(math.ceil(box_w * dpr)), int(math.ceil(box_h * dpr)))
        pixmap.setDevicePixelRatio(dpr)
        pixmap.fill(Qt.GlobalColor.transparent)

        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        hits = []
        y = 2.0
        for piece, chars, r_px, unit_h, ruby_h in units:
            # 基字：一个字一格，自上而下
            for i, ch in enumerate(chars):
                if ch.isspace():
                    continue
                self._draw_vertical_char(painter, ch, 2, y + i * cell_h,
                                         cell, px, family, color)
            # 注音：贴在这一串基字的右侧，同样自上而下
            if piece.ruby and r_px:
                rx = 2 + cell_h + px * 0.05
                for j, ch in enumerate(piece.ruby):
                    self._draw_vertical_ruby(painter, ch, rx,
                                             y + j * r_px * 1.06, r_px,
                                             ruby_color)
            if is_romaji:
                hits.append((QRectF(2, y, cell_h + 4, unit_h), "", "", 0))
            elif piece.word:
                width = cell_h + (r_px * 1.3 if ruby_h else 0) + 4
                hits.append((QRectF(2, y, width, unit_h),
                             piece.word, piece.word_reading, piece.word_occ))
            y += unit_h

        painter.end()
        return {"key": key, "pixmap": pixmap, "hits": hits, "total_h": total_h}

    def _draw_vertical_char(self, painter: QPainter, ch: str, x: float, y: float,
                            cell: float, px: int, family: str, color: QColor):
        """竖排画一个基字：默认居中，括号和长音按竖排习惯处理。

        没有做复杂的字格变形，但保证每个字都落在自己的格子里，
        不会跑到字格外面或压到相邻的字。
        """
        painter.setFont(self._make_font(px, QFont.Weight.DemiBold, family))
        rotate = ch in "「」『』（）【】"
        if ch == "ー":
            ch = "｜"       # 竖排里长音符号就是一条竖线
        if ch in "、。，．":
            # 句读点放在格子右上方（日文竖排习惯），仍在格子内
            inner = QRectF(x + cell * 0.10, y + cell * 0.02,
                           cell * 0.85, cell * 0.85)
        else:
            inner = QRectF(x, y, cell, cell)

        if rotate:
            painter.save()
            painter.translate(inner.center())
            painter.rotate(90)
            size = min(inner.width(), inner.height())
            box = QRectF(-size / 2, -size / 2, size, size)
            self._draw_outlined_center(painter, box, ch, color)
            painter.restore()
        else:
            self._draw_outlined_center(painter, inner, ch, color)

    def _draw_vertical_ruby(self, painter: QPainter, ch: str, x: float, y: float,
                            ruby_px: int, color: QColor):
        """竖排注音：一个假名一个小格，贴在基字右侧。"""
        if ch.isspace():
            return
        painter.setFont(self._make_font(ruby_px))
        box = QRectF(x, y, ruby_px * 1.15, ruby_px * 1.08)
        self._draw_outlined_center(painter, box, ch, color)

    # ------------------------------------------------------------------
    # 拖动与缩放（只在解锁态下有效）
    # ------------------------------------------------------------------
    def _corner_size(self) -> int:
        """四角热区边长：约 24 像素，高 DPI 下适当放大，保证能点中。"""
        return max(20, int(24 * max(1.0, min(1.5, self._scale))))

    def _handle_rects(self) -> dict:
        """四个角的鼠标热区（窗口内坐标）。只用于换光标和缩放判定，不绘制。"""
        size = self._corner_size()
        margin = 0
        w, h = self.width(), self.height()
        return {
            "tl": QRectF(margin, margin, size, size),
            "tr": QRectF(w - margin - size, margin, size, size),
            "bl": QRectF(margin, h - margin - size, size, size),
            "br": QRectF(w - margin - size, h - margin - size, size, size),
        }

    def _can_interact(self) -> bool:
        """能不能拖动/缩放：只要解锁就行。

        背景 0% 也允许拖动/缩放：鼠标进入文字或调整菜单栏会让背景临时浮现到
        50%，四角随之变得可点；不再要求"背景本身可见"。
        """
        return not self._locked

    def _corner_at(self, pos) -> str:
        """返回鼠标所在角的名字（tl/tr/bl/br），不在角上返回空串。"""
        for name, rect in self._handle_rects().items():
            if rect.contains(pos):
                return name
        return ""

    def _cursor_for(self, pos):
        """四角显示对角缩放光标，内部显示移动光标。"""
        corner = self._corner_at(pos)
        if corner in ("tl", "br"):
            return Qt.CursorShape.SizeFDiagCursor
        if corner in ("tr", "bl"):
            return Qt.CursorShape.SizeBDiagCursor
        return Qt.CursorShape.SizeAllCursor

    def _over_text(self, pos) -> bool:
        """鼠标是不是压在歌词文字（含罗马音行）上。

        这些位置右键是"改读音"，不应该出现平移光标，
        否则用户会以为拖文字能把窗口挪走。
        """
        for rect in self._hover_zones:
            if rect.contains(pos):
                return True
        for rect in self._romaji_hits:
            if rect.contains(pos):
                return True
        return False

    def _update_hover_cursor(self, pos):
        """按位置切换光标（用户明确要求的规则）：

        - 锁定态：只有解锁按钮可点 → 手型；其余地方窗口是穿透的 → 普通箭头；
        - 四角：对角缩放（tl/br 为 ↘↖，tr/bl 为 ↙↗）；
        - 调整菜单栏按钮：手型；
        - 歌词文字 / 罗马音：普通箭头；
        - 其余背景空白：四向平移箭头。
        """
        if self._locked:
            # 踩过的坑：锁定时鼠标移到解锁按钮上，窗口会临时解除穿透，
            # mouseMoveEvent 也会跟进来重设光标；不在这里单独处理的话，
            # 会被下面的"空白背景"分支改成四向平移箭头。
            self.setCursor(
                Qt.CursorShape.PointingHandCursor
                if self._unlock_button_rect().contains(pos)
                else Qt.CursorShape.ArrowCursor)
            return
        if self._bar_button_at(pos):
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            return
        if self._corner_at(pos):
            self.setCursor(self._cursor_for(pos))
            return
        if self._over_text(pos):
            self.setCursor(Qt.CursorShape.ArrowCursor)
            return
        self.setCursor(Qt.CursorShape.SizeAllCursor)

    def mousePressEvent(self, event):
        """左键：调整菜单栏 → 对应动作，四角 → 缩放，内部 → 移动；右键交给"改读音"。"""
        # 锁定态：正常情况下窗口完全穿透收不到事件。仅当光标压在解锁按钮上时
        # 轮询临时解除了穿透，才会走到这里；此时只认解锁按钮，其余一律不处理。
        if self._locked:
            if event.button() == Qt.MouseButton.LeftButton \
                    and self._unlock_button_rect().contains(event.position()):
                # 按下只记下，松开且仍命中才执行（沿用防误触设计）
                self._pressed_bar = "unlock"
                self.update()
                event.accept()
            return

        if event.button() == Qt.MouseButton.LeftButton and not self._locked:
            pos = event.position()
            # 先判断调整菜单栏：点按钮不能触发拖动
            button = self._bar_button_at(pos)
            if button:
                # 按下只记下来，松开时再执行：
                # 锁头一点就切换穿透的话，鼠标松开可能已经落到下层窗口上，
                # 会在别的程序里多出一次点击。松开再执行就没有这个问题。
                self._stop_hold()
                self._pressed_bar = button
                # ± 按钮：开始计时，按住超过 0.5s 才进入微调
                if button in ("minus", "plus"):
                    self._hold_target = button
                    self._hold_active = False
                    self._hold_enter_timer.start()
                self.update()   # 按下时轻微变暗
                event.accept()
                return

            if self._can_interact():
                corner = self._corner_at(pos)
                # 记下按下时的状态：拖动/缩放都按"按下那一刻"算，不会越拖越偏
                self._press_global = event.globalPosition()
                self._press_rect = self.geometry()
                self._press_base_px = self._base_px
                if corner:
                    self._resize_corner = corner
                    # 按下立刻切到对角缩放光标，拖动过程中一直保持
                    self.setCursor(self._cursor_for(pos))
                    print(f"[窗口] 开始缩放 角={corner} 尺寸={self.width()}x{self.height()}",
                          flush=True)
                else:
                    self._dragging = True
                    # 按住拖动时显示四向平移光标
                    self.setCursor(Qt.CursorShape.SizeAllCursor)
                    print("[窗口] 开始拖动", flush=True)
                event.accept()
                return

        if event.button() == Qt.MouseButton.RightButton and not self._locked:
            pos = event.position()
            # ♪ 的右键功能已取消（和左键重复），右键只剩改读音/罗马音。
            # 罗马音副行先判：它没有"词"的概念，整行都算命中
            for rect in reversed(self._romaji_hits):
                if rect.contains(pos):
                    print(
                        f"[交互] 右键命中罗马音行"
                        f" 位置=({pos.x():.0f},{pos.y():.0f})",
                        flush=True,
                    )
                    self.romaji_edit_requested.emit()
                    event.accept()
                    return
            # 后画的在上层，所以从后往前找，命中最上面的那块
            for rect, word, reading, idx, word_occ in reversed(self._hit_units):
                if rect.contains(pos):
                    print(
                        f"[交互] 右键命中：{word!r}（当前读音 {reading!r}，"
                        f"第 {word_occ + 1} 处） 位置=({pos.x():.0f},{pos.y():.0f})",
                        flush=True,
                    )
                    self.word_edit_requested.emit(word, reading, idx, word_occ)
                    event.accept()
                    return
            # 没有整词注音的汉字：单字命中，交给"手动补读音"
            for rect, ch, occ, idx, text, reading in reversed(self._manual_hits):
                if rect.contains(pos):
                    print(
                        f"[交互] 右键命中未注音汉字：{ch!r} 第{occ + 1}次出现"
                        f" 行号={idx} 当前读音={reading!r}",
                        flush=True,
                    )
                    self.manual_ruby_requested.emit(idx, text, ch, occ)
                    event.accept()
                    return
            print(
                f"[交互] 右键位置 ({pos.x():.0f},{pos.y():.0f}) 没有命中可改的词",
                flush=True,
            )
        super().mousePressEvent(event)

    def _emit_line_picker(self):
        """♪ 的唯一入口：把按钮的全局矩形发给 main，打开选句窗。

        只有左键会走到这里；右键 ♪ 已经取消，避免同一功能有两个入口。
        """
        rect = dict(self._bar_button_rects()).get("align")
        if rect is None:
            return
        global_rect = QRect(
            self.mapToGlobal(rect.topLeft().toPoint()),
            self.mapToGlobal(rect.bottomRight().toPoint()),
        )
        print(
            f"[交互] ♪：打开「跳到这一句」"
            f" 锚点=({global_rect.x()},{global_rect.y()},"
            f"{global_rect.width()}x{global_rect.height()})",
            flush=True,
        )
        self.line_picker_requested.emit(global_rect)

    def _activate_bar(self, name: str):
        """点调整菜单栏上的某一项：发信号给 main 去执行。"""
        if name == "align":
            # 左键 ♪：打开选句窗（右键已取消，不再重复入口）
            self._emit_line_picker()
        elif name == "minus":
            print("[调整菜单栏] −0.5s", flush=True)
            self.offset_step_requested.emit(-500)
        elif name == "reset":
            print("[调整菜单栏] ↺ 复位本曲偏移", flush=True)
            self.offset_reset_requested.emit()
        elif name == "plus":
            print("[调整菜单栏] +0.5s", flush=True)
            self.offset_step_requested.emit(500)
        elif name == "playpause":
            # 一个按钮位管两件事：点击就发一次切换键，图标由 main 按播放状态刷新
            print(f"[调整菜单栏] {'⏸ 暂停' if self._play_state else '▶ 播放'}", flush=True)
            self.play_pause_requested.emit()
        elif name == "menu":
            rect = dict(self._bar_button_rects()).get("menu")
            pos = self.mapToGlobal(rect.center().toPoint()) if rect else self.mapToGlobal(
                QPoint(self.width() // 2, 20))
            print("[调整菜单栏] ⚙ 打开齿轮菜单", flush=True)
            self.settings_menu_requested.emit(pos)
        elif name == "lock":
            print("[调整菜单栏] 🔒 上锁", flush=True)
            self.lock_requested.emit()
        elif name == "unlock":
            print("[调整菜单栏] 🔓 点击解锁按钮", flush=True)
            self.unlock_requested.emit()
        elif name == "hide":
            print("[调整菜单栏] ✕ 隐藏歌词条", flush=True)
            self.hide_requested.emit()

    def mouseMoveEvent(self, event):
        # 按住 ± 后滑出按钮：立刻停止微调并取消这次按压，
        # 避免"按住往回拖"时偏移一直涨。
        if self._pressed_bar in ("minus", "plus"):
            rect = dict(self._bar_button_rects()).get(self._pressed_bar)
            if rect is not None and not rect.contains(event.position()):
                self._stop_hold()
                self._pressed_bar = ""
                self.update()
        if self._resize_corner and self._press_global is not None:
            self._do_resize(event.globalPosition())
            event.accept()
            return
        if self._dragging and self._press_global is not None:
            self._do_move(event.globalPosition())
            event.accept()
            return

        hover = self._bar_button_at(event.position())
        # 兜底：鼠标确实在窗口里移动，就取消淡出/重新淡入。
        # 有些情况（例如另一个窗口短暂盖住又移开）收不到 enterEvent，
        # 只靠 enterEvent 会导致调整菜单栏淡出后再也回不来。
        if not self._locked and (self._bar_target < 1.0 or self._bar_hide_at is not None):
            self._show_bar()
            hover = self._bar_button_at(event.position())
        if hover != self._bar_hover:
            self._bar_hover = hover
            self.update()
        # 光标按位置区分：四角=对角缩放、按钮=手型、文字=箭头、空白=平移
        self._update_hover_cursor(event.position())
        # 0% 背景的悬停提示：移到文字上淡入、移到左右空白或条外淡出
        self._update_bg_hover(event.position())
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        """鼠标移出歌词条：恢复普通光标，并安排调整菜单栏在约 1 秒后淡出。"""
        self._bar_hover = ""
        self._pressed_bar = ""
        self._stop_hold()
        self.unsetCursor()
        self._schedule_bar_hide()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._pressed_bar and event.button() == Qt.MouseButton.LeftButton:
            button = self._pressed_bar
            was_hold = self._hold_active
            self._pressed_bar = ""
            # 无论短按还是长按，松开都要把计时器停掉（长按不能继续走）
            self._stop_hold()
            self.update()   # 松开后恢复悬停/默认颜色
            # 长按已经微调过 → 不再补一次 ±0.5s；短按仍按原逻辑执行
            # 锁定态：_bar_button_at 会返回空，解锁按钮要用专用矩形判定
            if self._locked:
                if button == "unlock" \
                        and self._unlock_button_rect().contains(event.position()):
                    self._activate_bar("unlock")
                event.accept()
                return
            if not was_hold and self._bar_button_at(event.position()) == button:
                self._activate_bar(button)
            event.accept()
            return
        if (self._dragging or self._resize_corner) \
                and event.button() == Qt.MouseButton.LeftButton:
            action = "缩放" if self._resize_corner else "拖动"
            self._dragging = False
            self._resize_corner = ""
            self._press_global = None
            self._press_rect = None
            # 松手后重新判断：还在窗口里就保持浮现，已经甩到窗口外就安排淡出
            self._update_bg_hover(self.mapFromGlobal(QCursor.pos()))
            # 松手才写盘：拖动过程中每帧写文件会卡，也会把磁盘刷爆
            self._commit_geometry(action)
            # 松手后按当前鼠标位置恢复对应光标（缩放/拖动已结束）
            self._update_hover_cursor(self.mapFromGlobal(QCursor.pos()))
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _do_move(self, global_pos):
        """按住内部拖动：整块平移。"""
        if self._press_rect is None:
            return
        dx = global_pos.x() - self._press_global.x()
        dy = global_pos.y() - self._press_global.y()
        self.move(int(round(self._press_rect.x() + dx)),
                  int(round(self._press_rect.y() + dy)))

    def _do_resize(self, global_pos):
        """拖任一角自由缩放：不锁比例，横排字号跟高度、竖排字号跟宽度。"""
        if self._press_rect is None:
            return
        dx = global_pos.x() - self._press_global.x()
        dy = global_pos.y() - self._press_global.y()
        corner = self._resize_corner
        x, y = self._press_rect.x(), self._press_rect.y()
        w, h = self._press_rect.width(), self._press_rect.height()

        # 拖哪个角，哪个角动；对角保持不动
        if "r" in corner:
            w = self._press_rect.width() + dx
        if "l" in corner:
            w = self._press_rect.width() - dx
            x = self._press_rect.x() + dx
        if "b" in corner:
            h = self._press_rect.height() + dy
        if "t" in corner:
            h = self._press_rect.height() - dy
            y = self._press_rect.y() + dy

        # 最小尺寸：至少放得下一行字，别拖成 0
        min_w, min_h = self.min_size()
        if w < min_w:
            if "l" in corner:
                x -= (min_w - w)
            w = min_w
        if h < min_h:
            if "t" in corner:
                y -= (min_h - h)
            h = min_h

        # 字号联动：横排由高度决定、竖排由宽度决定；
        # 用"按下时的字号 × 比例"，避免每帧四舍五入累积成偏差。
        if self.settings.orientation == "vertical":
            ratio = w / max(1.0, float(self._press_rect.width()))
        else:
            ratio = h / max(1.0, float(self._press_rect.height()))
        low, high = settings_store.Settings.FONT_SCALE_RANGE
        min_base = max(14, int(34 * self._scale * low))
        max_base = int(34 * self._scale * high)
        base = max(min_base, min(max_base, int(round(self._press_base_px * ratio))))

        # 先改字号再改几何：几何变化会触发 resizeEvent 的高度兜底，
        # 兜底必须按"新字号"算，否则拖矮时会拿旧字号把窗口又撑回去。
        if base != self._base_px:
            self._base_px = base
            self._ruby_px = max(9, int(base * ruby_layout.RUBY_RATIO))
            self._fm_cache.clear()
        self.setGeometry(int(round(x)), int(round(y)),
                         int(round(w)), int(round(h)))
        # 同步到设置里的字号倍率，松手时直接存盘
        self.settings.font_scale = base / (34 * max(1e-6, self._scale))
        # 字号变小后 content_top 不会跟着等比缩小：再兜一次高度，
        # 防止拖矮窗口时第二排刚好卡在底边外。
        need = self._content_height_need()
        if need and self.height() < need:
            self.setGeometry(self.x(), self.y(), self.width(), need)
        self.update()

    def _commit_geometry(self, action: str):
        """把位置/尺寸/字号写进设置，并通知 main 存盘。"""
        s = self.settings
        s.win_x, s.win_y = self.x(), self.y()
        s.win_w, s.win_h = self.width(), self.height()
        s.geo_orientation = s.orientation
        s.font_scale = self._base_px / (34 * max(1e-6, self._scale))
        s.clamp()
        # 手动拖角也会同步字号倍率（见 _do_resize），这里把"已应用的"快照一起更新。
        # 否则下一次 apply_settings 会以为用户在设置里改了字号，
        # 走 fit_to_font 分支按屏幕重算尺寸，把手动调好的背景打回默认值。
        self._applied_font_scale = float(s.font_scale)
        self._applied_orientation = s.orientation
        print(
            f"[窗口] {action}结束 位置=({self.x()},{self.y()}) "
            f"尺寸={self.width()}x{self.height()} 字号={self._base_px}px "
            f"倍率={s.font_scale:.3f}",
            flush=True,
        )
        self.layout_committed.emit()

    # ------------------------------------------------------------------
    # 右键命中工具
    # ------------------------------------------------------------------
    def visible_words(self):
        """当前画面上可改读音的词（去重、保持显示顺序），用于日志排查。"""
        seen = []
        for _rect, word, reading, _idx, _occ in self._hit_units:
            if all(word != w for w, _r in seen):
                seen.append((word, reading))
        return seen

    def word_hit_points(self):
        """当前画面上每个可改词的屏幕坐标（取命中区中心）。

        只用于日志排查：能直接看到"该点哪里"，实机验证时也方便复现。
        """
        points = []
        for rect, word, reading, _idx, _occ in self._hit_units:
            center = self.mapToGlobal(rect.center().toPoint())
            points.append((word, reading, center))
        return points

    @staticmethod
    def _align_top():
        return int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)

    # 歌词描边颜色：深灰而非纯黑，减轻"死黑"的硬朗感（alpha 216 保持原强度）
    OUTLINE_COLOR = QColor(58, 58, 58, 216)

    def _draw_outlined(self, painter: QPainter, rect: QRectF, text: str,
                       color: QColor):
        """画一段文字，按设置决定要不要描边。

        描边做法：先在上下左右四个方向各画一次深灰（错开 1~2 像素），再画彩色。
        为什么不用 QPen 描边：QPen 的线宽一半向内、一半向外，字会变胖；
        四方向错位画出来的才是均匀的一圈轮廓，背景再亮也能看清。
        """
        if self.settings.outline:
            offset = max(1, self._base_px // 40)
            painter.setPen(self.OUTLINE_COLOR)
            for dx, dy in ((-offset, 0), (offset, 0), (0, -offset), (0, offset)):
                painter.drawText(rect.translated(dx, dy), self._align_top(), text)
        painter.setPen(color)
        painter.drawText(rect, self._align_top(), text)

    def _draw_outlined_center(self, painter: QPainter, rect: QRectF, text: str,
                              color: QColor):
        """和 _draw_outlined 一样，但文字在矩形里居中（竖排每个字用）。"""
        align = int(Qt.AlignmentFlag.AlignCenter)
        if self.settings.outline:
            offset = max(1, self._base_px // 40)
            painter.setPen(self.OUTLINE_COLOR)
            for dx, dy in ((-offset, 0), (offset, 0), (0, -offset), (0, offset)):
                painter.drawText(rect.translated(dx, dy), align, text)
        painter.setPen(color)
        painter.drawText(rect, align, text)

    # ------------------------------------------------------------------
    # 显示后补一刀：确保真的在最上层
    # ------------------------------------------------------------------
    def showEvent(self, event):
        super().showEvent(event)
        if self.settings.always_on_top:
            win_utils.keep_topmost(int(self.winId()))
        # 显示后才开始 0% 背景的悬停轮询（隐藏时没必要占资源）。
        # 注意：本类原先有两个 showEvent，前者被后者覆盖，导致轮询启停从不执行；
        # 已合并为这唯一一个，避免后续依赖它时踩坑。
        self._sync_hover_poll()
        self._sync_lock_hover_poll()
        # 显示时鼠标恰好停在歌词条上：直接淡入调整菜单栏（否则要移出去再进来才看得到）
        if not self._locked and self.rect().contains(self.mapFromGlobal(QCursor.pos())):
            self._show_bar()
