# -*- coding: utf-8 -*-
"""
程序入口：把覆盖层、歌曲识别、音频状态、调试面板、托盘串起来。

启动后的行为：
- 程序启动后默认「未启动」：歌词条隐藏，不识别歌曲、不读歌词、不联网抓词，
  音频探测也不跑（定时器不启动），尽量不占资源；
- 托盘菜单最上方「启动」后才开始：显示歌词条、识别歌曲、跟随播放翻行；
- 上锁（托盘「锁定桌面歌词」）后窗口完全点击穿透，鼠标点到的是下面的窗口；
- 托盘图标可以打开调试面板、启动/停止、锁定/解锁、显示/隐藏歌词条、退出。

运行方式见 outputs/启动说明.md。
"""

import os
import queue
import sys
import threading
import time

from PySide6.QtCore import QEventLoop, QSize, QTimer, Qt
from PySide6.QtGui import QAction, QActionGroup, QCursor, QIcon
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QInputDialog,
    QMenu,
    QMessageBox,
    QSystemTrayIcon,
)

# 注意：furigana（连带 janome 词典约 18MB）和 audio_session（约 6MB）
# 都故意不在这里导入，等真正用到时再导入（见 _ensure_engine / start_running）。
import japanese_variants
import help_window
import hotkeys
import line_picker
import lyric_search_dialog
import lyrics
import ncm_window
import netease_lyrics
import playback_sync
import pronunciation
import reading_tables
import romaji
import settings as settings_store
import smtc
import splash as splash_module
import updater
import win_utils
import app_paths
from debug_panel import DebugPanel
from overlay import TRANSLATION_FONT_RATIO, OverlayWindow
from settings_dialog import SettingsDialog
from version import __version__
from word_edit_dialog import RomajiEditDialog, WordEditDialog

# 刷新间隔（毫秒）。250ms 是为了让换行跟得上歌词（0.7 秒会有明显滞后），
# 实测 CPU 占用仍然很低。
REFRESH_MS = 250

# 直连曾经连上、之后连续读不到进度多久，就自动降级成手动对齐。
# 给客户端重启/页面刷新留一点恢复时间，避免闪断就切走。
DIRECT_DEGRADE_SECONDS = 8.0

# 调试面板：源码版保留（方便继续改造），打包版彻底不开放入口。
# 注意面板对象仍然会创建——它被多个对话框当作父窗口用（self.panel），
# 只是不显示、也没有任何打开路径，功能上等于不存在。
ENABLE_DEBUG_PANEL = not app_paths.IS_FROZEN

# 本地歌词库目录：把「歌名 - 歌手.lrc」放进去，切歌时会自动匹配
LYRICS_DIR = os.path.join(app_paths.DATA_DIR, "lyrics")

# 数据目录：设置、对准补偿、纠错库都放在这里
# 打包版会落在 exe 同级的 data/ 下，整个文件夹搬走数据也在
DATA_DIR = app_paths.DATA_DIR
# 读音纠错库文件（带 schema_version，损坏时自动降级为空库）
PRON_PATH = os.path.join(DATA_DIR, "pronunciations.json")

# 本曲补偿的可信上限（毫秒）。正常手动微调最多几十次 ±500ms，不会超过这个数；
# 超过它说明这条记录是坏的（例如以前误点了相隔几十秒的另一行），
# 如果照单套用，会让 position 变成负数、歌词一直卡在第一行不动。
MAX_TRUSTED_OFFSET_MS = 10000.0

# 图标资源目录（启动画面图标也在 splash.py 里指向这里）
# 打包版是 _internal/assets，源码版是 src/assets
ASSETS_DIR = app_paths.ASSETS_DIR
# 程序图标：多尺寸 ico，任务栏 / Alt+Tab / 将来打包 exe 都用它
APP_ICON_ICO = os.path.join(ASSETS_DIR, "app.ico")

# 托盘图标按尺寸分别准备：16/20/24 是"简化版"（只留主音符+云，防止糊成一团），
# 32/48 是原图的完整细节版。125% 缩放时系统会取 20px 那一档。
TRAY_ICON_SIZES = (16, 20, 24, 32, 48)

# 歌词条一次显示几行（本版没有自动同步，靠托盘手动翻页）
# 注意：必须和 overlay.py 里的 VISIBLE_ROWS 保持一致，否则窗口高度和内容对不上
LINES_PER_PAGE = 2

# 调试面板里要列出来的网易云窗口类名（实测得到的）
NCM_RELATED_CLASSES = {"OrpheusBrowserHost", "DesktopLyrics", "MiniPlayer", "OrpheusMiniPlayer"}


def force_topmost(widget):
    """把窗口压到最前并抢到焦点（真正的 Win32 置顶）。

    踩过的坑：直接写 `user32.SetWindowPos(hwnd, -1, ...)` 在 64 位下是错的。
    `hWndInsertAfter` 是 HWND（指针宽度），不声明 argtypes 时 ctypes 把 -1
    当成 32 位 c_int 传进去，SetWindowPos **直接返回 0 失败**，窗口的
    WS_EX_TOPMOST 根本不会加上。表现就是"代码里写了置顶，实际还是被置顶的
    歌词条压住"。必须用 wintypes.HWND(-1) 按指针宽度传，并先声明 argtypes。
    """
    try:
        widget.raise_()
        widget.activateWindow()
    except Exception:
        pass
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        if not getattr(force_topmost, "_typed", False):
            user32.SetWindowPos.argtypes = [
                wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                ctypes.c_int, ctypes.c_int, wintypes.UINT]
            user32.SetWindowPos.restype = wintypes.BOOL
            user32.BringWindowToTop.argtypes = [wintypes.HWND]
            user32.SetForegroundWindow.argtypes = [wintypes.HWND]
            force_topmost._typed = True
        hwnd = wintypes.HWND(int(widget.winId()))
        user32.SetWindowPos(
            hwnd, wintypes.HWND(-1), 0, 0, 0, 0,
            0x0001 | 0x0002 | 0x0040,   # NOSIZE | NOMOVE | SHOWWINDOW
        )
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    except Exception:
        pass


def make_tray_icon(mode: str = "idle") -> QIcon:
    """托盘图标：加载 assets 下按尺寸切好的 PNG。

    mode 决定底色，图案始终是白色那套：
    - idle  ：未启动（原深蓝灰底）
    - direct：直连网易云且已连上（青绿）
    - manual：手动对齐模式（粉红）

    为什么要"按尺寸各放一张"：QSystemTrayIcon 在不同缩放比例下会要
    16/20/24 等不同像素尺寸，如果只给一张大图让系统硬缩，16px 会糊。
    这里把 16/20/24（简化版）和 32/48（完整细节）都塞进同一个 QIcon，
    系统要哪一档就直接取哪一档，缩放时优先用最接近的现成图。
    """
    prefix = {
        "direct": "tray_icon_direct",
        "manual": "tray_icon_manual",
    }.get(mode, "tray_icon")
    icon = QIcon()
    for size in TRAY_ICON_SIZES:
        icon.addFile(os.path.join(ASSETS_DIR, f"{prefix}_{size}.png"), QSize(size, size))
    return icon


