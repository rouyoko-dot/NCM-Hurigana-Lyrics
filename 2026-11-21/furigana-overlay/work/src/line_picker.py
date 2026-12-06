# -*- coding: utf-8 -*-
"""
「跳到这一句」的歌词行选择弹窗。

用法（由 main.py 调用）：
    popup = LinePickerPopup(lines, current, settings, anchor_rect)
    popup.line_selected.connect(...)
    popup.show()

两种入口共用同一套"小窗"尺寸：
- 右键 ♪：贴着音符打开，只露约 9 行，快速找到并点选当前句；
- 托盘「跳到某一句…」：贴着歌词条顶部打开，同样约 9 行。

共同行为：
- 列表包含全部歌词行（可滚动），打开时自动滚到当前行（当前行居中）；
- 鼠标滚轮上下滚动，右侧有可见、可拖动的滚动条；
- 点击任意一行即对准到该行，并在歌词条里显示成功提示；
- 选完/点别处自动关闭（Qt Popup），不需要用户找"关闭"按钮；
- 字号比旧版小约 1/4，字体沿用歌词条设置里的日文字体；
- 时间戳更小、颜色更浅，不抢歌词；
- 弹窗高度固定约 9 行，不会跑出屏幕；
- 优先放在 ♪ 左侧，放不下翻到右侧。

性能做法：只绘制"当前可见的那十几行"，100 行以上打开和滚动都不会卡。
"""

from PySide6.QtCore import QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QApplication, QFrame, QScrollArea, QWidget


