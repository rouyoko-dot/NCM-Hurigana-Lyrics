# -*- coding: utf-8 -*-
"""启动画面（splash）：双击程序后先出现的居中浅色卡片。

设计稿要点（用户确认，文案一字不改）：
- 浅色（近白/浅灰）底、深藏青文字、无彩色装饰；
- 圆角卡片 + 极轻阴影，左侧一个线性"音符 + 云朵"图标；
- 文字左对齐聚成一块：中文主标题最大，英文副标题约 55~60%，
  制作人/版本/版权三行更小、字重更轻；
- 宽高比约 2.6:1，这里取 660×250；
- 初始化完成后再完整显示至少 1.2 秒，然后 260ms 淡出。

所有文案集中在下面的常量里，日后改名字/年份/版本只改这里。
"""

import os
import time

from PySide6.QtCore import QRectF, QTimer, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QWidget

import app_paths
from version import __version__

# 图标资源：用户提供的原图去背景后放在 assets/ 下（打包版在 _internal/assets）
ICON_PATH = os.path.join(app_paths.ASSETS_DIR, "app_icon.png")

# ---- 文案（集中一处，一字不改）----
APP_TITLE_CN = "网易云振假名桌面歌词"
APP_TITLE_EN = "NCM Furigana Desktop Lyrics"
APP_PRODUCER = "制作人（Producer）：by 好呆呆"
APP_VERSION = f"版本（Version）：v{__version__}"
APP_COPYRIGHT = "© 2026 好呆呆. 保留所有权利."

# 五行文字的排版模板：(字体档位 0=主标题 / 1=副标题 / 2=小字, 顶部 y, 行高)
# 文案顺序与下面 _TEXT_TEXTS 一一对应；字号与行位置都沿用原设计稿，没有改
_TEXT_ROWS = (
    (0, 52, 40),
    (1, 94, 26),
    (2, 136, 20),
    (2, 157, 20),
    (2, 178, 20),
)
_TEXT_TEXTS = (APP_TITLE_CN, APP_TITLE_EN, APP_PRODUCER, APP_VERSION, APP_COPYRIGHT)

# 显示与淡出时长（毫秒）
SPLASH_MIN_MS = 1200
SPLASH_FADE_MS = 260
SPLASH_TICK_MS = 30

# 窗口尺寸（逻辑像素）：约 2.64:1；125% 缩放下由 Qt 按设备像素渲染
SPLASH_W = 660
SPLASH_H = 250

# 配色（深藏青 + 近白）
COLOR_CARD = QColor("#F7F8FA")
COLOR_CARD_EDGE = QColor("#E2E6EE")
COLOR_TITLE = QColor("#1B2740")
COLOR_SUBTITLE = QColor("#33415C")
COLOR_SMALL = QColor("#55617A")