class App:
    """把各个部件组装起来，并负责定时刷新。"""

    def __init__(self, app: QApplication):
        self.app = app
        self.ncm = ncm_window.NcmWatcher()
        # 音频探测器用"缓存会话"的版本：250ms 轮询时不能每次全量枚举（一次 65ms）
        # 音频探测对象等"启动"时再建（见 start_running）：没启动时省下 CoreAudio 那份内存
        self.audio = None
        # 字形对照表在启动时就加载好（表很小），后面注音直接用
        japanese_variants.load_variants()
        # 先读设置，再建覆盖层：字号/颜色/透明度都要在第一次绘制前就位
        self.settings = settings_store.load_settings()
        # 读音纠错库：必须在载入第一份歌词之前读好，否则首屏会用不到用户的纠错
        self.pron = pronunciation.PronStore(PRON_PATH)
        self.overlay = OverlayWindow(self.settings)
        # 覆盖层右键某个词 → 交给 edit_reading 弹窗修改
        self.overlay.word_edit_requested.connect(self.edit_reading)
        # 右键"没有注音的汉字" → 手动补读音（按 行 + 汉字 + 出现序号 定位）
        self.overlay.manual_ruby_requested.connect(self.edit_manual_reading)
        # 覆盖层右键罗马音副行 → 修改这一行的罗马音
        self.overlay.romaji_edit_requested.connect(self.edit_romaji_line)
        # 拖动/缩放结束时覆盖层已经把新几何写进 settings，这里负责存盘
        self.overlay.layout_committed.connect(self._save_layout)
        # 顶部调整菜单栏：覆盖层只报"点了哪个"，具体动作都在 App 里做
        # ♪ 左键/右键都打开选句窗；选句窗里点某一句 = 以该行行首时间为真值校准
        self.overlay.line_picker_requested.connect(self.open_line_picker)
        self.overlay.offset_step_requested.connect(self.adjust_song_offset)
        # 复位：只清本曲偏移，不动秒表累计时间和整体补偿
        self.overlay.offset_reset_requested.connect(self.reset_song_offset)
        # 长按 ±：每个步进也是同一个"绝对值 ± delta"入口，不会另走一套累加
        self.overlay.offset_fine_step_requested.connect(self.adjust_song_offset)
        self.overlay.settings_menu_requested.connect(self.open_gear_menu)
        self.overlay.lock_requested.connect(self.lock_overlay)
        self.overlay.unlock_requested.connect(self.unlock_overlay)
        # ▶/⏸ 共用一个按钮位：点一下就发一次切换键，图标由播放状态实时驱动
        self.overlay.play_pause_requested.connect(self._toggle_play_pause)
        self.overlay.hide_requested.connect(self.hide_overlay)
        self.panel = DebugPanel()
        self.settings_dialog = None

        self.last_ncm = None
        self.last_audio = None
        self.last_status = ""
        self.refresh_count = 0
        self.started_at = time.strftime("%H:%M:%S")

        # ---- 歌词与注音 ----
        # 注音引擎要加载 janome 词典，比较占内存。未启动时先不建，
        # 第一次真正要读歌词时再创建（满足"没启动就尽量不占资源"）。
        self.engine = None
        self.doc = None            # 当前歌词（lyrics.LyricDoc）
        self.annotated = []        # 注音后的每一行（furigana.AnnotatedLine）
        self.view_lines = []       # 参与排版的"原文行"（不含翻译，翻译单独挂在下面）
        self.view_romaji = []      # 与 view_lines 一一对应的自动罗马音
        self.page_start = 0        # 当前唱到第几条原文行（0 开始）
        self._last_song = ""       # 上一轮识别到的歌名，用来判断"切歌了"
        self._last_artist = ""     # 上一轮的歌手；同名不同歌手也要算切歌
        self._lyric_error = ""     # 歌词加载失败的说明
        # 当前显示的歌词来自哪个文件（删除错误歌词用；空 = 没有可删的文件）
        self._lyric_path = ""
        # 当前歌词属于哪首歌（"歌名|歌手"）；切歌后旧歌词立即失效，避免串词
        self._lyric_owner = ""
        # 手动联网搜词窗口：留引用，防止被回收；同一时间只开一个
        self._search_dialog = None

        # ---- 播放同步 ----
        self.clock = playback_sync.PlaybackClock()   # 只在出声时走动的秒表
        # 整体时间补偿：所有歌曲都叠加（实际位置 = 原始 + 本曲补偿 + 整体补偿）
        self.clock.extra_ms = float(self.settings.global_offset_ms)
        # SMTC 探测器：第一次「启动」时才创建（未启动不建线程、不导入 WinRT）
        self.smtc = None
        # 「跳到这一句」弹窗：留着引用，防止被 Python 提前回收
        self._line_picker = None
        # 托盘左键的"关于"卡片：复用同一个窗口，避免连点叠出多个
        self._about_splash = None
        # 帮助窗口：复用同一个实例，关了再点还能打开
        self._help_dialog = None
        self.offsets = playback_sync.OffsetStore()   # 按歌曲记住的对准补偿
        self.sync_stats = playback_sync.SyncStats()  # 换行延迟统计（排障用）
        # ---- 网易云直连：用客户端真实进度当锚点（唯一写操作是选句窗跳转）----
        # 默认关闭。开启时才创建探测器（后台线程 + 本地调试端口）。
        self.prog = None
        self._seek_grace_until = 0.0      # 刚跳转后的静默期：等读数真的变过来再锚定
        self._seek_pending_label = ""     # 跳转成功后要显示的句子说明（等后台结果）
        self._anchor_prev_pos = None      # 上一次读数（判"拖动跳变"用）
        self._anchor_prev_at = 0.0        # 上一次读数的 monotonic 时刻
        self._anchor_prev_playing = False
        self._anchor_frozen_since = 0.0   # 读数开始冻住的时刻（0 = 没冻住）
        self._anchor_play_since = 0.0     # 这一轮「开始播放」的时刻（冻结判定的起算点）
        self._anchor_ref_pos = None       # 进度参考点：位置至少前进 1 秒才刷新
        self._anchor_ref_at = 0.0         # 参考点对应的时刻
        self._anchor_frozen_warned = False
        self._anchor_mismatch_warned = False
        self._anchor_last_log = 0.0
        self._anchor_title_note = ""
        self._anchor_degraded = ""        # 降级原因（空 = 正常使用锚点）
        # 直连自动降级：曾经连上过、之后连续读不到进度 → 切回手动对齐
        self._direct_ok_seen = False      # 这一轮启动后是否成功连上过
        self._direct_fail_since = None    # 连接中断开始时刻（monotonic）
        self.timed_all = []        # [(time_ms, AnnotatedLine)]，与 annotated 一一对应
        self.view_timed = []       # 只含原文行，与 view_lines 一一对应
        # 原文行下标 -> 它的中文翻译行（没有就是缺省）。索引只按原文行编号，
        # 翻译不参与编号，这样"第 i 行固定占 i%2 槽位"才不会被翻译打乱。
        self.trans_map = {}
        self.sync_enabled = False  # 当前歌词是否带时间轴、能否自动翻行

        # ---- 启动 / 停止 与 锁定 ----
        # 程序打开后默认「未启动」：歌词条隐藏、定时器不启动、不判断歌曲、
        # 不读歌词、不联网抓词、也不做音频探测，尽量不占资源。
        # 「未启动」不写进设置，每次打开都是未启动；
        # 锁定状态则从设置里恢复：上次关掉时是锁定，这次启动后也保持锁定。
        self.running = False
        self.locked = bool(self.settings.locked)
        self._stop_at = None                # 停止时刻（monotonic），用于重启后补时间
        self._stopped_while_playing = False  # 停止那一刻是不是还在播放

        # ---- 联网抓词 ----
        # 网络请求放在后台线程，抓完通过队列交给主线程（界面不能被网络卡住）
        self._fetch_queue = queue.Queue()
        # 重启网易云是"关进程 + 等退出 + 再启动"的慢操作，放到后台线程做；
        # 结果用这个队列交回主线程，避免界面卡住。
        self._ncm_restart_queue = queue.Queue()
        self._ncm_restarting = False
        self._ncm_restart_timer = QTimer()
        self._ncm_restart_timer.setInterval(100)
        self._ncm_restart_timer.timeout.connect(self._drain_ncm_restart)
        self._fetching = ""         # 正在抓的歌曲 key；空 = 空闲
        self._fetch_tried = {}      # key -> 上次尝试时刻（失败后 10 分钟内不重试）
        self._last_fetch_meta = {}  # 最近一次抓词用到的曲目信息（调试面板显示）

        self._build_tray()
        # 托盘菜单已经建好：把锁定状态的文案同步成"上次关闭前的状态"。
        # 覆盖层的实际穿透设置在真正「启动」时再套用（见 start_running）。
        self._update_lock_action()

        # ---- 更新检查 ----
        # 和联网抓词一样：后台线程去请求，结果放进队列，主线程用定时器取。
        # 这样 GitHub 慢或不通时，界面完全不会卡。
        self._update_queue = queue.Queue()
        self._update_checking = False       # 同一时间只允许一次检查
        self._available_update = None       # 最近一次发现的新版本（更新信息）
        self._update_timer = QTimer()
        self._update_timer.setInterval(200)
        self._update_timer.timeout.connect(self._drain_update_queue)
        self._update_timer.start()
        # 启动 2.5 秒后再查，避开启动最忙的时候；失败静默，不打扰用户
        QTimer.singleShot(2500, lambda: self.check_updates(silent=True))

        # ---- 全局快捷键 ----
        # 没有默认值：settings.json 里有哪一项就注册哪一项。
        # 注册失败（比如被别的程序占用）不会静默吞掉，会打日志 + 托盘气泡提示。
        self.hotkeys = hotkeys.HotkeyManager(self.app)
        self.hotkeys.triggered.connect(self._on_hotkey)
        self._register_saved_hotkeys()

        # 定时器建好但先不启动：点托盘「启动」后才开始轮询
        self.timer = QTimer()
        self.timer.timeout.connect(self.refresh)

        # 启动 0.4 秒后把窗口的真实几何与 DPI 打到控制台，
        # 方便排查"高缩放下位置/大小不对"这类只在实机才出现的问题
        QTimer.singleShot(400, self.log_geometry)

        # 调试入口：带 --panel 启动时直接把调试面板打开（排障时省得点托盘）
        # 打包版不支持该参数
        if ENABLE_DEBUG_PANEL and "--panel" in sys.argv:
            QTimer.singleShot(500, self.show_panel)

    def log_geometry(self):
        """打印覆盖层与屏幕的几何信息（只用于排障）。"""
        geo = self.overlay.geometry()
        screen = self.overlay.screen()
        print(
            f"[几何] 覆盖层=({geo.x()},{geo.y()}) {geo.width()}x{geo.height()} "
            f"DPR={self.overlay.devicePixelRatioF():.2f} "
            f"屏幕={screen.name() if screen else '?'} "
            f"{screen.size().width() if screen else 0}x{screen.size().height() if screen else 0} "
            f"dpi={screen.logicalDotsPerInch() if screen else 0:.0f}",
            flush=True,
        )

    # ------------------------------------------------------------------
    # 启动 / 停止 / 锁定
    # ------------------------------------------------------------------
    def toggle_running(self):
        """托盘「启动 / 停止」：在两种状态之间切换。"""
        if self.running:
            self.stop_running()
        else:
            self.start_running()

    def start_running(self):
        """开始识别歌曲、读歌词、跟随播放。

        停止期间如果歌一直在播，秒表要按经过的时间补回来，
        否则重新启动后会停在停止那一刻的位置（歌词明显落后）。
        """
        if self.running:
            return
        self.running = True
        self.act_run.setText("停止")
        self.act_visible.setEnabled(True)
        # 启动 SMTC 探测器：暂停判定以它的 PlaybackStatus 为第一依据
        self._ensure_smtc()

        # 停止时正在播放 → 把停掉的那段时间补给秒表；暂停过就交给用户在选句窗选一句
        if self._stop_at is not None and self._stopped_while_playing:
            gap_ms = (time.monotonic() - self._stop_at) * 1000.0
            if gap_ms > 0:
                self.clock.shift(gap_ms)
                print(f"[启动] 补回停止期间的播放时间 {gap_ms:.0f}ms", flush=True)
        self._stop_at = None
        self._stopped_while_playing = False

        # 恢复锁定状态（停止不会改变锁定）
        self.overlay.set_locked(self.locked)
        # 重启后默认重新显示（用户上次点过 ✕ 隐藏也没关系，启动就是要看到歌词）
        self.act_visible.blockSignals(True)
        self.act_visible.setChecked(True)
        self.act_visible.blockSignals(False)
        self.overlay.setVisible(True)
        self.overlay.reposition()
        if self.settings.always_on_top:
            win_utils.keep_topmost(int(self.overlay.winId()))
        if not self.view_lines:
            self.overlay.set_slots(None, None, 0)
            self.overlay.set_lyric_hint("已启动，等待网易云播放…")

        # 音频探测只有播放时才用得上：在这里（启动时）才创建，未启动时不占这份内存
        if self.audio is None:
            import audio_session
            self.audio = audio_session.AudioProbe()

        # 网易云直连：开关打开才建探测器（只读进度；选句窗跳转时才排一次 seek）
        self._sync_progress_probe()
        self._sync_mode_actions()
        self._update_tray_icon()

        self.timer.start(REFRESH_MS)
        # 立即刷一次：不用等 250ms，启动瞬间就能识别到当前播放
        self.refresh()
        print("[状态] 已启动：开始识别歌曲 / 读取歌词 / 跟随播放", flush=True)

    def stop_running(self):
        """停止一切探测：隐藏歌词条、停掉定时器。"""
        if not self.running:
            return
        self.running = False
        self.act_run.setText("启动")
        self.act_visible.setEnabled(False)
        self._stopped_while_playing = self.clock.playing
        self._stop_at = time.monotonic()
        # 先把秒表结算到停止这一刻，避免停止期间继续"走"
        self.clock.set_playing(False)
        # 停止 SMTC 探测：不查会话、不占资源
        if self.smtc is not None:
            self.smtc.set_active(False)
        # 停止直连：断开调试端口，不占客户端
        if self.prog is not None:
            self.prog.set_active(False)
        self._reset_anchor_state()
        self._sync_mode_actions()
        self._update_tray_icon()
        self.timer.stop()
        self.overlay.hide()
        self.tray.setToolTip("网易云振假名桌面歌词 - 未启动")
        print("[状态] 已停止：歌词条隐藏，歌曲识别 / 歌词 / 联网 / 音频探测全部暂停",
              flush=True)

    def toggle_lock(self):
        """托盘「锁定/解锁桌面歌词」。

        上锁后窗口完全点击穿透，调整菜单栏、四角热区、右键改读音全部失效；
        解锁只能从托盘来，免得点歌词时误把自己锁死。
        """
        self.locked = not self.locked
        self.overlay.set_locked(self.locked)
        self._update_lock_action()
        # 记住这次锁定状态：下次打开程序沿用（锁定就还是锁定，解锁就还是解锁）
        self.settings.locked = self.locked
        settings_store.save_settings(self.settings)
        print(
            f"[锁定] {'已上锁：窗口完全穿透，鼠标操作全部关闭' if self.locked else '已解锁：可以拖动 / 缩放 / 右键改读音'}"
            f"（运行状态={'已启动' if self.running else '未启动'}）",
            flush=True,
        )

    def _update_lock_action(self):
        """托盘菜单项文字跟着锁定状态走。"""
        self.act_lock.setText("解锁桌面歌词" if self.locked else "锁定桌面歌词")

    def lock_overlay(self):
        """调整菜单栏的锁头：只负责上锁（已锁定就不重复操作）。"""
        if not self.locked:
            self.toggle_lock()

    def unlock_overlay(self):
        """锁定态悬停浮现的解锁按钮：只负责解锁（已解锁就不重复操作）。

        复用 toggle_lock() 这一唯一入口，保证 self.locked 与 overlay._locked 不脱节；
        托盘菜单文字、调试面板状态也由 toggle_lock 一并同步。
        """
        if self.locked:
            self.toggle_lock()
            print("[覆盖层] 悬停解锁按钮：已解锁桌面歌词", flush=True)

    def _toggle_play_pause(self):
        """调整菜单栏的播放/暂停按钮：发一次系统媒体键，并立即翻转图标。

        ▶ 与 ⏸ 是同一个位置：暂停时显示 ▶、播放中显示 ⏸。
        点击先乐观翻转图标（不然要等下一拍 250ms 轮询才变，手感发钝），
        真实状态随后由 refresh() 里的音频判定校正：
        如果媒体键没被任何播放器响应，图标会在下一拍自己复原。
        仍然只用 keybd_event 模拟按键，不注入网易云进程、不改它的内存。
        """
        self.overlay.flip_play_state()
        ok = win_utils.send_media_play_pause()
        print(f"[控制] 播放/暂停媒体键：{'已发送' if ok else '发送失败'}", flush=True)

    def hide_overlay(self):
        """调整菜单栏的 ✕：隐藏歌词条，并把托盘勾选同步成"未显示"。"""
        self.act_visible.blockSignals(True)
        self.act_visible.setChecked(False)
        self.act_visible.blockSignals(False)
        self.overlay.hide()
        print("[覆盖层] 已隐藏歌词条（可从托盘「显示歌词条」恢复）", flush=True)

    # ------------------------------------------------------------------
    # 播放同步
    # ------------------------------------------------------------------
    def _song_key(self) -> str:
        """当前歌曲的标识：优先用网易云窗口里的「歌名|歌手」。

        必须和切歌（_on_song_changed）用同一套 key，否则会出现
        "±0.5 写进 A 套、重启读 B 套"的错位：偏移看起来自己丢了。
        窗口标题读不到时才退回歌词标签。
        """
        ncm = self.last_ncm
        if ncm is not None and (ncm.song or ncm.artist):
            return playback_sync.make_song_key(ncm.song, ncm.artist)
        title = self.doc.title if self.doc else ""
        artist = self.doc.artist if self.doc else ""
        return playback_sync.make_song_key(title, artist)

    def _song_pair(self):
        """当前歌曲的 (歌名, 歌手)。

        优先用正在播放的（网易云窗口读到的），因为纠错库按"这首歌"绑定；
        还没识别到歌曲时退回歌词里的标题。
        """
        if self.last_ncm is not None and self.last_ncm.song:
            return self.last_ncm.song, self.last_ncm.artist
        if self.doc is not None:
            return self.doc.title, self.doc.artist
        return "", ""

    def _overrides(self) -> dict:
        """取"当前这首歌最终生效的纠错表"（本曲覆盖全局，词典默认不在这张表里）。"""
        title, artist = self._song_pair()
        return self.pron.merged_for(title, artist)

    def _override_kinds(self) -> dict:
        """取"当前这首歌最终生效的读音类型表"（平假名/英文）。"""
        title, artist = self._song_pair()
        return self.pron.merged_kinds_for(title, artist)

    def _occurrence_lists(self, lines):
        """给每一行取"只在当前这一处"的读音，供批量注音时逐行套用。

        返回两个与 lines 一一对应的列表：
        overrides_list[i] = {(词, 该行第几处): 读音}
        kinds_list[i]     = {(词, 该行第几处): 类型}
        """
        title, artist = self._song_pair()
        overrides_list = []
        kinds_list = []
        for index, line in enumerate(lines):
            overrides, kinds = self.pron.occurrences_for(
                title, artist, index, line.text)
            overrides_list.append(overrides)
            kinds_list.append(kinds)
        return overrides_list, kinds_list

    def _reading_candidates(self, word: str, occurrence_value: str = ""):
        """给「修改读音」弹窗准备候选读音：单处 → 本曲 → 全局 → 内置多音字表。

        为什么按这个顺序：单处/本曲/全局是用户自己改过的，最值得复用，排前面；
        内置表只是"常见读法提示"，放最后。
        只有来自单处/本曲/全局的候选才带来源标记，
        内置候选不标任何等级标签，避免让人误以为是"默认/常用/音读/训读"。
        """
        title, artist = self._song_pair()
        song_map, global_map = self.pron.maps_for(title, artist)
        result = []
        seen = set()

        def add(value, tag):
            value = (value or "").strip()
            if not value or value in seen:
                return
            seen.add(value)
            result.append((value, tag))

        add(occurrence_value, "这一处")
        add(song_map.get(word), "本曲")
        add(global_map.get(word), "全局")
        for value in reading_tables.candidates_for(word):
            add(value, "")
        return result

    # ------------------------------------------------------------------
    # 读音纠错
    # ------------------------------------------------------------------
    def edit_reading(self, word: str, reading: str,
                     line_index: int = -1, word_occ: int = 0):
        """覆盖层右键某个词：先弹一个小菜单确认"改的是哪个词"，再开编辑窗口。

        line_index / word_occ 是这个词所在的行和"本行第几处"，
        用来支持"只改当前这一处"（同一个词不同位置读法不同）。
        """
        print(
            f"[纠错] 打开右键菜单：词={word!r} 当前读音={reading!r} "
            f"行={line_index + 1} 第{word_occ + 1}处",
            flush=True,
        )
        title, artist = self._song_pair()
        song_label = f"{title or '未知歌曲'} — {artist or '未知歌手'}"
        menu = QMenu(self.overlay)
        # 第一行只做说明、不可点：让用户确认词和当前读音没点错
        header = menu.addAction(f"原文：{word}    当前读音：{reading or '（无）'}")
        header.setEnabled(False)
        menu.addSeparator()
        act_edit = menu.addAction("修改读音…")
        # 延迟一点点再弹窗口：菜单被"回车"触发时，这条回车消息可能还在队列里，
        # 窗口一出现就会被当成"确认"直接保存旧读音（实测踩过）。
        # 等菜单完全关闭、消息处理完再打开，用户才来得及输入。
        act_edit.triggered.connect(
            lambda: QTimer.singleShot(
                150, lambda: self._open_word_dialog(
                    word, reading, song_label, line_index, word_occ)
            )
        )
        menu.exec(QCursor.pos())

    def _open_word_dialog(self, word: str, reading: str, song_label: str,
                          line_index: int = -1, word_occ: int = 0):
        """弹出编辑窗口，保存后立刻重算整份歌词。"""
        title, artist = self._song_pair()
        # 取这一处的整行文本：单处读音按「行号 + 整行文本」定位，歌词变了不会串行
        line_text = ""
        if 0 <= line_index < len(self.doc.lines):
            line_text = self.doc.lines[line_index].text
        # 当前自定义读音存在哪个范围（单处/本曲/全局）；弹窗据此预选，删除时不会删错
        current_scope = self.pron.occurrence_scope_for(
            title, artist, line_index, line_text, word, word_occ)
        # 单处读音优先，其次本曲/全局，最后是当前显示读音
        occurrence_value = self.pron.occurrence_reading(
            word, word_occ, title, artist, line_index, line_text)
        current_custom = (occurrence_value
                          or self.pron.get_reading(word, title, artist)
                          or reading)
        # 当前自定义读音和类型：即使当前模式不显示它，弹窗也能正确预填
        current_kind = (self.pron.occurrence_kind(
            word, word_occ, title, artist, line_index, line_text)
            or self.pron.reading_kind(word, title, artist))
        # 候选：这一处 / 本曲 / 全局里已存过的读音 + 内置常用多音字表
        dialog = WordEditDialog(
            word, current_custom, song_label, parent=None,
            candidates=self._reading_candidates(word, occurrence_value),
            scope=current_scope or pronunciation.SCOPE_SONG,
            kind=current_kind)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        new_reading, scope, kind = dialog.values()

        scope_name = {
            pronunciation.SCOPE_OCCURRENCE: "仅当前字词",
            pronunciation.SCOPE_GLOBAL: "全局",
        }.get(scope, "仅本曲")
        kind_name = {
            pronunciation.KIND_HIRAGANA: "平假名",
            pronunciation.KIND_ENGLISH: "英文",
        }.get(kind, kind)
        # 留空 = 删除当前范围的自定义读音，恢复默认
        if line_text and line_index >= 0:
            saved = self.pron.set_occurrence_reading(
                word, new_reading, word_occ, line_index, line_text,
                scope, title, artist, kind)
        else:
            # 拿不到行号/行文本（极少见）时退回按词生效，至少不会丢改动
            saved = self.pron.set_reading(
                word, new_reading, scope, title, artist, kind)
        # 先改内存再重算：即使存盘失败，本次使用也立刻生效（只是重启后会丢）
        self._reannotate()
        if self.panel.isVisible():
            self.panel.set_report(self._build_report(
                self.last_ncm, self.last_audio, self.last_status))
        if new_reading:
            action = "已保存并生效" if saved else "已生效但存盘失败"
        else:
            action = "已删除自定义读音" if saved else "已删除但存盘失败"
        print(
            f"[纠错] {action}"
            f"：词={word!r} 原读音={reading!r} → 新读音={new_reading!r}"
            f" 类型={kind_name} 范围={scope_name}"
            f" 行={line_index + 1} 第{word_occ + 1}处 歌曲={song_label}",
            flush=True,
        )

    def edit_manual_reading(self, line_index: int, line_text: str,
                            char: str, occ: int):
        """右键一个没有注音的汉字：弹同一个编辑窗口，补上读音。

        定位规则：歌曲 + 行号 + 整行文本 + 汉字 + 该字在行内的出现序号。
        这样同一行同一个字出现两次时，只改点中的那一处。
        """
        title, artist = self._song_pair()
        song_label = f"{title or '未知歌曲'} — {artist or '未知歌手'}"
        # 当前这条手动补读音存在哪个范围；弹窗据此预选，删除时不会删错
        current_scope = self.pron.manual_scope_for(
            title, artist, line_index, line_text, char, occ)
        current = self.pron.manual_for(title, artist, line_index, line_text) \
            .get((char, occ), "")
        dialog = WordEditDialog(
            f"{char}（第 {occ + 1} 个）", current, song_label, parent=None,
            candidates=self._reading_candidates(char),
            scope=current_scope or pronunciation.SCOPE_SONG,
            show_kind=False,
            # 手动补读音本身就是按"这一行这一个字"存，不需要再给单处选项
            show_occurrence=False)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        new_reading, scope, _kind = dialog.values()

        scope_name = "全局" if scope == pronunciation.SCOPE_GLOBAL else "仅本曲"
        # 留空 = 删除当前范围的这条手动补读音，恢复默认
        saved = self.pron.set_manual_reading(
            char, new_reading, occ, line_index, line_text, scope, title, artist)
        # 整份重算：同一行其他位置、其他行都不会被误改
        self._reannotate()
        if self.panel.isVisible():
            self.panel.set_report(self._build_report(
                self.last_ncm, self.last_audio, self.last_status))
        if new_reading:
            action = "已保存并生效" if saved else "已生效但存盘失败"
        else:
            action = "已删除手动补读音" if saved else "已删除但存盘失败"
        print(
            f"[纠错] {action}"
            f"：手动补读音 行={line_index + 1} 汉字={char!r}"
            f" 第{occ + 1}次出现 → {new_reading!r}"
            f" 范围={scope_name} 歌曲={song_label}",
            flush=True,
        )

    def edit_romaji_line(self):
        """右键罗马音副行：修改"当前这一行"的罗马音。

        保存规则：
        - 有内容 → 按「歌曲 + 行号」存一条覆盖，优先于自动转写；
        - 留空   → 删除这条覆盖，回到自动转写。
        改完只更新当前行并重画，不整份重算，避免页码被秒表带跑。
        """
        if not self.view_lines or not (0 <= self.page_start < len(self.view_lines)):
            return
        index = self.page_start
        title, artist = self._song_pair()
        song_label = f"{title or '未知歌曲'} — {artist or '未知歌手'}"
        current = self.view_romaji[index] if index < len(self.view_romaji) else ""
        line_text_before = self.view_lines[index].text
        dialog = RomajiEditDialog(
            line_text_before, current, song_label, parent=None)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        # 弹窗打开期间定时刷新还在跑，可能已经切歌并清空了歌词。
        # 保存前重新确认"还是同一首歌、同一行"，否则会把旧歌词的罗马音写进新歌。
        title_now, artist_now = self._song_pair()
        if (title_now, artist_now) != (title, artist):
            QMessageBox.information(
                None, "歌曲已切换", "编辑期间歌曲已经切换，本次罗马音修改没有保存。")
            return
        if (index >= len(self.view_lines)
                or self.view_lines[index].text != line_text_before):
            QMessageBox.information(
                None, "歌词已变化", "当前歌词已经刷新，本次罗马音修改没有保存。")
            return

        new_text = dialog.value()
        saved = self.pron.set_romaji(new_text, index, title, artist)
        # 立即生效：空输入时用自动转写补上，画面不会出现空行
        auto_text = romaji.line_to_romaji(self.view_lines[index])
        self.view_romaji[index] = new_text or auto_text
        self._apply_lyrics()
        if self.panel.isVisible():
            self.panel.set_report(self._build_report(
                self.last_ncm, self.last_audio, self.last_status))
        action = "已保存手改罗马音" if new_text else "已恢复自动转写"
        print(
            f"[罗马音] {action}{'' if saved else '（存盘失败，本次仍生效）'}"
            f"：第 {index + 1} 行 = {self.view_romaji[index]!r}"
            f" 歌曲={song_label}",
            flush=True,
        )

    def _ensure_engine(self):
        """第一次需要注音时才创建分词器（启动前不加载词典，省内存）。"""
        if self.engine is None:
            import furigana   # 延迟导入：连带 janome 词典，只在真要注音时才付这份内存
            self.engine = furigana.FuriganaEngine()
            print("[注音] 已初始化日文分词器（首次使用）", flush=True)
        return self.engine

    def _apply_manual_readings(self):
        """把用户手动补的读音套到刚注音完的整份歌词上。

        必须在每次 annotate_lines 之后调用：初始化、改读音、改罗马音、
        切歌等所有会重算歌词的路径都会经过这里，补的读音才不会丢。
        """
        if self.doc is None or not self.annotated:
            return
        import furigana   # 延迟导入，和 _ensure_engine 用的是同一个模块对象
        title, artist = self._song_pair()
        for index, (line, ann) in enumerate(zip(self.doc.lines, self.annotated)):
            ann.line_index = index
            manual = self.pron.manual_for(title, artist, index, line.text)
            if manual:
                furigana.apply_manual_readings(ann, manual)

    def _reannotate(self):
        """用最新的纠错表把整份歌词重新注音。

        为什么整份重算：同一个词可能在后面几行再次出现，也可能跨页显示；
        只改"当前这一行"会出现"这行变了、下一行又变回去"的假象。
        整份重算只要几十毫秒，代价可以接受。
        """
        if self.doc is None or not self.doc.lines:
            return
        started = time.time()
        overrides = self._overrides()
        # 逐行的"单处读音"：同一个词在不同位置可以读不同的音
        occ_overrides, occ_kinds = self._occurrence_lists(self.doc.lines)
        self.annotated = self._ensure_engine().annotate_lines(
            [line.text for line in self.doc.lines], overrides,
            flags=[line.is_translation for line in self.doc.lines],
            log_key=f"{self.doc.title}|{self.doc.artist}",
            log_label=f"{self.doc.title or '未知歌曲'} / {self.doc.artist or '未知歌手'}",
            katakana_mode=self.settings.katakana_mode,
            override_kinds=self._override_kinds(),
            occurrence_overrides_list=occ_overrides,
            occurrence_kinds_list=occ_kinds)
        self._align_translation_flags()
        self._apply_manual_readings()
        self.timed_all = list(zip([line.time_ms for line in self.doc.lines], self.annotated))
        # _rebuild_view 会重建原文行 / 译文 / 罗马音，并按当前播放位置重新摆好页面（内部会重绘）
        self._rebuild_view()
        self._log_override_hits()
        cost = (time.time() - started) * 1000
        print(f"[纠错] 已重算 {len(self.doc.lines)} 行（{cost:.0f}ms），画面已刷新", flush=True)

    def _log_override_hits(self):
        """日志里说明纠错是否真的作用到了当前歌词（验证范围用）。"""
        title, artist = self._song_pair()
        song_map, global_map = self.pron.maps_for(title, artist)
        if not song_map and not global_map:
            return
        words = {
            piece.word
            for line in self.annotated
            for piece in line.pieces
            if piece.word
        }
        hit_song = sorted(w for w in words if w in song_map)
        hit_global = sorted(w for w in words if w in global_map and w not in song_map)
        print(
            f"[纠错] 当前歌词命中的纠错：仅本曲 {len(song_map)} 条"
            f"（{('、'.join(hit_song)) or '无'}） / 全局 {len(global_map)} 条"
            f"（{('、'.join(hit_global)) or '无'}）",
            flush=True,
        )

    def export_pronunciations(self, parent=None):
        """把纠错库另存为 JSON，方便备份或换机带走。

        parent 是弹窗的父窗口：从「更多设置 → 纠错库」点进来时传设置窗口，
        这样文件对话框和提示框会显示在设置窗口上面，而不是背后。
        """
        parent = parent or self.panel
        os.makedirs(DATA_DIR, exist_ok=True)
        default = os.path.join(DATA_DIR, "pronunciations_export.json")
        path, _ = QFileDialog.getSaveFileName(
            parent, "导出自定义注音库", default, "JSON 文件 (*.json)"
        )
        if not path:
            return
        if self.pron.export_to(path):
            print(f"[纠错] 已导出纠错库（读音 + 罗马音）→ {path}", flush=True)
            QMessageBox.information(
                parent, "导出成功",
                f"自定义注音库（读音 + 罗马音）已导出到：\n{path}")
        else:
            QMessageBox.warning(parent, "导出失败", "写文件失败，详情见控制台日志。")

    def import_pronunciations(self, parent=None):
        """从 JSON 导入纠错库（合并进当前库，同名条目以导入文件为准）。

        parent 说明同 export_pronunciations：让弹窗压在设置窗口上面。
        """
        parent = parent or self.panel
        path, _ = QFileDialog.getOpenFileName(
            parent, "导入自定义注音库", DATA_DIR, "JSON 文件 (*.json)"
        )
        if not path:
            return
        added, _skipped = self.pron.import_from(path)
        if added:
            self._reannotate()
            print(f"[纠错] 已从 {path} 导入 {added} 条并生效", flush=True)
            QMessageBox.information(
                parent, "导入完成",
                f"已导入 {added} 条纠错（读音 + 罗马音），当前歌词已按新内容重算。",
            )
        else:
            print(f"[纠错] 导入没有新增条目：{path}", flush=True)
            QMessageBox.warning(
                self.panel, "导入失败",
                "没有读到可用的纠错条目，文件可能不是本工具导出的 JSON。",
            )

    # ------------------------------------------------------------------
    # 数据维护（更多设置里的两个按钮）
    # ------------------------------------------------------------------
    def clean_lyrics_cache(self):
        """只删联网抓词的歌词缓存，绝不动纠错库和对准记忆。"""
        parent = self.settings_dialog or self.panel
        existing = netease_lyrics.count_lrc_files(LYRICS_DIR)
        if existing == 0:
            QMessageBox.information(parent, "清理歌词缓存", "歌词库目录里没有 .lrc 文件。")
            return

        # 旧版本没有缓存清单：第一次清理时先把现有文件登记为缓存，并明确告诉用户
        if not netease_lyrics.cache_manifest_exists():
            reply = QMessageBox.question(
                parent, "清理歌词缓存",
                f"当前没有缓存清单（旧版本抓的歌词没有登记）。\n"
                f"将把歌词目录里现有的 {existing} 个 .lrc 文件视为联网抓词缓存并删除。\n\n"
                f"读音自定义注音库（pronunciations.json，含罗马音手改）和对准记忆（offsets.json）不会动。\n\n"
                f"继续吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        deleted, failed, total = netease_lyrics.clean_lyrics_cache(LYRICS_DIR)
        before = existing
        after = netease_lyrics.count_lrc_files(LYRICS_DIR)
        print(
            f"[清理] 歌词缓存：登记 {total} 个，删除 {deleted} 个，失败 {failed} 个；"
            f"目录内 .lrc 由 {before} 个变为 {after} 个；"
            f"纠错库 {len(self.pron.global_map)} 条全局 + "
            f"{sum(len(t) for t in self.pron.song_maps.values())} 条分曲 + "
            f"{self.pron.romaji_count()[1]} 行罗马音、"
            f"对准记录 {len(self.offsets.data)} 条均未改动",
            flush=True,
        )
        QMessageBox.information(
            parent, "清理完成",
            f"已删除 {deleted} 个歌词缓存文件。\n"
            f"失败 {failed} 个。\n"
            f"歌词目录现有 {after} 个 .lrc。\n\n"
            f"自定义注音库和对准记忆未改动。",
        )

    def reset_all_data(self):
        """初始化数据：清空读音纠错 + 罗马音手改 + 对准记忆（多步确认，中途取消不删任何东西）。"""
        parent = self.settings_dialog or self.panel
        g_count, song_count, s_count = self.pron.counts()
        r_songs, r_count = self.pron.romaji_count()
        offset_count = len(self.offsets.data)
        total_pron = g_count + s_count + r_count
        if total_pron == 0 and offset_count == 0:
            QMessageBox.information(parent, "初始化数据", "当前没有可清空的纠错或对准记录。")
            return

        reply = QMessageBox.warning(
            parent, "初始化数据（第一步）",
            f"将删除：\n"
            f"  · 读音纠错 {g_count + s_count} 条"
            f"（全局 {g_count} 条 / 分曲 {song_count} 首共 {s_count} 条）\n"
            f"  · 罗马音手改 {r_count} 行（{r_songs} 首）\n"
            f"  · 对准记忆 {offset_count} 条\n\n"
            f"强烈建议先导出备份：更多设置 → 自定义注音库 → 导出。\n"
            f"（歌词缓存不在此次清理范围内。）\n\n"
            f"继续到下一步吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if reply != QMessageBox.StandardButton.Yes:
            print("[初始化] 第一步已取消，未删除任何数据", flush=True)
            return

        text, ok = QInputDialog.getText(
            parent, "初始化数据（第二步）",
            "请输入确认词「清空数据」后点确定：\n（取消则不会删除任何内容）",
        )
        if not ok or text.strip() != "清空数据":
            print(f"[初始化] 确认词不正确（输入={text!r}），未删除任何数据", flush=True)
            QMessageBox.information(parent, "已取消", "确认词不正确，没有删除任何数据。")
            return

        pron_ok = self.pron.clear_all()
        self.offsets.clear_all()
        # 当前秒表的本曲补偿也归零（整体补偿属于设置，不在这里清）
        self.clock.offset_ms = 0.0
        self.clock.aligned = False
        if self.view_lines:
            self._reannotate()
        print(
            f"[初始化] 已清空纠错库（读音 {g_count + s_count} 条 + 罗马音 {r_count} 行，"
            f"存盘{'成功' if pron_ok else '失败'}）"
            f"和对准记忆（{offset_count} 条）；请重新抓词",
            flush=True,
        )
        QMessageBox.information(
            parent, "初始化完成",
            f"已清空 {total_pron} 条纠错（含 {r_count} 行罗马音）"
            f"和 {offset_count} 条对准记录。\n\n"
            f"请重新抓词（停止后再启动，或载入 LRC 文件）以恢复歌词。",
        )

    def _snap_to_lyric_start(self, index: int) -> int:
        """如果落点正好是中文翻译行，退回同一时间戳的日文行。

        否则一页的第一行会变成翻译，原文被挤到看不见。
        """
        timed = self.view_timed
        if not timed:
            return 0
        index = max(0, min(index, len(timed) - 1))
        while (
            index > 0
            and timed[index][1].is_translation
            and timed[index - 1][0] == timed[index][0]
        ):
            index -= 1
        return index

    def _ensure_smtc(self):
        """第一次「启动」时创建 SMTC 探测器；之后只切换 active，不重复建线程。"""
        if self.smtc is None:
            self.smtc = smtc.SmtcProbe()
        self.smtc.set_active(True)
        return self.smtc

    # ------------------------------------------------------------------
    # 网易云直连：用客户端真实进度当锚点（选句窗跳转时唯一的写操作是 seek）
    # ------------------------------------------------------------------
    # 判定阈值（毫秒）。进度条一格 = 歌曲时长/1000（实测 272 秒的歌一格 272ms），
    # 所以两次读数的"正常增量"本身就会有几格误差，阈值要留够余量。
    ANCHOR_JUMP_MS = 1000        # 偏离"上次读数 + 经过时间"多少，算用户拖动
    ANCHOR_DRIFT_MS = 1200       # 秒表与客户端差多少，算漂移
    ANCHOR_FREEZE_SECONDS = 4.0  # 播放中读数多久不变，算页面被节流

    def _ensure_progress_probe(self):
        """创建并激活探测器（后台一个线程，250ms 读一次；选句窗跳转时可排一次 seek）。"""
        if self.prog is None:
            import ncm_progress
            self.prog = ncm_progress.NcmProgressProbe()
            print("[直连] 已创建探测器（250ms 读一次客户端进度，支持选句窗跳转）", flush=True)
        self.prog.set_active(True)

    def _sync_progress_probe(self):
        """按「开关 + 运行状态」决定探测器工作还是休眠。"""
        want = bool(self.settings.ncm_read_progress) and self.running
        if want:
            self._ensure_progress_probe()
        elif self.prog is not None:
            self.prog.set_active(False)
            self._reset_anchor_state()

    def _direct_connected(self) -> bool:
        """当前是否真的"直连并已连上"（勾选和青绿图标都看这个，不看用户意图）。"""
        if not (self.running and self.settings.ncm_read_progress):
            return False
        return self.prog is not None and self.prog.sample().ok

    def _sync_mode_actions(self):
        """托盘「连接并重启网易云」的勾选 = 真的已连上，而不是"选过直连"。

        用户明确要求：没连上就不该勾；手动模式下更不能残留勾选。
        所以这里以 _direct_connected() 为准，refresh 每轮都会调用。
        """
        if not hasattr(self, "act_mode_direct") or self.act_mode_direct is None:
            return
        act = self.act_mode_direct
        want = self._direct_connected()
        if act.isChecked() == want:
            return
        act.blockSignals(True)
        act.setChecked(want)
        act.blockSignals(False)

    def _confirm_restart_ncm(self) -> bool:
        """托盘点击时的确认框：确认后才真的重启客户端。

        为什么不用 exec()：QDialog.exec() 会把窗口设为应用级模态，
        而歌词条是置顶的悬浮窗——一旦模态把歌词条禁用、弹窗又没真正压到
        最上层，就会出现"点哪里都点不到、还一直响系统报错音、只能停止程序"
        的死锁。这里改成非模态 + 自己跑事件循环等待结果：
        - 弹窗不碰其他窗口的可用状态，点歌词条不会响铃，也不会卡死；
        - 弹窗用 Win32 真正置顶（见 force_topmost），始终压在歌词条上面。
        """
        if getattr(self, "_confirming", False):
            return False
        self._confirming = True
        box = QMessageBox()
        box.setWindowFlags(
            Qt.WindowType.Dialog | Qt.WindowType.WindowStaysOnTopHint)
        box.setWindowModality(Qt.WindowModality.NonModal)
        box.setWindowTitle("连接并重启网易云")
        box.setText("网易云即将重启，如在播放会被中断。")
        cancel = box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        ok = box.addButton("确认", QMessageBox.ButtonRole.AcceptRole)
        box.setDefaultButton(ok)
        box.setEscapeButton(cancel)

        state = {"ok": False}
        loop = QEventLoop()

        def finish(result: bool):
            state["ok"] = bool(result)
            if loop.isRunning():
                loop.quit()

        ok.clicked.connect(lambda: finish(True))
        cancel.clicked.connect(lambda: finish(False))
        box.rejected.connect(lambda: finish(False))

        box.show()

        def place_and_raise():
            self._place_box_topmost(box)

        QTimer.singleShot(0, place_and_raise)
        QTimer.singleShot(150, lambda: force_topmost(box))
        loop.exec()
        box.close()
        self._confirming = False
        return state["ok"]

    def _place_box_topmost(self, box):
        """把无父窗口的提示框居中到主屏可用区域，并真正压到置顶层。

        多屏 / 高 DPI 下，无父窗口的框偶尔会被摆到屏幕外（实测 y=-610），
        那样即使置顶也点不到，所以这里显式居中；置顶走 Win32，见 force_topmost。
        """
        # 无父窗口的提示框 show() 后布局还没算完，直接 adjustSize() 会停在
        # 初始小尺寸，文字被截断（实测 241x110，而内容需要 303x145）。
        # 先手动激活布局让文字参与计算，再按内容调尺寸。
        lay = box.layout()
        if lay is not None:
            lay.activate()
        box.adjustSize()

        def center():
            screen = self.app.primaryScreen()
            if screen is not None:
                area = screen.availableGeometry()
                box.move(area.center() - box.rect().center())

        center()
        force_topmost(box)

        def adjust_again():
            """跨屏移动后补一次尺寸校正。

            双屏且缩放比例不同时（如 125% + 100%），窗口被移到主屏后 Qt 会
            按新 DPI 重算尺寸，文字又被裁掉；再 adjustSize 一次就恢复正常。
            单屏用户这里等于什么都没做。
            """
            if not box.isVisible():
                return
            box.adjustSize()
            center()

        QTimer.singleShot(120, adjust_again)

    def _on_tray_direct_clicked(self):
        """托盘「连接并重启网易云」：按当前是否真的连上，决定"连接"还是"断开"。

        - 已连接：这次点击就是取消直连 —— 切回手动对齐，图标变粉、勾选取消，
          不再重启一次网易云；
        - 未连接：保持原来的流程，确认后带调试端口重启客户端并连接。
        """
        if self._direct_connected():
            print("[模式] 托盘：已连接 → 断开直连，切回手动对齐", flush=True)
            self.choose_manual_mode()
            return
        self.connect_direct_mode(confirm=True)

    def connect_direct_mode(self, confirm: bool = False):
        """切到直连模式并重启网易云。

        confirm=True 只在托盘菜单点击时使用（先弹确认框）；
        设置页里的按钮直接执行，不弹窗。
        """
        if confirm and not self._confirm_restart_ncm():
            # 用户取消：勾选回退到当前真实模式，避免菜单状态和实际不一致
            self._sync_mode_actions()
            return
        changed = not self.settings.ncm_read_progress
        if changed:
            self.settings.ncm_read_progress = True
            settings_store.save_settings(self.settings)
            print("[模式] 直连网易云（读取客户端真实进度）", flush=True)
        self._sync_mode_actions()
        self._sync_progress_probe()
        self._update_tray_icon()
        # 点这个按钮/菜单项就是要连上，所以直接重启客户端
        self.restart_ncm_with_debug_port()

    def choose_manual_mode(self):
        """切到手动对齐模式：断开直连，回到原来的秒表 + 手动对准。"""
        if self.settings.ncm_read_progress:
            self.settings.ncm_read_progress = False
            settings_store.save_settings(self.settings)
            print("[模式] 手动对齐模式（不再读取客户端进度）", flush=True)
        self._sync_mode_actions()
        self._sync_progress_probe()
        self._update_tray_icon()

    def _update_tray_icon(self):
        """按「是否运行 + 模式 + 是否已连上」切换托盘图标底色。

        三种状态：
        - 未启动 / 直连但还没连上：原深蓝灰底；
        - 直连且已连接：青绿；
        - 手动对齐（只要点过启动，不管网易云有没有在跑）：粉红。
        每次都新建 QIcon，并且连 tooltip 一起改，让 Windows 通知区一定收到新的
        图标数据（只换 icon 偶尔会沿用缓存，看起来像"没变颜色"）。
        """
        if not self.running:
            mode = "idle"
        elif not self.settings.ncm_read_progress:
            mode = "manual"
        else:
            mode = "direct" if self._direct_connected() else "idle"
        if mode == getattr(self, "_tray_icon_mode", ""):
            return
        self._tray_icon_mode = mode
        print(f"[托盘] 图标切换 → {mode}", flush=True)
        if getattr(self, "tray", None) is not None:
            self.tray.setIcon(make_tray_icon(mode))
            tips = {
                "idle": "网易云振假名桌面歌词",
                "direct": "网易云振假名桌面歌词 - 直连网易云（已连接）",
                "manual": "网易云振假名桌面歌词 - 手动对齐",
            }
            self.tray.setToolTip(tips[mode])

    def _reset_anchor_state(self):
        """清空锚点比较用的中间状态（停止、切歌、断开时调用）。"""
        self._anchor_prev_pos = None
        self._anchor_prev_at = 0.0
        self._anchor_prev_playing = False
        self._anchor_frozen_since = 0.0
        self._anchor_play_since = 0.0
        self._anchor_ref_pos = None
        self._anchor_ref_at = 0.0
        self._anchor_frozen_warned = False
        self._anchor_degraded = ""

    def _check_direct_degrade(self):
        """直连断开后自动降级为手动对齐，并同步托盘图标。

        背景：客户端关掉 / 调试端口断了以后，程序会退回秒表继续显示歌词，
        看起来已经是"手动模式"，但设置里还写着直连，于是托盘图标一直不是粉色。
        这里在"曾经连上过、之后连续 8 秒读不到进度"时真正切到手动模式：
        保存设置、停止探测器、刷新菜单勾选与图标——用户不用再进设置点一次。
        """
        if not (self.running and self.settings.ncm_read_progress):
            self._direct_ok_seen = False
            self._direct_fail_since = None
            return
        if self.prog is None:
            return
        snap = self.prog.sample()
        if snap.ok:
            self._direct_ok_seen = True
            self._direct_fail_since = None
            return
        # 从没连上过（比如客户端本来就没开）不做自动降级，
        # 否则刚点「连接并重启」就会立刻被切回手动。
        if not self._direct_ok_seen:
            return
        now = time.monotonic()
        if self._direct_fail_since is None:
            self._direct_fail_since = now
            print(
                f"[直连] 连接中断（{snap.reason_text}），"
                f"观察 {DIRECT_DEGRADE_SECONDS:.0f} 秒后自动切手动",
                flush=True,
            )
            return
        if now - self._direct_fail_since < DIRECT_DEGRADE_SECONDS:
            return
        # ---- 真正降级 ----
        print(
            f"[直连] 持续读不到进度 {now - self._direct_fail_since:.1f}s，"
            f"自动切换为手动对齐（托盘图标同步变粉）",
            flush=True,
        )
        self._direct_ok_seen = False
        self._direct_fail_since = None
        self.settings.ncm_read_progress = False
        settings_store.save_settings(self.settings)
        self._sync_mode_actions()
        self._sync_progress_probe()
        self._update_tray_icon()
        self.overlay.show_message(
            "网易云直连已断开，已切换到手动对齐", 2600)

    def progress_status_text(self) -> str:
        """设置页/托盘状态文字（只读，不触发任何操作）。

        只给一个简短状态：连上就是「已连接」，没连上就是具体原因，
        手动模式就是「手动对齐模式」。不再拼接"客户端在后台"之类的后缀。
        """
        if not self.settings.ncm_read_progress:
            return "手动对齐模式"
        if not self.running:
            return "未启动"
        if self.prog is None:
            return "正在连接…"
        return self.prog.sample().reason_text

    def _client_title_matches(self, title: str) -> bool:
        """客户端读到的歌名，和本程序识别到的歌名是不是同一首。

        两边都拿不到时放行；明显不一致就不锚定，避免把 A 歌的位置套到 B 歌歌词上。
        """
        ours = (self.last_ncm.song if self.last_ncm is not None else "") or ""
        if not title or not ours:
            return True
        a = title.strip().lower().replace(" ", "")
        b = ours.strip().lower().replace(" ", "")
        if not a or not b:
            return True
        return a == b or a in b or b in a

    def _anchor_to(self, position_ms: float, why: str):
        """把秒表放到客户端真实位置（只改累计时长，不动本曲偏移与整体补偿）。"""
        self.clock.anchor(position_ms)
        now = time.monotonic()
        # 拖动时可能连续几轮都触发，日志限流到 0.8 秒一条，便于看又不刷屏
        if now - self._anchor_last_log < 0.8:
            return
        self._anchor_last_log = now
        print(
            f"[直连] 锚点校正（{why}）→ 客户端位置={playback_sync.fmt_ms(position_ms)}"
            f" 秒表={playback_sync.fmt_ms(self.clock.raw_ms)}"
            f" 本曲偏移={self.clock.offset_ms:+.0f}ms"
            f" 整体={self.clock.extra_ms:+.0f}ms"
            f" 生效={playback_sync.fmt_ms(self.clock.position_ms)}",
            flush=True,
        )

    def _apply_progress_anchor(self, playing: bool):
        """每轮刷新调一次：拿客户端读数校正秒表。

        三条降级线（任何一条触发都只是"这轮不锚定"，绝不影响正常显示）：
        1. 没连上 / 没端口 / 没找到进度条 → 完全不动，继续用秒表；
        2. 播放中读数长时间不变（页面被节流）→ 停止信任读数，退回秒表；
        3. 客户端歌名与本程序识别的歌名不一致 → 不锚定，避免错歌错位。
        """
        if self.prog is None or not self.running or not self.sync_enabled:
            return
        snap = self.prog.sample()
        if not snap.ok:
            # 1. 断线 / 未开端口 / 版本不兼容：静默回退
            self._anchor_prev_pos = None
            self._anchor_prev_playing = False
            self._anchor_degraded = ""
            return

        # 刚在选句窗跳过：客户端改位置有几十到几百毫秒延迟，
        # 这期间读到的还是跳转前的位置。如果照常锚定，画面会被拉回原来那一行
        # 再弹回来（肉眼看到闪一下）。所以跳转后短暂只更新基准、不做锚定。
        if time.monotonic() < self._seek_grace_until:
            self._anchor_prev_pos = snap.position_ms
            self._anchor_prev_at = time.monotonic()
            self._anchor_prev_playing = snap.playing
            return

        # 3. 歌名交叉校验
        if not self._client_title_matches(snap.title):
            self._anchor_prev_pos = None
            if not self._anchor_mismatch_warned:
                self._anchor_mismatch_warned = True
                print(
                    f"[直连] 客户端歌名={snap.title!r} 与本程序识别的不一致，暂不锚定",
                    flush=True,
                )
            return
        self._anchor_mismatch_warned = False

        # 4. 坏记忆自愈：本曲偏移超过可信上限时直接归零。
        #    这类值会让 position 变负、歌词卡在第一行，直连模式能拿到真值，
        #    就应该顺手把它纠正回来（正常手动微调远小于这个上限）。
        if abs(self.clock.offset_ms) > MAX_TRUSTED_OFFSET_MS:
            print(
                f"[直连] 本曲偏移异常 {self.clock.offset_ms:+.0f}ms，已归零（避免歌词卡在第一行）",
                flush=True,
            )
            self.clock.offset_ms = 0.0
            self.clock.aligned = False

        now = time.monotonic()
        # 2. 冻结保护：正在播放但位置一直不动，说明页面被节流（例如客户端最小化到托盘）
        if playing:
            # 起算点必须取"本轮开始播放"的对象：暂停期间位置本来就不变，
            # 直接拿旧时间戳比会一恢复播放就误报"读数不动"。
            if not self._anchor_prev_playing or self._anchor_play_since <= 0.0:
                self._anchor_play_since = now
                self._anchor_ref_pos = snap.position_ms
                self._anchor_ref_at = now
            # 冻结的判据是"一段时间内位置几乎没推进"，而不是"这一刻有没有变"：
            # 客户端可能卡住后偶尔跳一下几十毫秒，按"有没有变"判断会漏掉。
            if (
                self._anchor_ref_pos is None
                or snap.position_ms - self._anchor_ref_pos >= 1000.0
            ):
                self._anchor_ref_pos = snap.position_ms
                self._anchor_ref_at = now
            if (now - self._anchor_ref_at) > self.ANCHOR_FREEZE_SECONDS:
                if not self._anchor_frozen_warned:
                    self._anchor_frozen_warned = True
                    self._anchor_degraded = "读数不动，已退回秒表"
                    print(
                        f"[直连] 客户端读数 {now - self._anchor_ref_at:.1f}s 几乎没推进"
                        f"（页面可能被节流），退回秒表",
                        flush=True,
                    )
                self._anchor_prev_pos = None
                self._anchor_prev_playing = False
                return
            if self._anchor_frozen_warned:
                self._anchor_frozen_warned = False
                self._anchor_degraded = ""
                print("[直连] 读数恢复变化，继续用锚点校正", flush=True)
        else:
            self._anchor_frozen_warned = False
            self._anchor_degraded = ""

        # 暂停时只更新基准：暂停位置本来就不变，不需要锚定
        if not playing:
            self._anchor_prev_pos = snap.position_ms
            self._anchor_prev_at = now
            self._anchor_prev_playing = False
            self._anchor_play_since = 0.0
            self._anchor_ref_pos = None
            return

        # 从暂停恢复（或本程序刚启动）：先直接对齐一次
        if not self._anchor_prev_playing or self._anchor_prev_pos is None:
            self._anchor_to(snap.position_ms, "开始播放")
            self._anchor_prev_pos = snap.position_ms
            self._anchor_prev_at = now
            self._anchor_prev_playing = True
            return

        # 正常播放：用"上次读数 + 经过时间"判断有没有跳变（拖动进度条 / 点进度条）
        elapsed_ms = (now - self._anchor_prev_at) * 1000.0
        expected = self._anchor_prev_pos + elapsed_ms
        jump = snap.position_ms - expected
        if abs(jump) > self.ANCHOR_JUMP_MS:
            self._anchor_to(snap.position_ms, f"拖动/跳转 {jump:+.0f}ms")
        else:
            # 没跳变时再看长期漂移（例如秒表被系统休眠拖慢）
            drift = (
                snap.position_ms + self.clock.offset_ms + self.clock.extra_ms
                - self.clock.position_ms
            )
            if abs(drift) > self.ANCHOR_DRIFT_MS:
                self._anchor_to(snap.position_ms, f"漂移 {drift:+.0f}ms")

        self._anchor_prev_pos = snap.position_ms
        self._anchor_prev_at = now
        self._anchor_prev_playing = True

    # 网易云的常见安装位置（自动识别的兜底顺序）
    NCM_EXE_CANDIDATES = (
        r"C:\Program Files\NetEase\CloudMusic\cloudmusic.exe",
        r"C:\Program Files (x86)\NetEase\CloudMusic\cloudmusic.exe",
    )

    def resolve_ncm_exe(self):
        """找出网易云的可执行文件：手动指定优先，失效则回退自动识别。

        返回 (路径, 说明)；找不到时路径是空字符串。
        说明会显示在设置页并写进日志，让用户清楚当前用的是哪个来源。
        """
        saved = (self.settings.ncm_exe_path or "").strip()
        if saved:
            if os.path.isfile(saved):
                self._ncm_stale_logged = ""   # 路径恢复了，下次失效时重新记一条
                return saved, "手动指定"
            # 手动路径失效：不弹窗、不中断，直接回退；界面和日志都会说明。
            # 设置页每秒刷新一次状态，同一条失效路径只记一次日志，避免刷屏。
            if getattr(self, "_ncm_stale_logged", "") != saved:
                self._ncm_stale_logged = saved
                print(f"[直连] 手动指定的网易云路径不存在，回退自动识别：{saved}",
                      flush=True)
        try:
            import psutil
            for proc in psutil.process_iter(["name", "exe"]):
                if (proc.info.get("name") or "").lower() != "cloudmusic.exe":
                    continue
                path = proc.info.get("exe") or ""
                if path and os.path.isfile(path):
                    source = "自动识别 · 运行中客户端"
                    if saved:
                        source += "，手动路径已失效"
                    return path, source
        except Exception:
            pass
        for path in self.NCM_EXE_CANDIDATES:
            if os.path.isfile(path):
                source = "自动识别 · 安装目录"
                if saved:
                    source += "，手动路径已失效"
                return path, source
        return "", "未找到"

    def ncm_exe_status_text(self) -> str:
        """设置页「网易云路径」那一行要显示的文字。"""
        path, source = self.resolve_ncm_exe()
        if not path:
            return "未找到，请点「浏览…」手动指定 cloudmusic.exe"
        return f"{path}（{source}）"

    def set_ncm_exe_path(self, path: str):
        """保存用户手动选择的网易云路径；传空字符串表示恢复自动识别。"""
        path = (path or "").strip()
        self.settings.ncm_exe_path = path
        self._commit_settings(self.settings)
        if path:
            print(f"[直连] 网易云路径已手动指定：{path}", flush=True)
        else:
            print("[直连] 已恢复自动识别网易云路径", flush=True)

    def _ask_open_settings_for_ncm(self) -> bool:
        """找不到网易云时，引导用户去设置里手动指定路径。

        同样的非模态 + Win32 置顶做法（见 _confirm_restart_ncm），避免
        模态把置顶歌词条禁用造成点不动的死锁。只在用户点「连接并重启」时调用，
        程序启动时不会打扰。
        """
        box = QMessageBox()
        box.setWindowFlags(
            Qt.WindowType.Dialog | Qt.WindowType.WindowStaysOnTopHint)
        box.setWindowModality(Qt.WindowModality.NonModal)
        box.setWindowTitle("找不到网易云")
        box.setText("没有找到网易云的可执行文件 cloudmusic.exe。")
        box.setInformativeText(
            "可以到「更多设置 → 常规 → 网易云直连」点「浏览…」手动指定它的位置，"
            "指定后下次启动会继续沿用。")
        open_btn = box.addButton("打开设置", QMessageBox.ButtonRole.AcceptRole)
        cancel = box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(open_btn)
        box.setEscapeButton(cancel)

        state = {"open": False}
        loop = QEventLoop()

        def finish(want_open: bool):
            state["open"] = bool(want_open)
            if loop.isRunning():
                loop.quit()

        open_btn.clicked.connect(lambda: finish(True))
        cancel.clicked.connect(lambda: finish(False))
        box.rejected.connect(lambda: finish(False))
        box.show()
        QTimer.singleShot(0, lambda: self._place_box_topmost(box))
        QTimer.singleShot(150, lambda: force_topmost(box))
        loop.exec()
        box.close()
        return state["open"]

    def restart_ncm_with_debug_port(self):
        """关闭网易云并以调试端口重新启动（不做二次确认，点了就执行）。

        只改启动参数，不动安装目录里的任何文件。会打断当前播放，
        所以调用方（托盘菜单 / 设置页按钮）的文案里必须写清这一点。
        路径来源：手动指定 → 运行中的客户端 → 常见安装目录；
        全都没有时才提示用户去设置里手动指定（启动程序时不提示）。
        """
        if not self.settings.ncm_read_progress:
            return
        try:
            import psutil
        except Exception as exc:
            QMessageBox.warning(self.settings_dialog, "无法重启", f"缺少依赖：{exc}")
            return

        exe, source = self.resolve_ncm_exe()
        if not exe:
            print("[直连] 没有找到网易云，已提示用户手动指定路径", flush=True)
            if self._ask_open_settings_for_ncm():
                self.open_settings()
            return

        # 已经有一次重启在跑：不重复开线程，提示一下即可
        if self._ncm_restarting:
            self.tray.showMessage(
                "网易云直连", "正在重启网易云，请稍候…",
                QSystemTrayIcon.MessageIcon.Information, 2000)
            return

        # 先把进程列表取出来（这一步很快，留在主线程没问题），
        # 真正的 terminate/wait/启动都交给后台线程。
        targets = []
        for proc in psutil.process_iter(["name"]):
            if (proc.info.get("name") or "").lower() == "cloudmusic.exe":
                targets.append(proc)

        self._ncm_restarting = True
        self._ncm_restart_timer.start()
        threading.Thread(
            target=self._restart_ncm_worker,
            args=(exe, targets),
            name="ncm-restart",
            daemon=True,
        ).start()
        print(f"[直连] 正在后台重启网易云：{exe}（{source}）", flush=True)
        # 立刻给一个非阻塞提示：主界面继续响应，重启完成后会再提示一次。
        self.tray.showMessage(
            "网易云直连", "正在重启网易云，界面不会卡住，请稍候…",
            QSystemTrayIcon.MessageIcon.Information, 3000)

    def _restart_ncm_worker(self, exe: str, targets):
        """后台线程：关掉旧客户端、等它退出、再用调试端口启动新客户端。

        只做耗时操作，不碰任何 Qt 控件；结果统一放进队列，
        由主线程的 _drain_ncm_restart 负责提示和重置状态。
        """
        import subprocess

        for proc in targets:
            try:
                proc.terminate()
            except Exception:
                pass
        for proc in targets:
            try:
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        time.sleep(0.8)

        error = ""
        try:
            subprocess.Popen([
                exe,
                "--remote-debugging-port=9222",
                "--remote-debugging-address=127.0.0.1",
            ])
        except Exception as exc:
            error = str(exc)
        self._ncm_restart_queue.put((not error, error))

    def _drain_ncm_restart(self):
        """主线程：接收后台重启结果并给出提示。"""
        try:
            ok, error = self._ncm_restart_queue.get_nowait()
        except queue.Empty:
            return
        self._ncm_restart_timer.stop()
        self._ncm_restarting = False
        if not ok:
            QMessageBox.warning(
                self.settings_dialog, "启动失败",
                f"用调试端口启动网易云失败：{error}\n可以手动启动后再试。")
            return
        self._reset_anchor_state()
        # 客户端要几秒才起来：用托盘气泡做非阻塞提示，不弹模态框挡操作。
        # 状态行会自己从「未连接」变成「已连接」，不用用户盯着对话框。
        print("[直连] 已用调试端口重启网易云，等待客户端就绪", flush=True)
        self.tray.showMessage(
            "网易云直连",
            "正在以调试端口启动网易云，就绪后状态会变成「已连接」。",
            QSystemTrayIcon.MessageIcon.Information, 3000,
        )


    def open_line_picker(self, anchor_rect):
        """右键 ♪：打开手动选行的浮窗（这是选句的唯一入口）。

        浮窗统一用"小窗"尺寸（约 9 行），和之前点 ♪ 时那版一致：
        全量歌词仍可滚动，当前行高亮并自动定位。
        anchor_rect 是 ♪ 按钮在屏幕上的矩形，弹窗优先放在它左侧，
        左边放不下才翻到右侧（定位细节在 line_picker 里处理）。
        """
        # 没有歌词 / 行数不足 2 / 歌词没有时间轴：给明确提示，不弹空白窗口
        hint = ""
        if not self.view_timed or len(self.view_timed) < 2:
            hint = "暂无可用歌词"
        elif not self.sync_enabled:
            hint = "当前歌词没有时间轴，无法跳句"
        if hint:
            self.overlay.show_message(hint)
            print(f"[跳句] {hint}（原文行数={len(self.view_timed)}）", flush=True)
            return

        # 托盘菜单不再提供选句入口，所以这里一定拿得到 ♪ 的矩形
        lines = [(time_ms, ann.text) for time_ms, ann in self.view_timed]
        current = max(0, min(self.page_start, len(lines) - 1))
        # 已经有一个选择窗开着就先关掉，避免连点 ♪ 叠出两个
        if self._line_picker is not None:
            self._line_picker.close()
        started = time.perf_counter()
        popup = line_picker.LinePickerPopup(
            lines, current, self.settings, anchor_rect)
        popup.line_selected.connect(self.on_line_selected)
        # 留着引用：Qt 顶层窗口如果没有 Python 引用，可能刚显示就被回收
        self._line_picker = popup
        popup.show()
        cost_ms = (time.perf_counter() - started) * 1000.0
        print(
            f"[跳句] 打开选择窗：当前第 {current + 1}/{len(lines)} 行"
            f" 共 {popup.total_rows()} 行（可见 {popup.visible_rows()} 行）"
            f" 尺寸={popup.width()}x{popup.height()}"
            f" 位置={popup.side()} 打开耗时={cost_ms:.1f}ms",
            flush=True,
        )

    def jump_to_line(self, index: int):
        """用户在选句条里点了某一行：把该行开始时间当作此刻的真实位置。

        这是本工具唯一"真值"来源：网易云不提供播放进度，只能由用户告诉
        "现在唱的是哪一句"。校准结果按歌存进 data/offsets.json，
        ± 微调和它共用同一份记录。
        """
        if not self.sync_enabled or not self.view_timed:
            print("[校准] 当前歌词没有时间轴，无法校准", flush=True)
            return
        index = max(0, min(int(index), len(self.view_timed) - 1))
        line_time = self.view_timed[index][0]
        offset = self.clock.align(line_time)
        key = self._song_key()
        self.offsets.set(key, offset)
        self.offsets.save()
        # 立刻把画面摆到这一行，不用等下一次 250ms 刷新
        self.page_start = index
        self._apply_lyrics()
        # 成功反馈：歌词条里显示一条绿色 √ 提示，1.8 秒后自动淡出
        self.overlay.show_message(
            f"已对准：第 {index + 1} 行 · {line_picker.fmt_line_time(line_time)}",
            1800, ok=True)
        print(
            f"[校准] 第 {index + 1}/{len(self.view_timed)} 行"
            f" 行时间={playback_sync.fmt_ms(line_time)}"
            f" 本曲偏移={offset:+.0f}ms 秒表={playback_sync.fmt_ms(self.clock.raw_ms)}"
            f" 整体={self.clock.extra_ms:+.0f}ms"
            f" 生效={playback_sync.fmt_ms(self.clock.position_ms)}"
            f" key={key!r}",
            flush=True,
        )
        if self.panel.isVisible():
            self.panel.set_report(self._build_report(
                self.last_ncm, self.last_audio, self.last_status))

    def on_line_selected(self, index: int):
        """选句窗里点了某一句：直连模式跳转播放，手动模式以该行为真值校准。"""
        if self._direct_connected():
            self.seek_to_line(index)
        else:
            self.jump_to_line(index)

    def seek_to_line(self, index: int):
        """直连模式：让网易云跳到某一句的开头（不改播放/暂停状态）。

        目标位置要扣掉本曲偏移和整体补偿：这样跳完之后
        「客户端位置 + 本曲偏移 + 整体补偿」正好等于该行时间，
        这一句会立刻出现在歌词条上；之后每 250ms 的读数会继续自动对轴。
        成功提示等后台真正执行完再弹（见 _drain_seek_result），
        避免出现"提示已跳转、实际没跳"的假反馈。
        """
        if not self.sync_enabled or not self.view_timed:
            print("[跳转] 当前歌词没有时间轴，无法跳转", flush=True)
            return
        index = max(0, min(int(index), len(self.view_timed) - 1))
        line_time = float(self.view_timed[index][0])
        target = max(0.0, line_time - self.clock.offset_ms - self.clock.extra_ms)
        if self.prog is None or not self.prog.seek(target):
            self.overlay.show_message("无法跳转：网易云未连接", 1800)
            print("[跳转] 无法跳转：直连探测器未就绪", flush=True)
            return

        # 先把画面放到这一行，不用等下一拍刷新（读数回来后会再校正一次）
        self.clock.anchor(target)
        self.page_start = index
        self._apply_lyrics()
        # 成功 / 失败的提示等后台执行结果（由 refresh 取回后弹）
        self._seek_pending_label = (
            f"第 {index + 1} 句 · {line_picker.fmt_line_time(line_time)}")
        # 跳转后短暂静默：期间旧的读数不能拿来锚定，否则画面会闪回原来那行
        self._seek_grace_until = time.monotonic() + 1.0
        self._anchor_prev_pos = None
        self._anchor_prev_playing = False
        self._anchor_play_since = 0.0
        self._anchor_ref_pos = None
        print(
            f"[跳转] 第 {index + 1}/{len(self.view_timed)} 行"
            f" 行时间={playback_sync.fmt_ms(line_time)}"
            f" 目标位置={playback_sync.fmt_ms(target)}"
            f" 本曲偏移={self.clock.offset_ms:+.0f}ms"
            f" 整体={self.clock.extra_ms:+.0f}ms",
            flush=True,
        )
        if self.panel.isVisible():
            self.panel.set_report(self._build_report(
                self.last_ncm, self.last_audio, self.last_status))

    def _drain_seek_result(self):
        """取回后台跳转结果，成功/失败都在歌词条上给一句真实反馈。"""
        if self.prog is None:
            return
        result = self.prog.take_seek_result()
        if not result:
            return
        label = self._seek_pending_label or "目标句"
        self._seek_pending_label = ""
        if result.get("ok"):
            self.overlay.show_message(f"已跳到：{label}", 1800, ok=True)
        else:
            note = result.get("why") or "客户端未执行"
            self.overlay.show_message(f"跳转失败：{note}", 2000)
            print(f"[跳转] 失败：{note}", flush=True)

    def _trusted_offset(self, key: str) -> float:
        """读某首歌记住的补偿值，超过可信上限就当 0（不套用）。

        为什么要有这道闸：历史记录里可能躺着 ±几十秒的坏值（以前误点过相隔
        很远的行）。这种值一旦套用，`position = 秒表 + 补偿` 会变成负数，
        歌词就永远停在第 1 行，看起来像"刷新停了"。这里只忽略、不删文件记录，
        用户重新点一次对准或 ± 微调就会把这条覆盖掉。
        """
        value = self.offsets.get(key)
        if abs(value) > MAX_TRUSTED_OFFSET_MS:
            print(
                f"[偏移] 记忆值异常，已忽略：{key!r} = {value:+.0f}ms"
                f"（超过 ±{MAX_TRUSTED_OFFSET_MS:.0f}ms）",
                flush=True,
            )
            return 0.0
        return value

    def _offset_is_trusted(self, key: str) -> bool:
        """这条记忆值是否存在且可用（用于判断"有没有记住过"）。"""
        return self.offsets.has(key) and abs(self.offsets.get(key)) <= MAX_TRUSTED_OFFSET_MS

    def adjust_song_offset(self, delta_ms: int):
        """调整菜单栏的 −0.5s / +0.5s：调整"当前这首歌"的时间偏移并立刻生效。

        和「选句窗」用的是同一套按歌存储（data/offsets.json），
        所以手动微调和选句对准不会各存一份，重启后也还在。
        """
        key = self._song_key()
        if not key.strip("|"):
            print("[偏移] 还没识别到歌曲，无法调整本曲偏移", flush=True)
            return
        # 用"可信值"作为基准：文件里若是坏值，先按 0 起算，避免越调越离谱
        new_value = self._trusted_offset(key) + float(delta_ms)
        self.offsets.set(key, new_value)
        self.offsets.save()
        # 直接改当前秒表的本曲偏移，不等下次切歌。
        # 这是"绝对值赋值"，不是累加：存多少，这里就是多少。
        self.clock.offset_ms = new_value
        self.clock.aligned = True
        self._sync_to_position(force=True)
        # 歌词条上即时反馈当前本曲偏移（长按微调时每步都会刷新这个数字）
        self.overlay.show_offset_hint(new_value)
        tag = "微调" if abs(delta_ms) < 500 else "本曲"
        over = ""
        if abs(new_value) > 10000:
            # 不限制用户继续调，但提示一下已经比较大，避免误按后越走越远
            over = "（已超过 ±10s，建议确认是否点多了）"
        print(
            f"[偏移] {tag} {delta_ms:+d}ms → 本曲偏移 {new_value:+.0f}ms"
            f"（秒表 {playback_sync.fmt_ms(self.clock.raw_ms)}"
            f"，整体 {self.clock.extra_ms:+.0f}ms"
            f"，生效 {playback_sync.fmt_ms(self.clock.position_ms)}）"
            f" key={key!r}{over}",
            flush=True,
        )

    def reset_song_offset(self):
        """调整菜单栏的「复位」：只把当前歌曲的本曲偏移清成 0。

        不清秒表累计时间（那代表"已经播放了多久"），也不动整体补偿；
        复位后画面立即回到"没有本曲微调"的位置，并在调整菜单栏下方
        弹一条 1.3 秒的状态提示（和 ± 用的是同一个提示机制）。
        """
        key = self._song_key()
        if not key.strip("|"):
            self.overlay.show_message("还没识别到歌曲，无法复位")
            print("[复位] 还没识别到歌曲，无法复位", flush=True)
            return
        old = self.clock.offset_ms
        self.clock.offset_ms = 0.0
        self.clock.aligned = False
        self.offsets.set(key, 0.0)
        self.offsets.save()
        # 立刻按"未微调"的位置重排画面；秒表累计时间和整体补偿都保持原样
        self._sync_to_position(force=True)
        self.overlay.show_message("已复位：本曲偏移 0ms", 1300)
        print(
            f"[复位] 本曲偏移 {old:+.0f}ms → 0ms"
            f"（秒表 {playback_sync.fmt_ms(self.clock.raw_ms)}"
            f"，整体 {self.clock.extra_ms:+.0f}ms"
            f"，生效 {playback_sync.fmt_ms(self.clock.position_ms)}）"
            f" key={key!r}",
            flush=True,
        )
        if self.panel.isVisible():
            self.panel.set_report(self._build_report(
                self.last_ncm, self.last_audio, self.last_status))

    def _sync_to_position(self, force: bool = False):
        """立刻按当前位置摆好页面（加载歌词、切歌时用）。"""
        if not self.sync_enabled:
            self._apply_lyrics()
            return
        self.clock.tick()
        index = playback_sync.find_line_index(self.view_timed, self.clock.position_ms)
        index = self._snap_to_lyric_start(index)
        if force or index != self.page_start:
            self.page_start = index
        self._apply_lyrics()

    def _advance_lyrics(self):
        """自动翻行：位置越过下一行的时间点就切过去。"""
        self.clock.tick()
        index = playback_sync.find_line_index(self.view_timed, self.clock.position_ms)
        index = self._snap_to_lyric_start(index)
        if index == self.page_start:
            return

        # 记录这次换行比该行时间晚了多少（正常情况下 0 ~ 刷新间隔）
        latency = self.clock.position_ms - self.view_timed[index][0]
        self.sync_stats.record(latency)
        self.page_start = index
        self._apply_lyrics()
        print(
            f"[同步] 行 {index + 1}/{len(self.view_timed)} "
            f"位置={playback_sync.fmt_ms(self.clock.position_ms)} "
            f"行时间={playback_sync.fmt_ms(self.view_timed[index][0])} "
            f"延迟={latency:.0f}ms",
            flush=True,
        )

    def _update_line_progress(self):
        """把"当前这句唱到几成"交给覆盖层，超长行按演唱时长缓慢平移。

        进度 = (当前位置 - 本行时间) / (下一行时间 - 本行时间)，夹在 0~1。
        只有正在唱的那一槽有进度；另一槽（下一句预览 / 副行）保持开头不动。
        没有时间轴或位置无效时传 None，覆盖层就不会乱平移。
        """
        if not self.view_lines or not self.sync_enabled or not self.view_timed:
            self.overlay.set_line_progress(None, None)
            return
        index = max(0, min(self.page_start, len(self.view_timed) - 1))
        start = float(self.view_timed[index][0])
        if index + 1 < len(self.view_timed):
            end = float(self.view_timed[index + 1][0])
        else:
            # 最后一行没有"下一行"参照，按 5 秒唱完处理
            end = start + 5000.0
        span = max(1.0, end - start)
        progress = (self.clock.position_ms - start) / span
        info = (max(0.0, min(1.0, progress)), span / 1000.0)
        _slot0, _slot1, current_slot = self._display_slots()
        if self.settings.secondary_content in ("translation", "romaji"):
            # 下行是当前句的译文/罗马音：两行共用同一份演唱进度，
            # 副行太长时也跟着这一句慢慢平移，不会卡在开头被裁掉。
            self.overlay.set_line_progress(info, info)
        elif current_slot == 1:
            self.overlay.set_line_progress(None, info)
        else:
            self.overlay.set_line_progress(info, None)

    def _on_song_changed(self, ncm_info, attach: bool = False, playing: bool = False):
        """切歌：秒表归零，套用这首歌之前记住的对准补偿。

        attach=True 表示这是程序启动后第一次识别到歌曲。此时秒表的 0 秒
        和歌曲真正的 0 秒通常不是同一时刻（用户多半是"先播歌、再开工具"），
        上次记住的补偿是相对上次启动的秒表算出来的，对这次没有意义；
        套上去只会让歌词随机跳到某一行。所以开头一律从 0 开始，
        并在正在出声时提示用户：右键 ♪ 手动选一次当前句即可。
        """
        # 先把当前歌曲信息更新掉：紧接着载入歌词时要按这首歌查纠错库，
        # 如果等 refresh 末尾再赋值，会用成上一首的纠错。
        self.last_ncm = ncm_info
        key = playback_sync.make_song_key(ncm_info.song, ncm_info.artist)
        saved = self._trusted_offset(key)
        remembered = self._offset_is_trusted(key)
        # 启动时接进正在播的歌：不套用上次的补偿（原因见上面的说明）
        midway = bool(attach and playing)
        if midway:
            saved = 0.0
        # 先归零再套补偿，避免把上一首的位置带到这一首
        self.clock.reset(saved)
        # 切歌后锚点基准也要重来（上一首的读数不能拿来比较）
        self._reset_anchor_state()
        if midway:
            offset_desc = f"中途接上，从 0 开始（记忆补偿 {self.offsets.get(key):+.0f}ms 不套用）"
        elif remembered:
            offset_desc = f"套用记忆补偿 {saved:+.0f}ms"
        else:
            offset_desc = "无记忆补偿，从 0 开始"
        print(
            f"[同步] {'启动时接上' if attach else '切歌'} → "
            f"{ncm_info.song!r} / {ncm_info.artist!r}；{offset_desc}",
            flush=True,
        )
        self.sync_stats.latencies.clear()
        # 切歌先把上一首的歌词清掉：本地没有 / 联网失败时宁可显示"正在查找"，
        # 也不能继续挂着上一首的词（用户实际遇到过串词）。
        self._clear_lyrics_for_new_song(ncm_info.song, ncm_info.artist)
        matched = self._try_auto_match(ncm_info.song, ncm_info.artist)
        if not matched:
            if self.settings.auto_fetch:
                self.overlay.set_lyric_hint(
                    f"正在联网查找《{ncm_info.song or '当前歌曲'}》的歌词…")
            else:
                self.overlay.set_lyric_hint(
                    "未找到歌词：可通过托盘菜单执行「手动联网搜词」、载入 LRC 文件或粘贴歌词。")
        # 兼容旧记录：以前 ±0.5/对准可能按歌词标签（文件名里的歌名|歌手）
        # 存了另一套 key。这里把它**拷贝**到窗口标题这套 key 上，只拷贝不叠加，
        # 保证升级后第一次重启还能读到原来的偏移。
        if matched and not remembered and not midway and self.doc is not None:
            legacy = playback_sync.make_song_key(self.doc.title, self.doc.artist)
            if legacy != key and self._offset_is_trusted(legacy):
                saved = self.offsets.get(legacy)
                self.offsets.set(key, saved)
                self.offsets.save()
                self.clock.offset_ms = saved
                self.clock.aligned = bool(saved)
                print(
                    f"[同步] 迁移旧对准记录 {legacy!r} → {key!r}：{saved:+.0f}ms",
                    flush=True,
                )
        self._sync_to_position(force=True)
        if midway and not (self.prog is not None and self.prog.sample().ok):
            # 启动时接上正在播的歌：位置只能从 0 猜，歌词多半对不上。
            # 用条内轻提示告诉用户右键 ♪ 可手动选句（不弹窗、自动消失）。
            # 已开启「网易云直连」且能读到真实进度时不用提醒：会自动对齐。
            QTimer.singleShot(
                700,
                lambda: self.overlay.show_message(
                    "歌词若和播放不同步：点音符按钮选当前句", 3200),
            )
        if not matched:
            # 本地没有 → 联网抓一次；抓不到就保持"未找到"提示，
            # 绝不再挂上一首的歌词（旧行为会造成串词）。
            self._maybe_auto_fetch(ncm_info.song, ncm_info.artist)

    # ------------------------------------------------------------------
    # 联网抓词
    # ------------------------------------------------------------------
    def _maybe_auto_fetch(self, song: str, artist: str, force: bool = False):
        """本地没有这首歌的 LRC 时，启动一次后台抓词。

        三条保护：
        - 用户关掉开关 → 一个请求都不发；
        - 同时只抓一首，避免快速切歌时并发请求；
        - 同一首失败后 10 分钟内不重试，避免网络不好时反复打接口。
        """
        if not self.settings.auto_fetch:
            print(f"[抓词] 联网抓词已关闭，跳过《{song}》", flush=True)
            return
        if self._fetching:
            print(f"[抓词] 正在抓《{self._fetching.split('|')[0]}》，本次跳过", flush=True)
            return
        key = f"{song}|{artist}"
        now = time.monotonic()
        last = self._fetch_tried.get(key)
        # force 只影响"允许覆盖旧文件"，但**强制重抓**（体检不合格/疑似错词）
        # 是本轮明确要修的问题，不能再被 10 分钟节流挡住；
        # 普通自动抓词仍然保留节流，避免网络不好时每 250ms 发一次请求。
        if (not force) and last is not None and now - last < 600:
            print(f"[抓词] 10 分钟内已尝试过《{song}》，跳过", flush=True)
            return
        self._fetch_tried[key] = now
        self._fetching = key

        # 从网易云播放列表里查当前这首歌的专辑和时长。
        # 同一首歌常有多个投稿（歌名歌手一样、歌词不一样），靠专辑 + 时长才能选对。
        track = ncm_window.read_queue_track(song, artist)
        if track is not None:
            print(
                f"[抓词] 播放列表匹配：id={track.id} 专辑={track.album or '—'} "
                f"时长={track.duration_ms}ms",
                flush=True,
            )
            album, duration_ms = track.album, track.duration_ms
        else:
            album, duration_ms = "", 0
            print("[抓词] 播放列表里没找到这首歌，只能按歌名 + 歌手匹配", flush=True)

        print(f"[抓词] 搜索《{song}》/ {artist} …"
              f"{'（缓存体检不合格，强制重抓）' if force else ''}", flush=True)
        # daemon=True：程序退出时不等网络请求，避免卡住关闭
        threading.Thread(
            target=self._fetch_worker,
            args=(song, artist, force, album, duration_ms),
            daemon=True,
        ).start()

    def _fetch_worker(self, song: str, artist: str, force: bool = False,
                      album: str = "", duration_ms: int = 0):
        """后台线程：真正发请求、写文件。只把结果塞进队列，不碰界面。"""
        try:
            result = netease_lyrics.fetch_and_cache(
                song, artist, LYRICS_DIR, force=force,
                album=album, duration_ms=duration_ms)
        except Exception as exc:   # 兜底：任何意外都不让线程静默死掉
            result = netease_lyrics.FetchResult(False, reason=f"未预期异常（{exc}）")
        self._fetch_queue.put((song, artist, result, False))

    def _drain_fetch_results(self):
        """主线程里把后台线程的结果取出来处理（每轮刷新调一次）。"""
        while True:
            try:
                song, artist, result, manual = self._fetch_queue.get_nowait()
            except queue.Empty:
                return
            self._fetching = ""
            self._on_fetch_done(song, artist, result, manual)

    def _on_fetch_done(self, song: str, artist: str, result,
                       manual: bool = False):
        meta = result.meta or {}
        # 不管成功失败都记下来：调试面板要能看出"上次抓的是哪一条投稿"
        self._last_fetch_meta = {
            **meta,
            "ok": result.ok,
            "reason": result.reason,
            "path": result.path,
            "request_song": song,
            "request_artist": artist,
            "at": time.strftime("%H:%M:%S"),
        }
        if not result.ok:
            # 静默降级：不弹窗、不换歌词，只在日志里写清楚原因
            print(f"[抓词] 未取到《{song}》/ {artist}：{result.reason}", flush=True)
            if manual:
                QMessageBox.warning(
                    self.panel, "没有取到歌词", result.reason or "未知原因")
            elif self._last_song == song and not self.view_lines:
                # 当前就是这首歌、而且屏幕上没有任何歌词：给用户指条明路
                self.overlay.set_lyric_hint(
                    "未找到歌词：可通过托盘菜单执行「手动联网搜词」、载入 LRC 文件或粘贴歌词。")
            return

        # 登记到缓存清单：以后「清理歌词缓存」只删这些自动抓下来的文件。
        # 用户手动选的那一条不登记（清了缓存也不该把它删掉）。
        if result.path:
            if manual or meta.get("user_pinned"):
                netease_lyrics.forget_cache_path(result.path)
            else:
                netease_lyrics.register_cache_path(result.path)
        reasons = "/".join(meta.get("match_reasons") or []) or "—"
        print(
            f"[抓词] 成功《{meta.get('matched_name') or song}》"
            f"（id={meta.get('song_id')} 歌手={meta.get('matched_artists')}"
            f" 专辑={meta.get('album') or '—'} "
            f"时长={meta.get('duration_ms') or 0}ms "
            f"分数={meta.get('match_score')} 依据={reasons}"
            f" 候选={meta.get('candidate_count')}）"
            f" 合并 {meta.get('merged_lines')} 行 / 翻译 {meta.get('translation_chars')} 字"
            f" / 逐字={'有' if meta.get('has_yrc') else '无'}"
            f" / 罗马音={'有' if meta.get('has_romalrc') else '无'}"
            f" / 耗时 {meta.get('elapsed_ms')}ms"
            f" / 缓存 {os.path.basename(result.path)}",
            flush=True,
        )
        top = meta.get("top_candidates") or []
        if len(top) > 1:
            # 前三名都打出来：万一又匹配到同名投稿，一眼就能看出选错了哪条
            print(
                "[抓词] 候选前三：" + " / ".join(
                    f"{sid}({album or '—'},{score})" for sid, album, score in top),
                flush=True,
            )

        # 只有"还是当前这首歌"才立刻换上，否则只当缓存，等下次播到再用
        if not self.running:
            print(f"[抓词] 程序已停止，缓存留待下次：《{song}》", flush=True)
            return
        current = self.last_ncm.song if self.last_ncm else ""
        if song != current:
            print(f"[抓词] 已切歌，缓存留待下次：《{song}》", flush=True)
            return
        try:
            # 手动选中的词 / 已固定的用户歌词用宽松解析：格式不标准也不丢行
            pinned = bool(meta.get("user_pinned"))
            self.load_lyrics(
                lyrics.load_lrc_file(result.path, preserve_all=manual or pinned),
                "手动联网搜词" if manual else "联网抓词",
                result.path)
        except Exception as exc:
            print(f"[抓词] 缓存已写入但载入失败：{exc}", flush=True)

    # ------------------------------------------------------------------
    # 托盘
    # ------------------------------------------------------------------
    def _build_tray(self):
        self._tray_icon_mode = "idle"
        self.tray = QSystemTrayIcon(make_tray_icon(), self.app)
        self.tray.setToolTip("网易云振假名桌面歌词 - 未启动")

        menu = QMenu()

        # ---- 最上方：启动 / 停止 ----
        # 程序打开后是「未启动」，点这里才开始识别歌曲、读歌词、显示歌词条。
        self.act_run = QAction("启动", menu)
        self.act_run.triggered.connect(self.toggle_running)
        menu.addAction(self.act_run)

        menu.addSeparator()

        # ---- 进度来源：直连网易云（勾选 = 当前真的已连上）----
        # 未连接时点它：确认后重启客户端并连接；
        # 已连接时再点：不再重启，直接断开直连、切回手动对齐（勾选随之取消）。
        # 手动对齐不在这里：未连接状态也可能想主动转手动，用更多设置里的按钮。
        self.act_mode_direct = QAction("连接并重启网易云", menu, checkable=True)
        self.act_mode_direct.triggered.connect(self._on_tray_direct_clicked)
        menu.addAction(self.act_mode_direct)
        self._sync_mode_actions()

        menu.addSeparator()

        self.act_visible = QAction("显示歌词条", menu, checkable=True, checked=True)
        self.act_visible.toggled.connect(self._toggle_overlay)
        self.act_visible.setEnabled(False)   # 未启动时没有歌词条可显示
        menu.addAction(self.act_visible)

        # 歌词置顶：和齿轮菜单、更多设置里的同名项共用 settings.always_on_top，
        # 任意一处改动都会同步到另外两处（_apply_settings_live 里统一回写勾选状态）。
        self.act_topmost = QAction("歌词置顶", menu, checkable=True,
                                   checked=bool(self.settings.always_on_top))
        self.act_topmost.toggled.connect(
            lambda checked: self._gear_change(always_on_top=bool(checked)))
        menu.addAction(self.act_topmost)

        # 锁定 = 原来的「点击穿透」。上锁后窗口完全穿透，解锁只能从这里来。
        self.act_lock = QAction("锁定桌面歌词", menu)
        self.act_lock.triggered.connect(self.toggle_lock)
        menu.addAction(self.act_lock)

        # 副行内容三选一：无 / 中文翻译 / 罗马音。和设置窗口、齿轮菜单同一份数据。
        self.act_secondary_menu = menu.addMenu("副行内容")
        self.act_secondary_actions = {}
        secondary_group = QActionGroup(self.act_secondary_menu)
        for label, value in (("无", "none"), ("中文翻译", "translation"),
                             ("罗马音", "romaji")):
            act = self.act_secondary_menu.addAction(label)
            act.setCheckable(True)
            act.setActionGroup(secondary_group)
            act.setChecked(self.settings.secondary_content == value)
            act.triggered.connect(lambda _c=False, v=value: self._set_secondary(v))
            self.act_secondary_actions[value] = act

        # 片假名标注模式三选一：关 / 平假名 / 英文。
        # 罗马音不单独占一档，按平假名类型的自定义读音显示。
        self.act_katakana_menu = menu.addMenu("片假名标注")
        self.act_katakana_actions = {}
        katakana_group = QActionGroup(self.act_katakana_menu)
        for label, value in (("关", "off"), ("平假名", "hiragana"),
                             ("英文", "english")):
            act = self.act_katakana_menu.addAction(label)
            act.setCheckable(True)
            act.setActionGroup(katakana_group)
            act.setChecked(self.settings.katakana_mode == value)
            act.triggered.connect(
                lambda _c=False, v=value: self._set_katakana_mode(v))
            self.act_katakana_actions[value] = act

        menu.addSeparator()

        # ---- 联网抓词 ----
        # 关掉后完全不发请求：既不搜索也不取词
        self.act_fetch = QAction("联网抓词", menu, checkable=True,
                                 checked=bool(self.settings.auto_fetch))
        self.act_fetch.toggled.connect(self._toggle_auto_fetch)
        menu.addAction(self.act_fetch)

        menu.addSeparator()

        # ---- 更多设置 ----
        act_settings = QAction("更多设置…", menu)
        act_settings.triggered.connect(self.open_settings)
        menu.addAction(act_settings)

        menu.addSeparator()

        # ---- 歌词相关入口 ----
        # （纠错库的导出/导入已移到「更多设置 → 纠错库」标签页，这里不再重复）
        # 手动联网搜词：自动匹配猜错时的出口，放在上传/粘贴之前
        act_search = QAction("手动联网搜词…", menu)
        act_search.triggered.connect(self.manual_search_lyrics)
        menu.addAction(act_search)

        act_load = QAction("载入 LRC 文件…", menu)
        act_load.triggered.connect(self.open_lrc_file)
        menu.addAction(act_load)

        act_paste = QAction("粘贴歌词…", menu)
        act_paste.triggered.connect(self.paste_lyrics)
        menu.addAction(act_paste)

        menu.addSeparator()

        # 调试面板只在源码版出现；打包版不提供这个入口
        if ENABLE_DEBUG_PANEL:
            act_panel = QAction("打开调试面板", menu)
            act_panel.triggered.connect(self.show_panel)
            menu.addAction(act_panel)

            menu.addSeparator()

        # ---- 帮助 / 关于 ----
        act_help = QAction("帮助", menu)
        act_help.triggered.connect(self.show_help)
        menu.addAction(act_help)

        act_about = QAction("关于", menu)
        act_about.triggered.connect(self.show_about)
        menu.addAction(act_about)

        # 检查更新：手动检查会显示结果（最新/失败/新版本详情）
        act_check_update = QAction("检查更新…", menu)
        act_check_update.triggered.connect(
            lambda: self.check_updates(silent=False))
        menu.addAction(act_check_update)

        menu.addSeparator()

        act_quit = QAction("退出", menu)
        act_quit.triggered.connect(self.quit)
        menu.addAction(act_quit)

        # 菜单要挂在托盘上，否则会被垃圾回收，右键就没反应了
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()
        # 初始一定是"未启动"，这里统一走一次，保证图标和状态对得上
        self._update_tray_icon()

    def _on_tray_activated(self, reason):
        # 左键单击托盘：解锁桌面歌词（上锁后唯一的鼠标出口就是这里）。
        # 「关于」已经移到右键菜单，不再占用左键。
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.unlock_from_tray()

    def unlock_from_tray(self):
        """托盘左键：把歌词条从锁定状态解锁；已经解锁时只记一条日志。"""
        if self.locked:
            self.toggle_lock()
            print("[托盘] 左键单击：已解锁桌面歌词", flush=True)
        else:
            print("[托盘] 左键单击：当前已是解锁状态，无需操作", flush=True)

    def show_about(self):
        """托盘「关于」：显示启动画面，常驻到点击画面 / 按 Esc。"""
        if self._about_splash is None:
            self._about_splash = splash_module.SplashScreen(about=True)
        self._about_splash.show_about()
        print("[关于] 已打开关于画面（点击画面或按 Esc 关闭）", flush=True)

    def show_help(self):
        """托盘「帮助」：打开可滚动、可关闭的使用说明窗口。"""
        if self._help_dialog is None:
            self._help_dialog = help_window.HelpDialog()
        self._help_dialog.show()
        self._help_dialog.raise_()
        self._help_dialog.activateWindow()
        print("[帮助] 已打开帮助窗口", flush=True)

    # ------------------------------------------------------------------
    # 更新检查（只提示 + 打开下载页，不做自动下载安装）
    # ------------------------------------------------------------------
    # 启动时静默检查的节流：6 小时内只请求一次，避免频繁打扰 GitHub
    UPDATE_CHECK_INTERVAL = 6 * 3600

    def check_updates(self, silent: bool = True):
        """检查 GitHub 上有没有新版本。

        silent=True：启动时自动检查，失败不提示；有新版本用托盘气泡提醒。
        silent=False：用户点托盘「检查更新…」，成功/失败/已是最新都会给结果。
        """
        if self._update_checking:
            if not silent:
                self._show_update_message(
                    "检查更新", "正在检查更新，请稍候…")
            return
        # 启动检查按上次检查时间节流；手动检查永远真的去请求
        now = int(time.time())
        last = int(getattr(self.settings, "last_update_check", 0) or 0)
        if silent and now - last < self.UPDATE_CHECK_INTERVAL:
            print(
                f"[更新] 距离上次检查不足 {self.UPDATE_CHECK_INTERVAL // 3600} 小时，"
                f"本次启动跳过检查",
                flush=True,
            )
            return

        self._update_checking = True
        print(
            f"[更新] 开始检查更新（{'启动静默检查' if silent else '手动检查'}，"
            f"当前 v{__version__}）",
            flush=True,
        )

        def worker():
            # 后台线程只负责网络请求，绝不直接碰界面
            try:
                info = updater.fetch_latest(__version__)
                self._update_queue.put(("ok", info, silent))
            except Exception as exc:
                self._update_queue.put(("error", exc, silent))

        threading.Thread(target=worker, daemon=True).start()

    def _drain_update_queue(self):
        """主线程取后台检查结果（由 200ms 定时器驱动）。"""
        while True:
            try:
                kind, payload, silent = self._update_queue.get_nowait()
            except queue.Empty:
                return
            self._update_checking = False

            if kind == "error":
                # 启动检查失败：只记日志，不打扰用户；手动检查才提示
                print(f"[更新] 检查失败：{payload}", flush=True)
                if not silent:
                    self._show_update_message(
                        "检查更新失败",
                        f"暂时连不上 GitHub，请稍后再试。\n\n{payload}",
                        QMessageBox.Icon.Warning)
                continue

            # 请求成功才记录检查时间（失败时下次启动还能重试）
            self.settings.last_update_check = int(time.time())
            settings_store.save_settings(self.settings)
            info = payload
            if info is None:
                print("[更新] 当前已是最新版本", flush=True)
                if not silent:
                    self._show_update_message(
                        "检查更新",
                        f"当前已是最新版本（v{__version__}）。")
                continue

            self._available_update = info
            print(
                f"[更新] 发现新版本 v{info.version}（当前 v{__version__}）",
                flush=True,
            )
            self._notify_update(info, silent)

    def _notify_update(self, info, silent: bool):
        """有新版本时怎么提示：启动用托盘气泡，手动检查打开详情窗口。"""
        # 用户点过「跳过这个版本」：启动时不再打扰（手动检查仍会显示）
        skipped = (getattr(self.settings, "skipped_update_version", "") or "").strip()
        if silent and skipped == info.version:
            print(f"[更新] 用户已跳过 v{info.version}，启动时不提示", flush=True)
            return
        if silent:
            self.tray.showMessage(
                f"发现新版本 v{info.version}",
                "右键托盘 → 检查更新，查看更新内容",
                QSystemTrayIcon.MessageIcon.Information,
                8000,
            )
        else:
            self._show_update_dialog(info)

    def _show_update_message(self, title: str, text: str,
                             icon=QMessageBox.Icon.Information):
        """更新相关的简单提示框（不用 exec，避免把置顶歌词条锁死）。

        和「连接并重启网易云」的确认框同一套做法：
        - 无父窗口 + Win32 真置顶，保证压在歌词条上面；
        - 非模态 + 自己跑事件循环，模态不会把歌词条禁用。
        """
        box = QMessageBox()
        box.setWindowFlags(
            Qt.WindowType.Dialog | Qt.WindowType.WindowStaysOnTopHint)
        box.setWindowModality(Qt.WindowModality.NonModal)
        box.setWindowTitle(title)
        box.setIcon(icon)
        box.setText(text)
        ok = box.addButton("确定", QMessageBox.ButtonRole.AcceptRole)
        box.setDefaultButton(ok)

        loop = QEventLoop()
        ok.clicked.connect(loop.quit)
        box.rejected.connect(loop.quit)
        box.show()
        QTimer.singleShot(0, lambda: self._place_box_topmost(box))
        QTimer.singleShot(150, lambda: force_topmost(box))
        loop.exec()
        box.close()

    def _show_update_dialog(self, info):
        """更新详情窗口：说明 + 前往下载 / 稍后 / 跳过这个版本。

        注意：这里也不能用 box.exec()。exec() 是应用级模态，
        而歌词条是置顶悬浮窗，弹窗一旦被它压住，就会出现
        "点哪里都没反应、只能从任务栏关掉"的死锁。
        """
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        box = QMessageBox()
        box.setWindowFlags(
            Qt.WindowType.Dialog | Qt.WindowType.WindowStaysOnTopHint)
        box.setWindowModality(Qt.WindowModality.NonModal)
        box.setWindowTitle("发现新版本")
        box.setIcon(QMessageBox.Icon.Information)
        box.setText(f"发现新版本 v{info.version}")
        box.setInformativeText(
            f"当前版本：v{__version__}\n"
            f"最新版本：v{info.version}\n\n"
            "建议前往 GitHub 下载最新便携版压缩包。"
        )
        notes = (info.notes or "").strip()
        # 更新说明可能很长，放进“详细信息”里可滚动查看
        box.setDetailedText(notes or "（这个版本没有填写更新说明）")

        btn_download = box.addButton("前往下载", QMessageBox.ButtonRole.AcceptRole)
        btn_later = box.addButton("稍后", QMessageBox.ButtonRole.RejectRole)
        btn_skip = box.addButton(
            "跳过这个版本", QMessageBox.ButtonRole.DestructiveRole)
        box.setDefaultButton(btn_download)
        box.setEscapeButton(btn_later)

        state = {"action": "later"}
        loop = QEventLoop()

        def finish(action: str):
            state["action"] = action
            if loop.isRunning():
                loop.quit()

        btn_download.clicked.connect(lambda: finish("download"))
        btn_later.clicked.connect(lambda: finish("later"))
        btn_skip.clicked.connect(lambda: finish("skip"))
        # 点右上角 X 或按 Esc 都按「稍后」处理
        box.rejected.connect(lambda: finish("later"))

        box.show()
        QTimer.singleShot(0, lambda: self._place_box_topmost(box))
        QTimer.singleShot(150, lambda: force_topmost(box))
        loop.exec()

        # 先记下用户的选择再关窗：关窗时可能再发一次 rejected，
        # 如果关完再读 state，会把「前往下载」误改成「稍后」。
        action = state["action"]
        box.close()

        if action == "download":
            url = info.download_url or info.page_url
            QDesktopServices.openUrl(QUrl(url))
            print(f"[更新] 已打开下载页：{url}", flush=True)
        elif action == "skip":
            self.settings.skipped_update_version = info.version
            settings_store.save_settings(self.settings)
            print(
                f"[更新] 已跳过 v{info.version}，以后启动不再提示这个版本",
                flush=True,
            )
        # “稍后”什么都不做，下次启动或手动检查时还会再提示

    def _toggle_overlay(self, visible: bool):
        """托盘「显示歌词条」：只在运行中有效（停止后窗口本来就隐藏）。"""
        if not self.running:
            return
        self.overlay.setVisible(visible)
        if visible:
            self.overlay.reposition()
            if self.settings.always_on_top:
                win_utils.keep_topmost(int(self.overlay.winId()))

    def _save_layout(self):
        """拖动/缩放结束：把窗口位置、尺寸、字号存进设置，重启后原样恢复。"""
        settings_store.save_settings(self.settings)
        # 设置窗口如果开着，把滑块同步到新字号（静默，不再反推窗口尺寸）
        if self.settings_dialog is not None:
            self.settings_dialog.sync_font_scale()
        print(
            f"[设置] 已保存窗口位置/尺寸：({self.settings.win_x},{self.settings.win_y}) "
            f"{self.settings.win_w}x{self.settings.win_h} 字号倍率={self.settings.font_scale:.3f}",
            flush=True,
        )

    # ------------------------------------------------------------------
    # 齿轮菜单（和更多设置同源）
    # ------------------------------------------------------------------
    def open_gear_menu(self, global_pos):
        """调整菜单栏的 ⚙：弹出一个和设置同源的快捷菜单。

        每次打开都按当前设置重新生成勾选状态，所以从「更多设置」里改完，
        再点齿轮看到的也是最新的，不存在两边各存一份。
        """
        menu = QMenu(self.overlay)
        s = self.settings

        act_top = menu.addAction("歌词置顶")
        act_top.setCheckable(True)
        act_top.setChecked(bool(s.always_on_top))
        act_top.toggled.connect(lambda checked: self._gear_change(always_on_top=bool(checked)))

        # 文案跟着当前状态走：双行时提示"切换成单行"，单行时反之
        act_layout = menu.addAction(
            "切换成单行" if s.layout_mode == "double" else "切换成双行")
        act_layout.triggered.connect(
            lambda: self._gear_change(
                layout_mode="single" if s.layout_mode == "double" else "double")
        )

        # 副行内容：三档互斥，和托盘、更多设置同源
        sec_menu = menu.addMenu("副行内容")
        sec_group = QActionGroup(sec_menu)
        for label, value in (("无", "none"), ("中文翻译", "translation"),
                             ("罗马音", "romaji")):
            act = sec_menu.addAction(label)
            act.setCheckable(True)
            act.setChecked(s.secondary_content == value)
            act.setActionGroup(sec_group)
            act.triggered.connect(
                lambda _c=False, v=value: self._gear_change(secondary_content=v))

        # 片假名标注模式：关 / 平假名 / 英文（和托盘、设置同源）
        kata_menu = menu.addMenu("片假名标注")
        kata_group = QActionGroup(kata_menu)
        for label, value in (("关", "off"), ("平假名", "hiragana"),
                             ("英文", "english")):
            act = kata_menu.addAction(label)
            act.setCheckable(True)
            act.setChecked(s.katakana_mode == value)
            act.setActionGroup(kata_group)
            act.triggered.connect(
                lambda _c=False, v=value: self._set_katakana_mode(v))

        menu.addSeparator()

        dir_menu = menu.addMenu("文字方向")
        dir_group = QActionGroup(dir_menu)
        for label, value in (("横排", "horizontal"), ("竖排", "vertical")):
            act = dir_menu.addAction(label)
            act.setCheckable(True)
            act.setChecked(s.orientation == value)
            act.setActionGroup(dir_group)
            act.triggered.connect(lambda _c=False, v=value: self._gear_change(orientation=v))

        align_menu = menu.addMenu("对齐方式")
        align_group = QActionGroup(align_menu)
        for label, value in (("居中", "center"), ("左对齐", "left"),
                             ("右对齐", "right"), ("左右分离", "split")):
            act = align_menu.addAction(label)
            act.setCheckable(True)
            act.setChecked(s.align == value)
            act.setActionGroup(align_group)
            act.triggered.connect(lambda _c=False, v=value: self._gear_change(align=v))

        menu.addSeparator()

        # ---- 歌词来源 ----
        act_search = menu.addAction("联网搜词")
        act_search.triggered.connect(self.manual_search_lyrics)
        act_delete = menu.addAction("删除当前歌词")
        act_delete.triggered.connect(self.delete_current_lyrics)

        menu.addSeparator()
        act_more = menu.addAction("更多设置…")
        act_more.triggered.connect(self.open_settings)

        menu.exec(global_pos)

    def _gear_change(self, **changes):
        """齿轮菜单里的改动：写进同一份设置 → 立即生效 → 存盘 → 同步设置窗口。"""
        for key, value in changes.items():
            setattr(self.settings, key, value)
        self.settings.clamp()
        self._apply_settings_live(self.settings)
        settings_store.save_settings(self.settings)
        if self.settings_dialog is not None:
            self.settings_dialog.sync_from_settings()
        summary = "、".join(f"{k}={v}" for k, v in changes.items())
        print(f"[菜单] 已修改 {summary}（已存盘）", flush=True)

    # ------------------------------------------------------------------
    # 全局快捷键（设置页与启动时共用）
    # ------------------------------------------------------------------
    def _hotkey_field(self, action: str) -> str:
        """动作名 → settings 里的字段名。"""
        return {
            "lock": "hotkey_lock",
            "topmost": "hotkey_topmost",
            "visible": "hotkey_visible",
        }.get(action, "")

    def change_hotkey(self, action: str, combo: str):
        """设置页改了快捷键：先注册，成功才写进设置并立刻存盘。

        返回 (成功?, 失败原因)——失败时设置页会弹窗提示并恢复原组合。
        """
        ok, message = self.hotkeys.register(action, combo)
        label = hotkeys.ACTION_LABELS.get(action, action)
        if not ok:
            print(f"[快捷键] 注册失败：{label} {combo or '（空）'} → {message}", flush=True)
            return False, message
        field = self._hotkey_field(action)
        if field:
            setattr(self.settings, field, combo)
            settings_store.save_settings(self.settings)
        print(f"[快捷键] {label} = {combo or '未设置'}（已注册并保存）", flush=True)
        return True, ""

    def _register_saved_hotkeys(self):
        """启动时按 settings.json 里保存的组合重新注册；失败会明确提示。"""
        failures = []
        for action, field in (
            ("lock", "hotkey_lock"),
            ("topmost", "hotkey_topmost"),
            ("visible", "hotkey_visible"),
        ):
            combo = getattr(self.settings, field, "")
            if not combo:
                continue
            ok, message = self.hotkeys.register(action, combo)
            label = hotkeys.ACTION_LABELS.get(action, action)
            if ok:
                print(f"[快捷键] 已注册 {label} = {combo}", flush=True)
            else:
                print(f"[快捷键] 启动注册失败 {label} = {combo}：{message}", flush=True)
                failures.append(f"{label}：{message}")
        if failures:
            self.tray.showMessage(
                "部分快捷键注册失败",
                "\n".join(failures),
                QSystemTrayIcon.MessageIcon.Warning,
                6000,
            )

    def _on_hotkey(self, action: str):
        """全局热键触发：执行对应动作（和托盘/菜单走同一套方法）。"""
        if action == "lock":
            self.toggle_lock()
            print("[快捷键] 触发：锁定/解锁", flush=True)
        elif action == "topmost":
            self._gear_change(always_on_top=not self.settings.always_on_top)
            print(
                f"[快捷键] 触发：置顶/取消 → "
                f"{'置顶' if self.settings.always_on_top else '取消置顶'}",
                flush=True,
            )
        elif action == "visible":
            if not self.running:
                print("[快捷键] 触发显示/隐藏：程序未启动，忽略", flush=True)
                return
            self.act_visible.setChecked(not self.act_visible.isChecked())
            print(
                f"[快捷键] 触发：显示/隐藏 → "
                f"{'显示' if self.overlay.isVisible() else '隐藏'}",
                flush=True,
            )

    # ------------------------------------------------------------------
    # 更多设置
    # ------------------------------------------------------------------
    def open_settings(self):
        """打开设置窗口（复用同一个，避免叠出好几个）。"""
        if self.settings_dialog is None:
            self.settings_dialog = SettingsDialog(
                self.settings,
                on_change=self._apply_settings_live,
                on_commit=self._commit_settings,
                parent=None,
                on_clean_cache=self.clean_lyrics_cache,
                on_reset_data=self.reset_all_data,
                on_hotkey_change=self.change_hotkey,
                on_progress_status=self.progress_status_text,
                on_ncm_restart=self.connect_direct_mode,
                on_ncm_manual=self.choose_manual_mode,
                # 网易云路径：显示解析结果 / 保存用户手选的 exe
                on_ncm_exe_status=self.ncm_exe_status_text,
                on_ncm_path_change=self.set_ncm_exe_path,
                # 纠错库导出/导入：从托盘移进设置窗口的「纠错库」标签页
                on_export_pron=self.export_pronunciations,
                on_import_pron=self.import_pronunciations,
            )
        else:
            # 打开时先按当前设置刷新一遍控件，避免齿轮菜单改过后窗口显示旧值
            self.settings_dialog.sync_from_settings()
        self.settings_dialog.show()
        self.settings_dialog.raise_()
        self.settings_dialog.activateWindow()

    def _apply_settings_live(self, new_settings):
        """滑块一动就立即生效：重算字号尺寸并重绘。"""
        self.settings = new_settings
        # 整体时间补偿：直接喂给秒表，换歌也会继续叠加
        self.clock.extra_ms = float(new_settings.global_offset_ms)
        self.overlay.apply_settings(new_settings)
        self._rebuild_view()
        # 托盘里的「副行内容」勾选状态跟着设置走（防止两处状态不一致）
        self._sync_secondary_actions()
        # 托盘里的「片假名标注」勾选状态同理
        self._sync_katakana_actions()

        # 联网抓词开关同理：设置窗口和托盘菜单是同一个状态
        if self.act_fetch.isChecked() != bool(new_settings.auto_fetch):
            self.act_fetch.blockSignals(True)
            self.act_fetch.setChecked(bool(new_settings.auto_fetch))
            self.act_fetch.blockSignals(False)

        # 歌词置顶同理：齿轮菜单 / 设置窗口 / 托盘三处共用一份状态
        if self.act_topmost.isChecked() != bool(new_settings.always_on_top):
            self.act_topmost.blockSignals(True)
            self.act_topmost.setChecked(bool(new_settings.always_on_top))
            self.act_topmost.blockSignals(False)

        # 网易云直连开关：立即建立或断开后台探测器（程序未启动时只记状态）
        self._sync_progress_probe()
        # 模式勾选与托盘图标跟着一起变
        self._sync_mode_actions()
        self._update_tray_icon()

    def _commit_settings(self, settings):
        """关闭设置窗口时存盘。"""
        settings_store.save_settings(settings)
        print(
            f"[设置] 已保存 字号={settings.font_scale:.2f} "
            f"当前色={settings.current_color} 待唱色={settings.next_color} "
            f"注音色={settings.ruby_color} "
            f"背景={settings.bg_opacity}% 副行={self._secondary_label()} "
            f"排版={settings.layout_mode} 对齐={settings.align} 描边={'开' if settings.outline else '关'} "
            f"置顶={'开' if settings.always_on_top else '关'} "
            f"整体补偿={settings.global_offset_ms:+d}ms "
            f"直连={'开' if settings.ncm_read_progress else '关'}",
            flush=True,
        )

    def _secondary_label(self) -> str:
        """设置里副行内容的可读名字（日志/调试面板共用）。"""
        return {
            "none": "无",
            "translation": "中文翻译",
            "romaji": "罗马音",
        }.get(self.settings.secondary_content, "无")

    def _sync_secondary_actions(self):
        """把托盘菜单里的三档勾选同步到当前设置。"""
        for value, act in self.act_secondary_actions.items():
            act.blockSignals(True)
            act.setChecked(self.settings.secondary_content == value)
            act.blockSignals(False)

    def _sync_katakana_actions(self):
        """把托盘菜单里的「片假名标注」三档勾选同步到当前设置。

        托盘可能在启动早期就调用这里，所以用 getattr 兜底（菜单还没建时不做事）。
        """
        for value, act in getattr(self, "act_katakana_actions", {}).items():
            act.blockSignals(True)
            act.setChecked(self.settings.katakana_mode == value)
            act.blockSignals(False)

    def _set_secondary(self, value: str):
        """托盘「副行内容」：切换无 / 中文翻译 / 罗马音。"""
        if value not in settings_store.Settings.SECONDARY_MODES:
            return
        self.settings.secondary_content = value
        self._apply_settings_live(self.settings)
        settings_store.save_settings(self.settings)
        if self.settings_dialog is not None:
            self.settings_dialog.sync_from_settings()
        print(f"[设置] 副行内容 = {self._secondary_label()}", flush=True)

    def _katakana_label(self) -> str:
        """片假名标注模式的可读名字（日志用）。"""
        return {
            "off": "关",
            "hiragana": "平假名",
            "english": "英文",
        }.get(self.settings.katakana_mode, "关")

    def _set_katakana_mode(self, value: str):
        """切换「片假名标注模式」：关 / 平假名 / 英文。

        自定义读音会按类型跟随模式：每种模式只显示对应类型的自定义，
        类型不匹配时用自动注音；选「关」时所有注音都隐藏。
        """
        if value not in settings_store.Settings.KATAKANA_MODES:
            return
        if value == self.settings.katakana_mode:
            return
        self.settings.katakana_mode = value
        settings_store.save_settings(self.settings)
        # 注音结果变了，必须整份重算（_reannotate 内部会重建视图并重绘）
        self._reannotate()
        # 只同步托盘/设置里的勾选状态，不走 _apply_settings_live：
        # 那条路会进 overlay.apply_settings → reposition，把用户手动调过的
        # 背景尺寸按"字号/方向变了"重算（画布会缩回默认大小）。
        # 片假名模式只改变注音内容，和窗口几何无关。
        self._sync_katakana_actions()
        if self.settings_dialog is not None:
            self.settings_dialog.sync_from_settings()
        print(f"[设置] 片假名标注 = {self._katakana_label()}", flush=True)

    def _toggle_auto_fetch(self, checked: bool):
        """托盘快捷开关：是否允许联网抓词。

        关掉后程序不会再发任何请求；已经在缓存里的歌词照常使用。
        """
        self.settings.auto_fetch = bool(checked)
        settings_store.save_settings(self.settings)
        print(f"[抓词] 联网抓词 = {'开' if checked else '关'}", flush=True)

    def _align_translation_flags(self):
        """让"原文/译文"标记以解析结果为准，防止行在排版阶段消失。

        解析阶段（lyrics.py）已经明确判定过每一行是原文还是译文；
        注音阶段对"没有标记"的纯文本还有一层启发式判断，边界上可能误判：
        例如「Weekend 愛？」这种没有假名、含汉字/英文/标点的日文行，
        被判成译文后会挂到上一行、从原文行序里消失——表现就是"整句没出现"。
        这里逐行对齐，并打印被纠正的行，方便以后定位。
        """
        if self.doc is None:
            return
        if len(self.doc.lines) != len(self.annotated):
            print(
                f"[歌词] 行数异常：解析 {len(self.doc.lines)} 行，"
                f"注音结果 {len(self.annotated)} 行",
                flush=True,
            )
            return
        fixed = []
        for index, (line, ann) in enumerate(zip(self.doc.lines, self.annotated)):
            if bool(ann.is_translation) != bool(line.is_translation):
                fixed.append((index + 1, line.time_ms, line.text,
                              line.is_translation))
                ann.is_translation = line.is_translation
        if fixed:
            print(
                f"[歌词] 已纠正注音阶段误判的原文/译文标记 {len(fixed)} 行：",
                flush=True,
            )
            for line_no, time_ms, text, is_translation in fixed[:10]:
                kind = "译文" if is_translation else "原文"
                print(
                    f"[歌词]   第 {line_no} 行 {time_ms / 1000:.3f}s "
                    f"{text!r} → {kind}",
                    flush=True,
                )

    def _rebuild_view(self):
        """整理"原文行"列表、译文对照表和罗马音，然后按当前位置摆好槽位。

        注意：副行（中文翻译 / 罗马音）不参与编号，只作为当前原文行的
        附属内容显示在第二个槽位；关掉副行时列表内容完全不受影响。
        """
        originals = []
        translations = {}
        for idx, ann in enumerate(self.annotated):
            if ann.is_translation:
                # 翻译行紧跟在原文后面：挂到最近的一条原文行上
                if originals:
                    translations[len(originals) - 1] = ann
                continue
            # 原文行：时间轴取歌词文档里的原始时间
            time_ms = self.doc.lines[idx].time_ms if self.doc else idx * 1000
            originals.append((time_ms, ann))

        self.view_timed = originals
        self.view_lines = [ann for _t, ann in originals]
        self.trans_map = translations
        # 罗马音由"我们自己的假名读音"转写，和注音共用同一套读音，
        # 所以改了某个词的读音后，下一次重建视图罗马音就会跟着变。
        # 用户手改过的行优先：先查纠错库里的按行覆盖，没有才用自动转写。
        title, artist = self._song_pair()
        overrides = self.pron.romaji_for(title, artist)
        self.view_romaji = [
            overrides.get(idx) or romaji.line_to_romaji(ann)
            for idx, ann in enumerate(self.view_lines)
        ]

        # 有歌词 + 有时间轴 → 打开自动翻行；否则只能靠手动载入新歌词
        self.sync_enabled = bool(
            self.doc is not None and self.doc.has_timing and self.view_timed
        )

        # 行数可能变少，把页码收回来，避免停在空白页
        max_start = max(0, len(self.view_lines) - 1)
        self.page_start = min(self.page_start, max_start)
        self._sync_to_position(force=not self.sync_enabled)

    # ------------------------------------------------------------------
    # 歌词加载
    # ------------------------------------------------------------------
    def load_lyrics(self, doc, note: str = "", path: str = ""):
        """把一份歌词文档接进界面：逐行注音 → 显示第一段。

        path 是这份歌词对应的文件（能删、能复用）；没有文件时留空。
        """
        if doc is None or not doc.lines:
            self._lyric_error = "歌词为空或解析不出内容"
            self.overlay.set_lyric_hint("歌词为空，请换一份 LRC 或粘贴文本")
            print(f"[歌词] 载入失败：{self._lyric_error}", flush=True)
            return

        started = time.time()
        self.doc = doc
        # 记下"这份歌词是谁的、从哪来的"：切歌后据此判断是否需要清空，
        # 删除错误歌词也靠这个路径。
        self._lyric_path = path or ""
        self._lyric_owner = self._song_key()
        # 注音时把"当前这首歌的纠错"一起传进去（本曲覆盖全局；没有纠错就是词典读音）
        overrides = self._overrides()
        # 一次性把所有行都注好音：比每帧现算快得多（本文件 4 行，真实歌词几十行也只要零点几秒）
        title, artist = self._song_pair()
        # 逐行的"单处读音"：同一个词可以在不同位置读不同的音
        occ_overrides, occ_kinds = self._occurrence_lists(doc.lines)
        self.annotated = self._ensure_engine().annotate_lines(
            [line.text for line in doc.lines], overrides,
            flags=[line.is_translation for line in doc.lines],
            log_key=f"{title}|{artist}",
            log_label=f"{title or '未知歌曲'} / {artist or '未知歌手'}",
            katakana_mode=self.settings.katakana_mode,
            override_kinds=self._override_kinds(),
            occurrence_overrides_list=occ_overrides,
            occurrence_kinds_list=occ_kinds)
        # 以解析结果为准对齐标记：防止「Weekend 愛？」这类行在注音阶段
        # 被误判成译文而从原文行序里消失。
        self._align_translation_flags()
        self._apply_manual_readings()
        # 把每行的时间轴和注音结果绑在一起，自动翻行时直接查这张表
        self.timed_all = list(zip([line.time_ms for line in doc.lines], self.annotated))
        self.page_start = 0
        self._lyric_error = ""
        self._rebuild_view()   # 重建原文行 / 译文 / 罗马音，再按当前位置显示

        # ---- 行数自查 ----
        # 一眼看出"文件里有多少原文行 → 排版后真正参与显示多少行"。
        # 两者不相等就说明中间有过滤/误判吃掉了行，日志会打印具体差异。
        file_originals = sum(1 for line in doc.lines if not line.is_translation)
        shown_originals = sum(1 for a in self.annotated if not a.is_translation)
        print(
            f"[歌词] 行数核对：文件 {len(doc.lines)} 行"
            f"（原文 {file_originals} / 译文 {len(doc.lines) - file_originals}）"
            f" → 显示 {len(self.view_timed)} 行"
            f"（原文 {shown_originals} / 副行 {len(self.annotated) - shown_originals}）",
            flush=True,
        )
        if (file_originals != shown_originals
                or len(self.view_timed) != file_originals):
            print(
                "[歌词] 警告：原文行数与文件不一致，请把本段日志和歌词文件一起反馈",
                flush=True,
            )

        bad = sum(1 for line in self.annotated if line.error)
        translated = sum(1 for line in self.annotated if line.is_translation)
        longest = max((len(a.text) for a in self.annotated if not a.is_translation),
                      default=0)
        cost = (time.time() - started) * 1000
        # 来源分两层显示：note 说明"是怎么来的"（联网抓词/自动匹配…），
        # doc.source 是具体文件名。两者不同时都打出来，排查"到底用了哪个文件"更快。
        origin = note or doc.source or "未知"
        origin_file = (
            f"｜文件={doc.source}" if doc.source and doc.source not in origin else ""
        )
        if path and os.path.basename(path) not in origin_file:
            origin_file += f"｜路径={os.path.basename(path)}"
        first_ms = doc.lines[0].time_ms if doc.lines else 0
        print(
            f"[歌词] 已载入「{doc.title or '未命名'}」/ {doc.artist or '未知歌手'} "
            f"共 {len(doc.lines)} 行（{'带时间轴' if doc.has_timing else '无时间轴'}，"
            f"首行 {first_ms}ms）"
            f" / 来源={origin}{origin_file} / 注音耗时 {cost:.0f}ms / 出错行 {bad} "
            f"/ 中文行 {translated} / 最长句 {longest} 字"
            f" / 已忽略名单 {doc.removed_credits} 行",
            flush=True,
        )
        # 排查"前几句不显示"：明确写出这次从第几行开始显示、为什么。
        # 有时间轴且当前位置已经过了开头时，本来就会从中间开始——
        # 换机后如果看到起点很大，多半是秒表位置/歌曲识别不对，不是歌词丢了。
        if self.view_timed:
            print(
                f"[歌词] 显示起点：第 {self.page_start + 1}/{len(self.view_timed)} 行 "
                f"（当前位置 {playback_sync.fmt_ms(self.clock.position_ms)}，"
                f"{'自动翻行' if self.sync_enabled else '静态显示'}）",
                flush=True,
            )

        # 有纠错时再补一行，明确说明"这份歌词用上了哪些纠错"
        self._log_override_hits()

    def _romaji_slot(self, index: int):
        """把第 index 行的自动罗马音包装成可绘制的"副行"。

        纯符号 / 纯英文行转写结果就是原文，照样显示；
        转写为空（空行）时返回 None，让下行留空并保持行高。
        """
        if index < 0 or index >= len(self.view_romaji):
            return None
        text = self.view_romaji[index]
        if not text:
            return None
        # 用单个 piece 交给现有排版逻辑，不需要注音
        import furigana   # 延迟导入：只在显示罗马音副行时才会走到这里
        return furigana.AnnotatedLine(
            text=text,
            pieces=[furigana.RubyPiece(base=text, ruby="")],
            is_romaji=True,
        )

    def _display_slots(self):
        """算这一帧两个槽位各放什么，返回 (上行, 下行, 当前槽位)。

        规则（用户逐条确认过）：
        - 副行=中文翻译：上行=当前原文行，下行=它的译文（没有译文就留空，
          不拿下一行原文来填，否则和"双行原文"模式分不清）；
        - 副行=罗马音：上行=当前原文行，下行=自动转写的罗马音（规则同上）；
        - 副行=无 + 双行：第 i 行固定占 i%2 槽位，另一槽显示下一行；
          最后一行时另一槽留空，不回退显示上一行；
        - 副行=无 + 单行：只显示当前行（放上行槽）。
        """
        total = len(self.view_lines)
        if total == 0:
            return None, None, 0
        i = max(0, min(self.page_start, total - 1))
        current = self.view_lines[i]

        # 选了副行（中文翻译 / 罗马音）→ 一律按"原文 + 副行"摆放，
        # 即使设置里是单行也一样（单行+副行自动变双行）
        if self.settings.secondary_content == "translation":
            return current, self.trans_map.get(i), 0
        if self.settings.secondary_content == "romaji":
            return current, self._romaji_slot(i), 0

        if self.settings.layout_mode == "single":
            return current, None, 0

        # 双行原文：固定槽位，i 是偶数放上行、奇数放下行
        nxt = self.view_lines[i + 1] if i + 1 < total else None
        if i % 2 == 0:
            return current, nxt, 0
        return nxt, current, 1

    def _apply_lyrics(self):
        """把当前两行摆到固定槽位（内容由 _display_slots 决定）。"""
        if not self.view_lines:
            self.overlay.set_slots(None, None, 0)
            self.overlay.set_lyric_hint("尚未载入歌词")
            return
        slot0, slot1, current_slot = self._display_slots()
        self.overlay.set_slots(slot0, slot1, current_slot)

    def open_lrc_file(self):
        """托盘菜单：选一个本地 LRC 文件载入。"""
        os.makedirs(LYRICS_DIR, exist_ok=True)
        path, _ = QFileDialog.getOpenFileName(
            self.panel, "选择歌词文件", LYRICS_DIR,
            "歌词文件 (*.lrc *.txt);;所有文件 (*.*)",
        )
        if not path:
            return
        try:
            # 用户自己选的文件：宽松解析，尽量不丢行
            doc = lyrics.load_lrc_file(path, preserve_all=True)
        except Exception as exc:
            self._lyric_error = str(exc)
            print(f"[歌词] 读取文件失败：{exc}", flush=True)
            self.overlay.set_lyric_hint(f"读取失败：{os.path.basename(path)}")
            return
        # 永久保存到歌词库（按当前播放的歌曲命名），切歌回来还能自动匹配
        saved = self._persist_user_lyric(doc, "上传")
        self.load_lyrics(doc, f"载入文件 {os.path.basename(path)}", saved or path)

    def _persist_user_lyric(self, doc, label: str) -> str:
        """把用户上传/粘贴/手选的歌词保存进歌词库，返回保存后的文件路径。

        以前上传和粘贴只在内存里替换当前歌词，切几首歌再回来就丢了。
        现在统一落盘成「歌名 - 歌手.lrc」，并和联网缓存区分开：
        「清理歌词缓存」不会删掉用户自己的歌词。
        """
        title, artist = self._song_pair()
        if not title:
            print(f"[歌词] 还没识别到歌曲，{label}歌词仅本次显示（未保存）",
                  flush=True)
            return ""
        path = netease_lyrics.cache_path(LYRICS_DIR, title, artist)
        try:
            lyrics.save_lyric_file(path, doc)
        except Exception as exc:
            print(f"[歌词] {label}歌词保存失败：{exc}", flush=True)
            return ""
        # 用户词不是"联网缓存"，也不该沿用旧的抓词来源记录；
        # 同时登记为"用户歌词"，防止正在进行的自动抓词把文件覆盖掉。
        netease_lyrics.forget_cache_path(path)
        netease_lyrics.forget_match(path)
        netease_lyrics.mark_user_lyric(path)
        print(f"[歌词] 已保存{label}歌词 → {path}", flush=True)
        return path

    def paste_lyrics(self):
        """托盘菜单：把歌词直接粘贴进来（LRC 或纯文本都行）。"""
        text, ok = QInputDialog.getMultiLineText(
            self.panel, "粘贴歌词",
            "把 LRC 或纯文本歌词粘贴到这里（可以带 [00:12.34] 这样的时间标签）：", "",
        )
        if not ok or not text.strip():
            return
        doc = lyrics.parse_lrc(text, source="手动粘贴", preserve_all=True)
        # 粘贴的内容通常没有元信息，用当前正在播的歌名补上，方便以后自动匹配
        if not doc.title and self.last_ncm and self.last_ncm.song:
            doc.title = self.last_ncm.song
            doc.artist = self.last_ncm.artist
        # 永久保存：下次切回这首歌直接用，不会再变回错的词
        saved = self._persist_user_lyric(doc, "粘贴")
        self.load_lyrics(doc, "粘贴", saved)

    def manual_search_lyrics(self):
        """托盘：手动联网搜词。用户自己搜、自己选真正正确的那一份。

        为什么不用 dlg.exec()：exec() 会把窗口设成应用级模态，置顶的歌词条
        会被禁用——被歌词条挡住时点它没反应，还会一直响系统提示音。
        这里和「连接并重启网易云」确认框用同一套做法：
        非模态 + Win32 真正置顶，搜词窗口始终压在歌词条上面；
        弹窗期间歌词条照常可以拖动，不会再响提示音。
        """
        song, artist = self._song_pair()
        keyword = f"{song} {artist}".strip()
        dlg = lyric_search_dialog.LyricSearchDialog(keyword, self.panel)
        self._search_dialog = dlg
        state = {"accepted": False}
        loop = QEventLoop()

        def finish(accepted: bool):
            state["accepted"] = bool(accepted)
            if loop.isRunning():
                loop.quit()

        # accept/reject/点 × 关闭都会发 finished，统一收到这里结束等待
        dlg.finished.connect(
            lambda code: finish(code == QDialog.DialogCode.Accepted))
        try:
            dlg.show()
            # show() 之后窗口句柄才真正存在，这时再压到置顶层
            QTimer.singleShot(0, lambda: force_topmost(dlg))
            loop.exec()
            row = dlg.selected_song() if state["accepted"] else None
        finally:
            dlg.close()
            self._search_dialog = None
        if not row:
            return
        if self._fetching:
            QMessageBox.information(
                self.panel, "正在下载", "另一份歌词正在下载，请稍后重试。")
            return
        song, artist = self._song_pair()
        if not song:
            QMessageBox.information(
                self.panel, "未识别到当前歌曲",
                "请先在网易云播放目标歌曲，或通过「载入 LRC 文件」/「粘贴歌词」载入歌词。\n"
                "缺少当前曲目信息，无法确定歌词的保存对象。")
            return
        self._fetching = f"{song}|{artist}"
        self.overlay.set_lyric_hint(f"正在下载《{row.get('name')}》的歌词…")
        print(
            f"[抓词] 手动选择：{row.get('name')!r} / {row.get('artists')!r} "
            f"（id={row.get('id')} 专辑={row.get('album') or '—'} "
            f"时长={row.get('duration_ms') or 0}ms）→ 保存给《{song}》",
            flush=True,
        )
        threading.Thread(
            target=self._manual_fetch_worker,
            args=(song, artist, row),
            daemon=True,
        ).start()

    def _manual_fetch_worker(self, song: str, artist: str, row: dict):
        """后台线程：按用户选中的 song_id 取词并保存。"""
        try:
            result = netease_lyrics.fetch_and_cache_song(
                row.get("id"), song, artist, LYRICS_DIR,
                album=row.get("album") or "",
                duration_ms=row.get("duration_ms") or 0)
        except Exception as exc:
            result = netease_lyrics.FetchResult(
                False, reason=f"未预期异常（{exc}）")
        self._fetch_queue.put((song, artist, result, True))

    def delete_current_lyrics(self):
        """托盘：删除当前这份不正确的歌词（只删歌词库里的文件）。"""
        song, artist = self._song_pair()
        path = self._lyric_path
        if not path:
            QMessageBox.information(
                self.panel, "删除当前歌词",
                "当前歌词无对应文件，无法删除。")
            return
        lib = os.path.abspath(LYRICS_DIR).lower()
        target = os.path.abspath(path).lower()
        if not target.startswith(lib + os.sep):
            QMessageBox.information(
                self.panel, "删除当前歌词",
                "此歌词来自外部文件。\n"
                "为避免误删原文件，当前操作不会删除该文件；"
                "可通过「联网搜词」或「粘贴歌词」替换。")
            return
        answer = QMessageBox.question(
            self.panel, "删除当前歌词",
            f"确定删除这份歌词吗？\n{os.path.basename(path)}\n\n"
            "删除后可重新联网搜词、载入 LRC 文件或粘贴歌词。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            os.remove(path)
        except Exception as exc:
            QMessageBox.warning(
                self.panel, "删除失败", f"无法删除文件：\n{exc}")
            print(f"[歌词] 删除失败 {path}：{exc}", flush=True)
            return
        # 清掉缓存登记和来源记录，避免下次清理/匹配时又把它算进来
        netease_lyrics.forget_cache_path(path)
        netease_lyrics.forget_match(path)
        netease_lyrics.unmark_user_lyric(path)
        print(f"[歌词] 已删除错误歌词 → {path}", flush=True)
        self._clear_lyrics_for_new_song(song, artist)
        self.overlay.set_lyric_hint(
            "歌词已删除：可通过托盘菜单执行「手动联网搜词」、载入 LRC 文件或粘贴歌词。")

    def _clear_lyrics_for_new_song(self, song: str, artist: str):
        """切歌时立即清空上一首的歌词，等本地匹配 / 联网抓词的结果。

        这是"串词"问题的第一道防线：只要识别到换歌，旧歌词立刻失效，
        哪怕后面本地和网络都没找到，也只会显示提示，不会继续挂着上一首的词。
        """
        self.doc = None
        self.annotated = []
        self.view_lines = []
        self.view_romaji = []
        self.view_timed = []
        self.timed_all = []
        self.trans_map = {}
        self.page_start = 0
        self.sync_enabled = False
        self._lyric_path = ""
        self._lyric_owner = playback_sync.make_song_key(song, artist)
        self.overlay.set_slots(None, None, 0)
        self.overlay.set_line_progress(None, None)
        self.overlay.set_lyric_hint(f"正在查找《{song or '当前歌曲'}》的歌词…")
        print(f"[歌词] 切歌清空旧歌词 → {song!r} / {artist!r}", flush=True)

    def _try_auto_match(self, song: str, artist: str = "") -> bool:
        """切歌时，去本地歌词库找这首歌的文件。返回是否命中。"""
        os.makedirs(LYRICS_DIR, exist_ok=True)
        path = lyrics.find_local_lyric(LYRICS_DIR, song, artist)
        if not path:
            print(f"[歌词] 本地歌词库没有精确匹配：{song!r} / {artist!r}", flush=True)
            return False
        print(f"[歌词] 本地匹配：{os.path.basename(path)}", flush=True)
        try:
            # ---- 疑似"错词缓存"检查 ----
            # 同名同歌手可能对应多个投稿（现场版、翻唱版…），词完全不同。
            # 如果缓存记录里的时长和播放列表里这首歌差太多，说明这份缓存
            # 很可能不是当前这一版，宁可不显示，也不要继续挂错词。
            track = ncm_window.read_queue_track(song, artist)
            saved0 = netease_lyrics.match_info(path)
            if saved0 and not saved0.get("manual"):
                matched_name = saved0.get("matched_name") or ""
                # 1) 缓存记录里"当时搜到的歌名"和现在这首歌对不上 → 很可能是串词
                if matched_name and not netease_lyrics.title_matches(song, matched_name):
                    print(
                        f"[歌词] 缓存歌名对不上，暂不采用：{os.path.basename(path)} "
                        f"（缓存={matched_name!r} / 当前={song!r}）→ 强制重新抓词",
                        flush=True,
                    )
                    if self.settings.auto_fetch:
                        self.overlay.set_lyric_hint("歌词与当前曲目可能不匹配，正在重新下载…")
                        self._maybe_auto_fetch(song, artist, force=True)
                    else:
                        self.overlay.set_lyric_hint(
                            "歌词与当前曲目可能不匹配：可从托盘菜单执行「手动联网搜词」，"
                            "或在齿轮菜单删除当前歌词。")
                    return True
                # 2) 时长对不上 → 同名不同投稿（现场版/翻唱），也不采用
                saved_dur = int(saved0.get("duration_ms") or 0)
                if (track is not None and saved_dur and track.duration_ms
                        and abs(saved_dur - track.duration_ms) > 10000):
                    print(
                        f"[歌词] 疑似错词缓存，暂不采用：{os.path.basename(path)} "
                        f"（缓存时长 {saved_dur}ms / 播放列表 {track.duration_ms}ms）→ 强制重新抓词",
                        flush=True,
                    )
                    if self.settings.auto_fetch:
                        # force=True 才会覆盖旧文件；否则 fetch_and_cache 会认为"已有缓存"
                        self.overlay.set_lyric_hint("歌词版本可能不匹配，正在重新下载…")
                        self._maybe_auto_fetch(song, artist, force=True)
                    else:
                        self.overlay.set_lyric_hint(
                            "歌词版本可能不匹配：可从托盘菜单执行「手动联网搜词」，"
                            "或在齿轮菜单删除当前歌词。")
                    return True
            # load_cache_file 会先体检：旧格式 / 有重复译文且能安全判断时自动升级 v2；
            # 原文译文无法确定时不写回文件，标记 needs_refetch。
            doc, report = lyrics.load_cache_file(path)
            if report.get("rewritten"):
                # 被我们升级/修复过的文件纳入缓存清单，清缓存时能被正确识别
                netease_lyrics.register_cache_path(path)
                print(
                    f"[缓存] 已自动升级为 v2：{report['name']} "
                    f"（{report['file_lines']} 行有效 → 解析 {report['parsed_lines']} 行，"
                    f"首行 {report['first_time_ms']}ms）",
                    flush=True,
                )
            elif report.get("needs_refetch"):
                print(
                    f"[缓存] 体检不合格：{report['name']} "
                    f"（有效 {report['file_lines']} 行 / 解析 {report['parsed_lines']} 行，"
                    f"首行 {report['first_time_ms']}ms，"
                    f"无法判断分组 {report['ambiguous']} 组）→ 重新抓词",
                    flush=True,
                )
            self.load_lyrics(doc, "自动匹配本地库", path)

            # 如果这条缓存有"抓词匹配记录"，把它显示到调试面板/日志，
            # 重启后也能一眼看出歌词来自哪个曲目 id、专辑、时长。
            saved = netease_lyrics.match_info(path)
            if saved:
                self._last_fetch_meta = {
                    **saved,
                    "ok": True,
                    "reason": "本地缓存（上次抓词记录）",
                    "path": path,
                    "request_song": doc.title or song,
                    "request_artist": doc.artist,
                    "at": saved.get("at"),
                    "matched_name": saved.get("matched_name"),
                    "matched_artists": saved.get("matched_artists"),
                    "match_score": saved.get("score"),
                    "match_reasons": saved.get("reasons") or [],
                    "candidate_count": saved.get("candidate_count") or 0,
                    "top_candidates": saved.get("top_candidates") or [],
                    "expected_album": saved.get("expected_album") or "",
                    "expected_duration_ms": saved.get("expected_duration_ms") or 0,
                }
                print(
                    f"[歌词] 本地缓存来源：id={saved.get('song_id')} "
                    f"专辑={saved.get('album') or '—'} "
                    f"时长={saved.get('duration_ms') or 0}ms"
                    f"（记录于 {saved.get('at') or '—'}）",
                    flush=True,
                )

            if report.get("needs_refetch") and self.settings.auto_fetch:
                # 用"正在播放的这首歌"去重抓，不要用缓存文件名里的旧标题
                self._maybe_auto_fetch(song, artist, force=True)
            return True
        except Exception as exc:
            print(f"[歌词] 自动匹配失败：{exc}", flush=True)
            return False

    def show_panel(self):
        # 打包版没有调试面板入口，这里再兜一层，任何调用路径都不会打开
        if not ENABLE_DEBUG_PANEL:
            return
        self.panel.show()
        self.panel.raise_()
        self.panel.activateWindow()
        self.refresh()  # 打开时立刻填一次内容
        # 打开时把报告整段打到控制台：面板里的文字不好复制，日志里能直接看
        print("[面板] 已打开调试面板", flush=True)
        print(self.panel.text(), flush=True)

    def quit(self):
        self.timer.stop()
        # 退出前断开直连（释放调试端口连接）
        if self.prog is not None:
            self.prog.close()
        # 退出前注销全局热键，避免组合键被"幽灵占用"
        self.hotkeys.unregister_all()
        # 再保存一次设置：如果设置窗口还开着，里面的改动可能还没触发关闭保存，
        # 直接托盘退出时不能把这些改动丢掉。
        settings_store.save_settings(self.settings)
        self.tray.hide()
        self.app.quit()

    # ------------------------------------------------------------------
    # 定时刷新
    # ------------------------------------------------------------------
    def refresh(self):
        # 未启动时一次探测都不做（定时器本来也没开，这里是双保险）
        if not self.running:
            return
        self.refresh_count += 1

        ncm_info = self.ncm.poll()
        # 播放/暂停的第一依据是 SMTC（网易云勾选 SMTC 后状态很准）；
        # 没装 pywinrt、会话短暂为空或状态不明时，poll 内部会自动退回峰值检测。
        smtc_info = self.smtc.sample() if self.smtc is not None else None
        audio_info = self.audio.poll(smtc_info.playing if smtc_info is not None else None)

        # ---- 把两个信号合成一句人话 ----
        # 歌词条上不再显示状态/颜色，这里只留托盘提示用的文字
        if ncm_info.found and ncm_info.song:
            if audio_info.playing:
                status_text = "播放中"
            else:
                status_text = "暂停中（识别到歌名，未播放）"
        elif not ncm_info.found:
            status_text = "未找到网易云窗口"
        else:
            status_text = "网易云已打开，但没读到歌名"

        # 歌词条上不再显示状态/歌名，改成托盘提示：鼠标悬停就能看到
        self.tray.setToolTip(
            f"{status_text}\n{ncm_info.song or '—'} — {ncm_info.artist or '—'}"
        )

        # 切歌：秒表归零 + 自动匹配本地歌词
        # attach = 程序这次启动后第一次识别到歌曲（此时多半是"歌已经在播了"）
        # 同名不同歌手（翻唱、不同版本）也要算切歌，否则会一直显示上一首的歌词。
        # 歌手偶尔会先读不到（空字符串），这种情况不当作切歌，避免同一首歌被来回重载。
        artist_changed = (
            bool(ncm_info.artist)
            and bool(self._last_artist)
            and ncm_info.artist != self._last_artist
        )
        if ncm_info.song and (ncm_info.song != self._last_song or artist_changed):
            attach = not self._last_song
            self._last_song = ncm_info.song
            self._last_artist = ncm_info.artist
            self._on_song_changed(
                ncm_info, attach=attach, playing=audio_info.playing)
        elif ncm_info.song == self._last_song and ncm_info.artist:
            # 同一首歌后来补上了歌手信息：记住它，方便下次判断同名不同歌手。
            self._last_artist = ncm_info.artist

        # ---- 只在状态真的变化时打日志，避免刷屏 ----
        if status_text != self.last_status:
            smtc_desc = smtc_info.reason if smtc_info is not None else "未启用"
            print(
                f"[状态] {status_text} | 歌名={ncm_info.song!r} 歌手={ncm_info.artist!r} "
                f"| 播放依据={audio_info.reason or '-'} SMTC={smtc_desc} "
                f"| 标题={ncm_info.title!r}",
                flush=True,
            )
            self.last_status = status_text

        self.last_ncm = ncm_info
        self.last_audio = audio_info

        # 后台抓词的结果在这里取（不能从后台线程直接改界面）
        # 放在 last_ncm 更新之后：判断"还是不是当前这首歌"才准确
        self._drain_fetch_results()

        # ---- 播放同步：出声才走时间，暂停冻结、恢复续走 ----
        # 这里不再做任何"补偿加减"（以前的 shift 补偿会让每次暂停都少算/多算
        # 一小段，反复暂停后歌词越听越偏）。暂停 = 冻结秒表，恢复 = 原位置继续。
        # 本曲偏移只存绝对值，暂停/恢复绝不修改它。
        was_playing = self.clock.playing
        if was_playing and not audio_info.playing:
            # 尽量按 SMTC 报告"状态变成暂停"的时刻冻结，收小检测延迟；
            # SMTC 不可用时 updated_at 是 0，直接冻结在现在。
            frozen_at = None
            if smtc_info is not None and smtc_info.updated_at > 0:
                frozen_at = smtc_info.updated_at
            self.clock.freeze(frozen_at)
        elif not was_playing and audio_info.playing:
            self.clock.resume()
        # 暂停时把超长行的平移也冻结，省电；恢复播放后从原位置接着走
        self.overlay.set_motion_paused(not audio_info.playing)
        # 播放/暂停按钮的图标跟着真实状态走：播放中画 ⏸，暂停画 ▶。
        # 只在这一拍有新结果时刷新（set_play_state 内部会比较，状态没变不重绘）。
        self.overlay.set_play_state(audio_info.playing)
        if was_playing != audio_info.playing:
            # 暂停/恢复的这一刻按当前位置重新摆一次页面：
            # 暂停时可能刚好翻了一行，要退回来；恢复时确保从冻结的位置继续。
            self._sync_to_position(force=True)
            print(
                f"[同步] {'暂停' if not audio_info.playing else '恢复'}"
                f" 秒表={playback_sync.fmt_ms(self.clock.raw_ms)}"
                f" 本曲偏移={self.clock.offset_ms:+.0f}ms"
                f" 整体={self.clock.extra_ms:+.0f}ms"
                f" 生效={playback_sync.fmt_ms(self.clock.position_ms)}"
                f" 峰值={audio_info.peak:.3f} 依据={audio_info.reason or '-'}",
                flush=True,
            )
        # 网易云直连：拿到真实进度就校正秒表（只校正累计时长，
        # 本曲偏移与整体补偿照旧叠加）。没连上 / 读数冻结时这里什么都不做。
        self._apply_progress_anchor(audio_info.playing)
        # 直连断了（客户端关闭/端口失效）→ 自动切手动，托盘图标同步变粉
        self._check_direct_degrade()
        # 跳转结果回来了就弹真实反馈（成功/失败），不提前给"假成功"
        self._drain_seek_result()
        # 连接状态可能刚从"未连接"变"已连接"（或反过来），图标和托盘勾选跟着换
        self._sync_mode_actions()
        self._update_tray_icon()

        if self.sync_enabled:
            self._advance_lyrics()
            self._update_line_progress()
        else:
            # 没有时间轴就不知道该唱到几成，超长行保持静止（不瞎循环平移）
            self.overlay.set_line_progress(None, None)

        if self.panel.isVisible():
            self.panel.set_report(self._build_report(ncm_info, audio_info, status_text))

    def _build_report(self, ncm_info, audio_info, status_text: str) -> str:
        """拼出调试面板的文字内容。字段按"先窗口、再音频、最后结论"排列。"""
        lines = []
        lines.append("========== 覆盖层 ==========")
        hwnd = int(self.overlay.winId())
        style = win_utils.get_ex_style(hwnd)
        lines.append(f"窗口句柄      : 0x{hwnd:X}")
        lines.append(f"扩展样式      : 0x{style:08X}  ({win_utils.describe_ex_style(style)})")
        lines.append(f"运行状态      : {'已启动' if self.running else '未启动（不探测歌曲/音频）'}")
        lines.append(f"锁定桌面歌词  : {'已锁定（完全穿透）' if self.locked else '未锁定（可交互）'}")
        lines.append(f"点击穿透      : {'开' if self.overlay.is_locked() else '关'}")
        geo = self.overlay.geometry()
        lines.append(f"位置/尺寸     : ({geo.x()}, {geo.y()})  {geo.width()}x{geo.height()}")
        lines.append(f"设备像素比 DPR: {self.overlay.devicePixelRatioF():.2f}")
        screen = self.overlay.screen()
        if screen is not None:
            lines.append(
                f"屏幕          : {screen.name()} {screen.size().width()}x{screen.size().height()} "
                f"@ {screen.logicalDotsPerInch():.0f} dpi  缩放{screen.devicePixelRatio():.2f}x"
            )
        lines.append("")

        lines.append("========== 网易云窗口 ==========")
        found_any = False
        for wh in win_utils.enum_windows():
            cls = win_utils.get_class_name(wh)
            if cls not in NCM_RELATED_CLASSES:
                continue
            found_any = True
            title = win_utils.get_window_text(wh)
            vis = win_utils.is_window_visible(wh)
            l, t, r, b = win_utils.get_window_rect(wh)
            lines.append(f"[{cls}]  0x{wh:X}  visible={vis}")
            lines.append(f"    标题: {title!r}")
            lines.append(f"    位置: ({l},{t})-({r},{b})  {r - l}x{b - t}")
        if not found_any:
            lines.append("（没有找到类名匹配的网易云窗口）")
        lines.append("")

        lines.append("========== 标题解析 ==========")
        lines.append(f"被选中窗口    : 0x{ncm_info.hwnd:X}" if ncm_info.found else "被选中窗口    : 无")
        lines.append(f"标题原文      : {ncm_info.title!r}")
        lines.append(f"歌名          : {ncm_info.song!r}")
        lines.append(f"歌手          : {ncm_info.artist!r}")
        lines.append("")

        lines.append("========== 音频会话（CoreAudio） ==========")
        if audio_info.error:
            lines.append(f"错误: {audio_info.error}")
        if audio_info.sessions:
            import audio_session   # 只有面板里真要看会话详情时才导入
        for name, states in sorted(audio_info.sessions.items()):
            lines.append(f"{name:<20} {audio_session.describe_states(states)}")
        lines.append(f"判定          : {'正在出声' if audio_info.playing else '没有出声'}"
                     f"（依据 {audio_info.reason or '-'}，峰值 {audio_info.peak:.3f}）")
        lines.append("说明          : 网易云暂停后会话状态仍可能是 Active，"
                     "所以暂停主要看峰值电平是否归零")
        lines.append("")

        lines.append("========== SMTC（系统媒体会话） ==========")
        if self.smtc is None:
            lines.append("状态          : 未启用（程序「启动」后开始探测）")
        else:
            info = self.smtc.sample()
            lines.append(f"可用          : {'是' if info.available else '否'}")
            if info.error:
                lines.append(f"错误          : {info.error}")
            if info.status >= 0:
                status_name = smtc.STATUS_NAMES.get(info.status, f"未知({info.status})")
                lines.append(f"播放状态      : {status_name}（依据 {info.reason}）")
            else:
                lines.append(f"播放状态      : 无会话（{info.reason}）")
            lines.append(f"会话          : {info.app_id or '—'}")
            lines.append(f"SMTC 歌名     : {info.title or '—'}")
            lines.append(f"SMTC 歌手     : {info.artist or '—'}（不可靠，仅参考）")
            lines.append("说明          : 播放/暂停以 SMTC 为第一依据，"
                         "会话为空或状态不明时退回峰值检测")
        lines.append("")

        lines.append("========== 联网抓词（最近一次） ==========")
        fm = self._last_fetch_meta
        if not fm:
            lines.append("状态          : 还没有抓过词（本地已有歌词，或程序还没启动过）")
        else:
            lines.append(f"状态          : {'成功' if fm.get('ok') else '未取到'}"
                         f"（{fm.get('reason') or '—'}，{fm.get('at') or '—'}）")
            lines.append(f"请求          : 《{fm.get('request_song')}》"
                         f" / {fm.get('request_artist') or '—'}")
            lines.append(f"使用曲目 id   : {fm.get('song_id')}")
            lines.append(f"歌名 / 歌手   : {fm.get('matched_name') or '—'}"
                         f" / {fm.get('matched_artists') or '—'}")
            lines.append(f"专辑 / 时长   : {fm.get('album') or '—'}"
                         f" / {fm.get('duration_ms') or 0}ms")
            lines.append(f"播放列表期望  : 专辑={fm.get('expected_album') or '—'}"
                         f" 时长={fm.get('expected_duration_ms') or 0}ms")
            lines.append(f"匹配分数      : {fm.get('match_score')}"
                         f"（{'/'.join(fm.get('match_reasons') or []) or '—'}）")
            lines.append(f"候选数量      : {fm.get('candidate_count') or 0}")
            top = fm.get("top_candidates") or []
            if top:
                lines.append("候选前三      : " + " / ".join(
                    f"{sid}({album or '—'},{score})" for sid, album, score in top))
            if fm.get("path"):
                lines.append(f"缓存文件      : {os.path.basename(fm['path'])}")
        lines.append("说明          : 同一首歌可能有多个投稿；专辑 + 时长用来选对"
                     "网易云客户端正在播的那一条，避免歌词来自另一个投稿")
        lines.append("")

        lines.append("========== 歌词 ==========")
        if self.doc is None:
            lines.append("未载入歌词（托盘菜单 → 载入 LRC / 粘贴歌词）")
        else:
            lines.append(f"来源          : {self.doc.source or '—'}")
            lines.append(f"标题 / 歌手   : {self.doc.title or '—'} / {self.doc.artist or '—'}")
            lines.append(
                f"行数 / 时间轴 : {len(self.doc.lines)} 行 / "
                f"{'有' if self.doc.has_timing else '无'}（偏移 {self.doc.offset_ms}ms）"
            )
            end = min(self.page_start + LINES_PER_PAGE, len(self.view_lines))
            lines.append(f"显示行数      : {len(self.view_lines)} 行（原始 {len(self.annotated)} 行）")
            lines.append(f"当前分页      : 第 {self.page_start + 1}~{end} 行（每段 {LINES_PER_PAGE} 行）")
            bad = sum(1 for line in self.annotated if line.error)
            translated = sum(1 for line in self.annotated if line.is_translation)
            lines.append(f"注音出错行    : {bad}")
            lines.append(f"中文翻译行    : {translated}")
            if self._lyric_error:
                lines.append(f"最近错误      : {self._lyric_error}")
        lines.append("")

        lines.append("========== 播放同步 ==========")
        lines.append(
            f"同步状态      : "
            f"{'自动（时间轴驱动）' if self.sync_enabled else '关闭（无时间轴，需重新载入带时间的歌词）'}"
        )
        lines.append(f"秒表          : {self.clock.describe()}")
        lines.append(f"估算位置      : {playback_sync.fmt_ms(self.clock.position_ms)}")
        if self.sync_enabled and self.view_timed:
            idx = min(self.page_start, len(self.view_timed) - 1)
            lines.append(
                f"当前行        : 第 {idx + 1}/{len(self.view_timed)} 行"
                f"（行时间 {playback_sync.fmt_ms(self.view_timed[idx][0])}）"
            )
        lines.append(f"换行延迟      : {self.sync_stats.summary()}")
        if self.sync_stats.latencies:
            lines.append(f"最近一次延迟  : {self.sync_stats.latencies[-1]:.0f}ms")
        key = self._song_key()
        if self.offsets.has(key):
            song_offset = self.offsets.get(key)
            lines.append(f"本曲记忆偏移  : {song_offset:+.0f}ms")
            lines.append(f"整体时间补偿  : {self.settings.global_offset_ms:+d}ms"
                         f"（生效值 {song_offset + self.settings.global_offset_ms:+.0f}ms）")
        else:
            lines.append("本曲记忆偏移  : 无（在选句窗选过一句或用 ±0.5s 微调后就会记住）")
            lines.append(f"整体时间补偿  : {self.settings.global_offset_ms:+d}ms")
        lines.append(f"对准记录      : {len(self.offsets.data)} 首（data/offsets.json）")
        lines.append("")

        lines.append("========== 网易云直连 ==========")
        lines.append(f"开关          : {'开' if self.settings.ncm_read_progress else '关'}")
        lines.append(f"连接状态      : {self.progress_status_text()}")
        if self.prog is not None:
            snap = self.prog.sample()
            if snap.ok:
                lines.append(
                    f"客户端读数    : {playback_sync.fmt_ms(snap.position_ms)}"
                    f" / {playback_sync.fmt_ms(snap.duration_ms)}"
                    f"（{'播放中' if snap.playing else '暂停'}）"
                )
                lines.append(
                    f"客户端歌曲    : {snap.title or '—'}"
                    f"（id={snap.song_id or '—'}，"
                    f"{'页面隐藏' if snap.hidden else '页面可见'}）"
                )
                age = time.monotonic() - snap.sampled_at if snap.sampled_at else -1
                stale = time.monotonic() - snap.changed_at if snap.changed_at else -1
                lines.append(
                    f"读数新鲜度    : 上次读数 {age:.1f}s 前"
                    f"，位置 {stale:.1f}s 前变过"
                )
        lines.append(
            f"锚点校正      : 共 {self.clock.anchor_count} 次"
            + (f"，最近一次 {time.monotonic() - self.clock.anchor_at:.1f}s 前"
               if self.clock.anchor_at else "，尚未校正")
        )
        if self._anchor_degraded:
            lines.append(f"降级状态      : {self._anchor_degraded}")
        lines.append("")

        lines.append("========== 更多设置 ==========")
        st = self.settings
        overlay_ratio = TRANSLATION_FONT_RATIO
        lines.append(f"字号倍率      : {st.font_scale:.2f}（正文 {self.overlay._base_px}px / 注音 {self.overlay._ruby_px}px）")
        lines.append(f"歌词置顶      : {'开' if st.always_on_top else '关'}")
        lines.append(f"日文字体      : {st.lyric_font}")
        lines.append(f"中文字体      : {st.translation_font}（字号 {int(overlay_ratio * 100)}%）")
        lines.append(f"播放中颜色    : {st.current_color}")
        lines.append(f"未播放颜色    : {st.next_color}")
        lines.append(f"副行颜色      : {st.translation_color}")
        lines.append(f"注音颜色      : {st.ruby_color}")
        lines.append(f"背景不透明度  : {st.bg_opacity}%（0 = 纯文字）")
        lines.append(f"副行内容      : {self._secondary_label()}")
        lines.append(f"联网抓词      : {'开' if st.auto_fetch else '关'}")
        lines.append(f"可交互状态    : {'锁定（完全穿透，不可右键）' if self.locked else '解锁（可拖动 / 缩放 / 右键改读音）'}")
        g_count, s_songs, s_count = self.pron.counts()
        title, artist = self._song_pair()
        song_map, global_map = self.pron.maps_for(title, artist)
        lines.append(
            f"自定义注音库    : 全局 {g_count} 条 / 分曲 {s_songs} 首共 {s_count} 条"
            f"（本曲 {len(song_map)} 条 + 全局 {len(global_map)} 条生效）"
        )
        r_songs, r_count = self.pron.romaji_count()
        lines.append(f"罗马音手改    : {r_songs} 首共 {r_count} 行（优先于自动转写）")
        lines.append(f"自定义注音库文件 : {PRON_PATH}")
        if self.pron.load_error:
            lines.append(f"自定义注音库读取 : 异常（{self.pron.load_error}），已按空库运行")
        lines.append(f"设置文件      : {settings_store.SETTINGS_PATH}")
        lines.append("")

        lines.append("========== 结论 ==========")
        lines.append(f"显示状态      : {status_text}")
        lines.append(f"启动时间      : {self.started_at}")
        lines.append(f"刷新次数      : {self.refresh_count}（每 {REFRESH_MS} 毫秒一次）")
        lines.append(f"当前时间      : {time.strftime('%H:%M:%S')}")
        return "\n".join(lines)


def _ensure_std_streams():
    """打包成无控制台的 exe 后，print 的输出去向不可靠。

    实测：windowed 版里 sys.stdout 有时是 None，有时是个写不进任何地方的壳，
    只判断 None 会导致 data/run.log 一直是 0 字节，出问题完全没法查。
    所以冻结版直接无视原值，统一重定向到 data/run.log（追加写）；
    源码版有真实控制台，保持原样。
    """
    if not app_paths.IS_FROZEN and sys.stdout is not None and sys.stderr is not None:
        return
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        stream = open(os.path.join(DATA_DIR, "run.log"), "a",
                      encoding="utf-8", buffering=1)
    except Exception:
        return
    sys.stdout = stream
    sys.stderr = stream


def main():
    _ensure_std_streams()
    app = QApplication(sys.argv)
    # 关掉"最后一个窗口关闭就退出"：本程序的主界面是托盘 + 覆盖层
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("NCMFuriganaDesktopLyrics")
    # 程序图标（001）：任务栏、Alt+Tab、窗口标题栏都用它；打包 exe 时也指向这个 ico
    app.setWindowIcon(QIcon(APP_ICON_ICO))

    # 先显示启动画面，再做初始化；初始化完成后由 splash.finish() 安排淡出。
    # 这样慢机器上也能马上看到反馈，不会双击后一段时间没有任何窗口。
    splash_win = splash_module.SplashScreen()
    splash_win.show()
    app.processEvents()
    init_started = time.monotonic()

    try:
        helper = App(app)
    except Exception as exc:
        # 启动失败：先把 splash 关掉，再弹错误框，绝不让它永久停在屏幕上
        import traceback
        traceback.print_exc()
        splash_win.close()
        QMessageBox.critical(
            None, "启动失败",
            f"程序初始化失败，启动画面已关闭。\n\n{exc}\n\n详细信息见控制台日志。",
        )
        return

    init_ms = (time.monotonic() - init_started) * 1000.0
    splash_win.finish()
    print(
        f"[启动] 程序已打开，当前为「未启动」；右键托盘图标 → 启动"
        f"（初始化 {init_ms:.0f}ms，启动画面初始化完成后完整显示 1.2s 再淡出）",
        flush=True,
    )
    # helper 被局部变量引用，防止被垃圾回收（否则托盘和定时器会消失）
    # --autostart：打开后自动点一次「启动」（可做快捷方式，也方便打包后的自动验证）
    if "--autostart" in sys.argv:
        QTimer.singleShot(1500, helper.start_running)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