def fmt_line_time(ms) -> str:
    """毫秒 → mm:ss.xx（弹窗里用两位小数就够看清了）。"""
    if ms is None:
        ms = 0
    ms = max(0, float(ms))
    total = ms / 1000.0
    minutes = int(total // 60)
    seconds = total - minutes * 60
    return f"{minutes:02d}:{seconds:05.2f}"


# 滚动条样式：深色底上给一条浅色细条，看得见也拖得动
SCROLL_QSS = """
QScrollArea { background: rgb(14, 16, 21); border: none; }
QScrollBar:vertical {
    background: rgba(255, 255, 255, 24);
    width: 9px;
    margin: 2px;
    border-radius: 4px;
}
QScrollBar::handle:vertical {
    background: rgba(255, 255, 255, 150);
    min-height: 30px;
    border-radius: 4px;
}
QScrollBar::handle:vertical:hover { background: rgba(255, 255, 255, 200); }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
"""


class LineRows(QWidget):
    """所有歌词行画在一块大画布上，交给 QScrollArea 滚动。

    只绘制可见区域，所以行数再多也不影响滚动流畅度。
    """

    clicked = Signal(int)      # 点了第几行（全量列表里的下标）

    def __init__(self, lines, current, settings, px, parent=None):
        super().__init__(parent)
        self._lines = lines            # [(时间毫秒, 原文), ...]
        self._current = current
        self._settings = settings
        self._px = px
        # 行高跟字号走；比旧版（约 1.85 倍）紧凑一点，靠滚动看更多行
        self._row_h = max(22, int(px * 1.9))
        self._time_px = max(10, int(px * 0.66))
        self._pad_x = max(8, int(px * 0.55))
        self._gap = max(6, int(px * 0.5))
        self._hover = -1

        self._font = self._make_font(px, bold=False)
        self._bold = self._make_font(px, bold=True)
        self._time_font = self._make_font(self._time_px, bold=False)
        self._fm = QFontMetricsF(self._font)
        self._fm_bold = QFontMetricsF(self._bold)
        self._fm_time = QFontMetricsF(self._time_font)
        self._time_w = int(self._fm_time.horizontalAdvance("00:00.00") + px * 0.4)

        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAutoFillBackground(False)
        # 高度固定 = 全部行数 × 行高，QScrollArea 才会出现滚动条
        self.setFixedHeight(self._row_h * max(1, len(lines)))

    # ------------------------------------------------------------------
    # 字体与尺寸
    # ------------------------------------------------------------------
    def _make_font(self, px: int, bold: bool) -> QFont:
        """歌词条用的是哪个日文字体，这里就用哪个。

        不再追加日文兜底族：字体族列表超过 1 个会让 Qt 额外加载整套回退字体
        （实测 +140MB），Qt6 对缺失字形会自动逐字回退。
        """
        font = QFont()
        font.setFamilies([self._settings.lyric_font])
        font.setPixelSize(max(8, px))
        font.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
        return font

    def row_height(self) -> int:
        return self._row_h

    def content_width(self) -> int:
        """列表内容想要多宽（不含滚动条和弹窗外边距）。"""
        longest = 0.0
        for _time_ms, text in self._lines:
            longest = max(longest, self._fm.horizontalAdvance(text))
        return int(self._pad_x * 2 + self._time_w + self._gap + longest)

    # ------------------------------------------------------------------
    # 绘制（只画可见范围）
    # ------------------------------------------------------------------
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        clip = event.rect()
        # 自己铺底板：滚动视口在 Qt 里可能被当成"不透明"，父窗口的底色会被跳过，
        # 所以列表底色必须由这块画布自己画，避免透出下面的窗口。
        painter.fillRect(clip, QColor(14, 16, 21))
        first = max(0, clip.top() // self._row_h - 1)
        last = min(len(self._lines) - 1, clip.bottom() // self._row_h + 1)

        accent = QColor(self._settings.current_color)
        normal = QColor(self._settings.next_color)
        muted = QColor(136, 146, 162)       # 时间戳：故意压暗

        text_w = max(10, self.width() - self._pad_x * 2 - self._time_w - self._gap)

        for index in range(first, last + 1):
            top = index * self._row_h
            rect = QRectF(self._pad_x * 0.5, top + 1,
                          self.width() - self._pad_x, self._row_h - 2)
            is_current = index == self._current
            is_hover = index == self._hover

            if is_current or is_hover:
                fill = QColor(accent)
                fill.setAlpha(56 if is_current else 26)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(fill)
                painter.drawRoundedRect(rect, self._px * 0.35, self._px * 0.35)
                if is_current:
                    painter.fillRect(
                        QRectF(rect.left(), rect.top() + 2,
                               max(2.0, self._px * 0.16), rect.height() - 4),
                        accent,
                    )

            time_ms, text = self._lines[index]
            time_rect = QRectF(self._pad_x, top, self._time_w, self._row_h)
            painter.setFont(self._time_font)
            painter.setPen(accent if is_current else muted)
            painter.drawText(
                time_rect,
                int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                fmt_line_time(time_ms),
            )

            # 原文：播放中加粗 + 播放中颜色；其余用未播放色
            painter.setFont(self._bold if is_current else self._font)
            painter.setPen(accent if is_current
                           else (QColor(255, 255, 255) if is_hover else normal))
            metrics = self._fm_bold if is_current else self._fm
            shown = metrics.elidedText(text, Qt.TextElideMode.ElideRight, text_w)
            painter.drawText(
                QRectF(time_rect.right() + self._gap, top, text_w, self._row_h),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                shown,
            )

        painter.end()

    # ------------------------------------------------------------------
    # 鼠标
    # ------------------------------------------------------------------
    def _row_at(self, y: float) -> int:
        if not self._lines:
            return -1
        index = int(y // self._row_h)
        return max(0, min(index, len(self._lines) - 1))

    def mouseMoveEvent(self, event):
        index = self._row_at(event.position().y())
        if index != self._hover:
            self._hover = index
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        if self._hover != -1:
            self._hover = -1
            self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            index = self._row_at(event.position().y())
            if index >= 0:
                self.clicked.emit(index)
                event.accept()
                return
        super().mouseReleaseEvent(event)


class LinePickerPopup(QWidget):
    """歌词行选择弹窗：全量列表 + 滚动条。"""

    # 用户点了某一行：参数是该行在"原文行列表"里的下标
    line_selected = Signal(int)

    def __init__(self, lines, current, settings, anchor_rect: QRect):
        super().__init__(None, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        self._lines = list(lines)
        self._current = max(0, min(int(current), max(0, len(self._lines) - 1)))
        self._settings = settings

        screen = QApplication.screenAt(anchor_rect.center()) or QApplication.primaryScreen()
        geo = screen.availableGeometry()
        self._scale = max(1.0, min(2.0, geo.width() / 1920.0))

        # 字号缩到旧版约 3/4（旧版 20×缩放，这里 15×缩放），跟用户字号倍率联动
        px = int(max(13, 15 * self._scale * min(1.25, settings.font_scale)))
        self._px = px
        self._pad = max(8, int(px * 0.8))

        self._rows = LineRows(self._lines, self._current, settings, px, self)
        self._rows.clicked.connect(self._on_row_clicked)

        self._scroll = QScrollArea(self)
        self._scroll.setWidget(self._rows)
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._scroll.setStyleSheet(SCROLL_QSS)
        self._scroll.viewport().setAutoFillBackground(False)
        self._scroll.verticalScrollBar().setSingleStep(max(8, self._rows.row_height() // 3))

        # ---- 尺寸：宽度按最长一行，高度最多屏高 80% ----
        max_w = int(geo.width() * 0.46)
        min_w = int(min(340 * self._scale, max_w))
        need_w = self._rows.content_width() + self._pad * 2 + 14   # 14 = 滚动条宽度余量
        width = max(min_w, min(need_w, max_w))

        content_h = self._rows.row_height() * len(self._lines) + self._pad * 2
        # 统一的小窗高度：约 9 行；超出的行靠滚轮/滚动条查看。
        # 这样右键 ♪ 的浮窗和之前点 ♪ 的精简版一样小，不再出现两套尺寸。
        max_h = self._rows.row_height() * 9 + self._pad * 2
        max_h = min(max_h, int(geo.height() * 0.80))
        height = max(self._rows.row_height() * 3 + self._pad * 2,
                     min(content_h, max_h))
        self.resize(width, height)

        self._scroll.setGeometry(self._pad, self._pad,
                                 width - self._pad * 2, height - self._pad * 2)
        self._place(anchor_rect, geo)

    # ------------------------------------------------------------------
    # 定位：优先放在 ♪ 左侧，放不下翻到右侧
    # ------------------------------------------------------------------
    def _place(self, anchor: QRect, geo):
        gap = int(10 * self._scale)
        w, h = self.width(), self.height()
        x = anchor.left() - gap - w
        side = "左侧"
        if x < geo.left():
            x = anchor.right() + gap
            side = "右侧"
        x = max(geo.left(), min(x, geo.right() - w))
        y = int(anchor.center().y() - h / 2)
        y = max(geo.top(), min(y, geo.bottom() - h))
        self.move(x, y)
        self._side = side

    def side(self) -> str:
        """弹窗最后落在了 ♪ 的哪一侧（日志用）。"""
        return getattr(self, "_side", "")

    def total_rows(self) -> int:
        return len(self._lines)

    def visible_rows(self) -> int:
        """当前视口里能完整看到几行（日志用）。"""
        return max(1, self._scroll.viewport().height() // self._rows.row_height())

    # ------------------------------------------------------------------
    # 打开后自动滚到当前行
    # ------------------------------------------------------------------
    def showEvent(self, event):
        super().showEvent(event)
        # 等布局完成再滚，否则 viewport 高度还是 0
        QTimer.singleShot(0, self._center_on_current)

    def _center_on_current(self):
        row_h = self._rows.row_height()
        bar = self._scroll.verticalScrollBar()
        view_h = self._scroll.viewport().height()
        target = self._current * row_h - view_h // 2 + row_h // 2
        bar.setValue(max(bar.minimum(), min(target, bar.maximum())))

    def _on_row_clicked(self, index: int):
        self.line_selected.emit(index)
        self.close()

    # ------------------------------------------------------------------
    # 绘制底板（子控件自己透明，只画文字和滚动条）
    # ------------------------------------------------------------------
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        radius = self._px * 0.7
        path = QPainterPath()
        path.addRoundedRect(QRectF(0.5, 0.5, self.width() - 1, self.height() - 1),
                            radius, radius)
        painter.fillPath(path, QColor(14, 16, 21, 249))
        painter.setPen(QPen(QColor(255, 255, 255, 36), 1))
        painter.drawPath(path)
        painter.end()