class SplashScreen(QWidget):
    """启动画面窗口。

    用法：
        splash = SplashScreen()
        splash.show()          # 先显示
        ... 初始化 ...
        splash.finish()        # 初始化完成 → 到最短时长后淡出
    """

    def __init__(self, about: bool = False):
        # about=True：给「关于」用的常驻版本，需要接收鼠标/键盘事件，
        # 所以不能加 WindowDoesNotAcceptFocus，也不能"显示但不激活"。
        flags = (
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool                  # 不进任务栏 / Alt+Tab
        )
        if not about:
            flags |= Qt.WindowType.WindowDoesNotAcceptFocus
        super().__init__(None, flags)
        self._about_mode = bool(about)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        if not about:
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFixedSize(SPLASH_W, SPLASH_H)
        self.setWindowTitle(APP_TITLE_CN)
        if about:
            # 关于画面：点击任意位置或按 Esc 关闭，光标提示可点
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self._alpha = 1.0          # 整体透明度（卡片和文字一起淡出）
        self._shown_at = time.monotonic()
        self._fade_at = None       # None = 还在等初始化完成
        self._closed_at = None
        self._timer = QTimer(self)
        self._timer.setInterval(SPLASH_TICK_MS)
        self._timer.timeout.connect(self._tick)

        # 图标只加载一次；125% 缩放下由 QPainter 平滑缩放绘制
        self._icon_pixmap = QPixmap(ICON_PATH)

        self._center_on_screen()

    def _center_on_screen(self):
        screen = QApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        self.move(
            geo.x() + (geo.width() - self.width()) // 2,
            geo.y() + (geo.height() - self.height()) // 2,
        )

    def showEvent(self, event):
        self._shown_at = time.monotonic()
        # 关于画面是常驻的：不启动自动淡出计时器
        if not self._about_mode and not self._timer.isActive():
            self._timer.start()
        super().showEvent(event)

    def finish(self):
        """初始化完成：再完整显示 1.2 秒，然后开始淡出。

        为什么以"现在"为基准、而不是从 show() 起算：
        show() 之后的首次事件处理在某些机器上可能耗时较长（实测约 1.2 秒），
        等 finish() 执行时按 show() 算已经"超时"，画面刚出现就开始淡出，
        看起来就是一闪而过。改成从 finish() 起算，用户至少能完整看清 1.2 秒。
        关于画面是常驻的，这里直接忽略。
        """
        if self._about_mode:
            return
        self._fade_at = time.monotonic() + SPLASH_MIN_MS / 1000.0
        if not self._timer.isActive():
            self._timer.start()

    def show_about(self):
        """托盘「关于」：常驻显示，直到用户点击画面或按 Esc。

        不会自动消失；重复点「关于」只把它提到最前，不叠出第二个窗口。
        """
        self._about_mode = True
        self._alpha = 1.0
        self._fade_at = None
        self._closed_at = None
        self._timer.stop()
        if not self.isVisible():
            self._center_on_screen()
            self.show()
        self.raise_()
        # 拿到焦点才能收到 Esc；点击关闭由 mousePressEvent 处理
        self.activateWindow()
        self.setFocus()
        self.update()

    def mousePressEvent(self, event):
        """关于画面：点画面任意位置就关闭。"""
        if self._about_mode:
            self.close()
            event.accept()
            return
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        """关于画面：Esc 关闭。"""
        if self._about_mode and event.key() == Qt.Key.Key_Escape:
            self.close()
            event.accept()
            return
        super().keyPressEvent(event)

    def _tick(self):
        # 关于画面没有自动淡出，计时器理论上不会跑；这里再兜一层
        if self._about_mode:
            return
        now = time.monotonic()
        if self._fade_at is not None and now >= self._fade_at:
            self._alpha -= SPLASH_TICK_MS / float(SPLASH_FADE_MS)
            if self._alpha <= 0.0:
                self._alpha = 0.0
                self._timer.stop()
                self.close()
                return
        self.update()

    def closeEvent(self, event):
        if self._closed_at is None:
            self._closed_at = time.monotonic()
        self._timer.stop()
        super().closeEvent(event)

    def visible_duration_ms(self) -> float:
        """从显示到关闭的实际时长（测试/日志用）。"""
        end = self._closed_at if self._closed_at is not None else time.monotonic()
        return (end - self._shown_at) * 1000.0

    # ------------------------------------------------------------------
    # 绘制
    # ------------------------------------------------------------------
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        a = self._alpha
        card = QRectF(self.rect()).adjusted(7, 6, -7, -7)

        # 极轻阴影：几层半透明圆角，越外越淡；不花哨、不做渐变
        for i in range(5, 0, -1):
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(30, 40, 62, int((3 + (5 - i) * 2) * a)))
            painter.drawRoundedRect(card.adjusted(-i, -i + 1, i, i), 18 + i, 18 + i)

        # 卡片本体
        painter.setBrush(self._with_alpha(COLOR_CARD, a))
        painter.drawRoundedRect(card, 18, 18)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(self._with_alpha(COLOR_CARD_EDGE, a), 1))
        painter.drawRoundedRect(card, 18, 18)

        # 图标 + 文字块作为一个整体，在卡片内水平、垂直都居中。
        # 文字块宽度按最长一行实测，不用固定宽度，这样左右留白才相等；
        # 文字块内部仍然全部左对齐（同一个起始 x）。
        title_font, sub_font, small_font = self._make_fonts()
        text_w = self._text_block_width(title_font, sub_font, small_font)
        icon_h = 96.0
        if not self._icon_pixmap.isNull():
            icon_w = icon_h * self._icon_pixmap.width() / max(1, self._icon_pixmap.height())
        else:
            icon_w = 96.0
        gap = 26.0
        group_w = icon_w + gap + text_w
        group_x = card.left() + (card.width() - group_w) / 2.0
        # 垂直方向以卡片（而不是整个窗口）的中心为准，上下留白才一致
        icon_box = QRectF(group_x, card.center().y() - icon_h / 2.0, icon_w, icon_h)
        if not self._icon_pixmap.isNull():
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            painter.drawPixmap(
                icon_box,
                self._icon_pixmap,
                QRectF(self._icon_pixmap.rect()),
            )
        x = icon_box.right() + gap
        # 再看字形墨迹：字体的上留白比下留白多，直接按排版框居中会"看着偏下"，
        # 所以按五行文字的实际字形范围把整块文字上下微调，让视觉中心对齐卡片中心。
        text_width = text_w + 2
        dy = card.center().y() - self._text_ink_center_y((title_font, sub_font, small_font))
        self._draw_text(painter, x, text_width, dy, a, title_font, sub_font, small_font)
        painter.end()

    def _make_fonts(self):
        """三档字体（主标题 / 英文副标题 / 小字），测量与绘制共用。

        每档只指定一个字体族：Qt 的字体族列表一旦超过 1 个，会额外加载
        整套回退字体（实测 +140MB）；Qt6 对缺失字形会自动逐字回退。
        """
        title_font = QFont()
        title_font.setFamilies(["Microsoft YaHei UI"])
        title_font.setPixelSize(27)
        title_font.setWeight(QFont.Weight.DemiBold)

        sub_font = QFont()
        sub_font.setFamilies(["Segoe UI"])
        sub_font.setPixelSize(16)
        sub_font.setWeight(QFont.Weight.Normal)

        small_font = QFont()
        small_font.setFamilies(["Microsoft YaHei UI"])
        small_font.setPixelSize(12)
        small_font.setWeight(QFont.Weight.Normal)
        return title_font, sub_font, small_font

    def _text_block_width(self, title_font, sub_font, small_font) -> float:
        """文字块的视觉宽度 = 五行里最长的一行。"""
        fonts = (title_font, sub_font, small_font)
        return float(max(
            QFontMetrics(fonts[slot]).horizontalAdvance(text)
            for (slot, _, _), text in zip(_TEXT_ROWS, _TEXT_TEXTS)
        ))

    def _with_alpha(self, color: QColor, alpha: float) -> QColor:
        c = QColor(color)
        c.setAlpha(int(c.alpha() * alpha))
        return c

    def _text_ink_center_y(self, fonts) -> float:
        """按五行文字的实际字形范围算视觉中心（不含字体上下的空白）。

        boundRect 量的是"排版框"，中文字形的墨迹其实略偏下，
        所以这里用 tightBoundingRect（真正的笔画范围）来算。
        """
        ink_top = ink_bottom = None
        for (slot, row_top, row_h), text in zip(_TEXT_ROWS, _TEXT_TEXTS):
            fm = QFontMetrics(fonts[slot])
            # 与 drawText 的 AlignVCenter 一致：整行先垂直居中，再按基线放字
            baseline = row_top + (row_h - fm.height()) / 2.0 + fm.ascent()
            tight = fm.tightBoundingRect(text)
            top = baseline + tight.top()
            bottom = baseline + tight.bottom()
            ink_top = top if ink_top is None else min(ink_top, top)
            ink_bottom = bottom if ink_bottom is None else max(ink_bottom, bottom)
        return (ink_top + ink_bottom) / 2.0

    def _draw_text(self, painter: QPainter, x: float, width: float, dy: float, a: float,
                   title_font: QFont, sub_font: QFont, small_font: QFont):
        """五行文字全部左对齐：起点 x 相同，只是字号和上下位置不同。

        dy 是"按字形墨迹居中"算出来的整体微调量，五行一起位移，
        相互之间的缩进与行距都不变。
        """
        fonts = (title_font, sub_font, small_font)
        colors = (COLOR_TITLE, COLOR_SUBTITLE, COLOR_SMALL)
        for (slot, row_top, row_h), text in zip(_TEXT_ROWS, _TEXT_TEXTS):
            painter.setFont(fonts[slot])
            painter.setPen(self._with_alpha(colors[slot], a))
            painter.drawText(
                QRectF(x, row_top + dy, width, row_h),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                text,
            )

