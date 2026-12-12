# -*- coding: utf-8 -*-
"""帮助窗口：可滚动、可关闭，文案以工具的实际行为为准。

风格沿用现有对话框：默认字体与配色、白底，不另造一套颜色。
小节标题加粗；带序号的内容用「编号列 + 文本列」的表格排版，
换行时文字与上一行文字左对齐（不会顶到序号下面），正文可选中复制。
"""

from PySide6.QtGui import QFont, QFontMetricsF
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
)

import html as _html

# 两个状态词用托盘图标同款颜色着色
COLOR_MANUAL = "#E97A99"   # 粉色：手动对齐模式
COLOR_DIRECT = "#149BB5"   # 蓝色：直连模式

# (小节标题, 正文块)。正文块三种：
# - ("p", 文本)                  普通段落
# - ("num", "1.", 文本)          带序号的段落（序号与文字分列，换行自动对齐文字）
# - ("sub", 文本)                某个序号下的补充说明（不占序号列，跟着文字缩进）
# 正文严格按用户给的原文录入，不改写。
HELP_SECTIONS = (
    (
        "这个工具的作用",
        (
            ("p", "播放日语歌时，可以替代网易云自带的桌面歌词使用，自动识别日文汉字标注假名读音，"
                  "自动识别存在误差，用户可自行修正读音。可以自选显示中文翻译或者罗马音，"
                  "中文翻译来自网易云歌词文件内，原本没有翻译那就没有。"
                  "片假名可以自选显示平假名或英文注音（有的话）；"
                  "罗马音按平假名处理，自定义读音会按类型跟随这个开关。"),
        ),
    ),
    (
        "开始使用",
        (
            ("num", "1.", "如果网易云里有系统媒体控制（SMTC）相关开关，建议打开。"),
            ("num", "2.", "右键托盘图标 →「启动」，托盘图标变成粉色，桌面歌词才会出现；"
                          "启动前它不识别任何东西。"),
            ("num", "3.", "再点击托盘的「连接并重启网易云」，会打断播放让网易云先关闭再打开，"
                          "托盘图标变成蓝色，连接成功。"
                          "查找不到网易云客户端的话需要在设置里自定义客户端路径。"),
            ("sub", "粉色图标 - 手动对齐模式。该模式不连接网易云，启动后必须手动切一次歌，"
                    "工具才能识别歌名歌词并对轴，而且该模式下拖动播放器进度条后时间轴会乱，"
                    "需要再手动对齐。"),
            ("sub", "蓝色图标 - 直连模式。通过端口启动网易云，实现播放进度和歌词滚动同步。"
                    "连接失败的时候自动切换成手动对齐模式。"),
            ("num", "4.", "本地找不到这首歌的歌词时，会自动上网取一次并存在电脑里，下次直接就能用。"),
        ),
    ),
    (
        "歌词匹配与处理",
        (
            ("num", "1.", "自动匹配可能因同名曲目、翻唱或投稿差异而选取错误的歌词。"
                          "此时可在齿轮菜单选择「联网搜词」（托盘菜单中显示为「手动联网搜词」），"
                          "输入歌名或歌手，并从搜索结果中选择与当前曲目一致的歌词。"
                          "所选歌词保存于本地歌词库，后续优先使用。"),
            ("num", "2.", "当前歌词文件不正确时，可在齿轮菜单选择「删除当前歌词」。"
                          "删除后可重新执行联网搜词、载入 LRC 文件或粘贴歌词。"),
        ),
    ),
    (
        "调整菜单栏",
        (
            ("num", "1.", "鼠标移到歌词上会浮出一排按钮：音符（选句）/播放 / −0.5s / 复位 / "
                          "+0.5s / 设置 / 锁定 / 关闭。"),
            ("num", "2.", "锁定后鼠标能穿过去点后面的窗口和播放器；把鼠标移到歌词条上会浮出一枚"
                          "开锁按钮，点它即可解锁，单击托盘图标也可以解锁；"
                          "关闭只是把歌词条藏起来，程序还在托盘里。"),
            ("num", "3.", "设置里可以调整置顶、切换单双行、副行内容（译文/罗马音）、"
                          "片假名注解（无/平假名/英文）、"
                          "文字方向、对齐方式、更多设置（字体、字号，字色等）。"),
            ("num", "4.", "解锁时可以直接拖动歌词条换位置，拖四角可以改大小。"),
            ("num", "5.", "直连模式下点音符，可以在选歌词后跳转播放。"),
        ),
    ),
    (
        "时间轴不对的情况",
        (
            ("num", "1.", "误差不大的时候可以通过调整菜单栏的 −0.5s / +0.5s 微调，"
                          "按住不放可以小幅连续调；点「复位」，把这首歌之前的手动调整清掉。"
                          "会提示总共调整了多少时间。"),
            ("num", "2.", "手动对齐模式下有时候会出现时间轴差很多的情况，"
                          "可以点击音符手动选择听到的歌词对齐到当前播放进度，有误差再微调。"),
            ("num", "3.", "手动对齐模式下切一下歌通常就能正常对轴，"
                          "要是失败了可以先点一次复位再切歌。"),
            ("num", "4.", "如果发现所有歌都有相同的误差，可以通过<更多设置>里的整体时间补偿来调整。"),
        ),
    ),
    (
        "纠正读音",
        (
            ("num", "1.", "发现注音有错误，解锁后右键歌词里的词可以改读音，可选"
                          "仅当前字词、仅本曲或全局；"
                          "同一个词在一首歌里读法不同时，用「仅当前字词」最合适。"
                          "右键罗马音那行可以整行改写。"),
            ("num", "2.", "片假名、英文、数字、标点、特殊符号都支持手动增加读音注解。"
                          "改片假名时可以在窗口里选类型：平假名 / 英文；"
                          "罗马音选平假名，只有对应的标注模式才会显示它。"),
            ("num", "3.", "改完马上生效，重启不失效，支持导出导入备份。"),
        ),
    ),
)


def _colored(text: str) -> str:
    """HTML 转义后，把「粉色」「蓝色」染成对应托盘图标的颜色。"""
    safe = _html.escape(text)
    safe = safe.replace(
        "粉色", f'<span style="color:{COLOR_MANUAL};">粉色</span>')
    safe = safe.replace(
        "蓝色", f'<span style="color:{COLOR_DIRECT};">蓝色</span>')
    return safe


def _number_column_width(labels) -> int:
    """序号列宽 = 最宽序号的实际像素宽 + 4px 小间距。

    不能写死 24px：序号本身只有「1.」这么窄，写死会多出一大块空白
    （用户反馈"序号和文字之间空得太开"）。用当前界面字体实测宽度，
    换字号/DPI 也能跟着变，文字列的悬挂对齐仍然成立。
    """
    app = QApplication.instance()
    font = app.font() if app is not None else QFont()
    metrics = QFontMetricsF(font)
    widest = max(metrics.horizontalAdvance(label) for label in labels)
    return max(10, int(widest + 0.999) + 4)


def _numbered_table(rows) -> str:
    """带序号的段落排成两列表格，保证换行文字与上一行文字左对齐。

    用表格而不是 text-indent：不同字号/DPI 下序号的宽度会变，
    负缩进需要写死数值，容易对不齐；表格的文本列天然就是对齐的。
    """
    labels = [number for number, _ in rows if number]
    width = _number_column_width(labels) if labels else 10
    parts = ['<table border="0" cellspacing="0" cellpadding="0" width="100%">']
    for number, text in rows:
        parts.append(
            "<tr>"
            f'<td valign="top" width="{width}">{_html.escape(number)}</td>'
            '<td valign="top">'
            f'<p style="margin:0 0 6px 0;">{_colored(text)}</p>'
            "</td>"
            "</tr>"
        )
    parts.append("</table>")
    return "".join(parts)


def _build_html() -> str:
    """把文案拼成 HTML：小节标题加粗，正文逐字显示、原文内容不改写。

    注意：正文里有 `<更多设置>` 这种尖括号文字，必须先做 HTML 转义，
    否则 QTextBrowser 会把它当成未知标签吞掉，屏幕上就少一段。
    """
    parts = ["<h2><b>使用帮助</b></h2>"]
    for heading, blocks in HELP_SECTIONS:
        parts.append(f"<h3><b>{_html.escape(heading)}</b></h3>")
        i = 0
        while i < len(blocks):
            kind = blocks[i][0]
            if kind == "p":
                parts.append(f'<p style="margin:4px 0 0 0;">{_colored(blocks[i][1])}</p>')
                i += 1
                continue
            # 连续的 num/sub 放进同一张表：序号列留空就是补充说明
            rows = []
            while i < len(blocks) and blocks[i][0] in ("num", "sub"):
                if blocks[i][0] == "num":
                    rows.append((blocks[i][1], blocks[i][2]))
                else:
                    rows.append(("", blocks[i][1]))
                i += 1
            parts.append(_numbered_table(rows))
    # 最后放项目地址；用链接形式，点一下就能在浏览器里打开。
    parts.append(
        '<p style="margin:16px 0 0 0;">GitHub 项目地址：'
        '<a href="https://github.com/rouyoko-dot/NCM-Hurigana-Lyrics">'
        'https://github.com/rouyoko-dot/NCM-Hurigana-Lyrics</a></p>')
    return "".join(parts)


class HelpDialog(QDialog):
    """使用帮助：内容超长时可滚动，Esc 或「关闭」都能退出。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("使用帮助")
        self.resize(680, 620)
        self.setMinimumSize(520, 420)

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 10)
        root.setSpacing(8)

        self.browser = QTextBrowser(self)
        self.browser.setFrameShape(QFrame.Shape.NoFrame)
        # 允许点击帮助末尾的 GitHub 链接，用系统默认浏览器打开
        self.browser.setOpenExternalLinks(True)
        # 文档内边距，避免文字贴着窗口边缘
        self.browser.document().setDocumentMargin(12)
        self.browser.setHtml(_build_html())
        root.addWidget(self.browser, 1)

        button_row = QHBoxLayout()
        button_row.addStretch(1)
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self.close)
        button_row.addWidget(close_btn)
        root.addLayout(button_row)

        # Esc 关闭是 QDialog 的默认行为，这里不用额外处理。
        self._close_btn = close_btn
