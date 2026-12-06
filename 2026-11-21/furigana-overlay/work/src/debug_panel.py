# -*- coding: utf-8 -*-
"""
调试面板：一个普通的 Windows 窗口，把内部探测到的状态用文字列出来。

为什么需要它：
覆盖层是透明的，出问题时"看不见"到底哪一步没成功。
有了这个面板，用户能自己先看一眼是"没找到网易云窗口"、"读不到歌名"还是"音频会话没检测到"，
再把这段文字发给开发者，比截一张空屏幕有用得多。
"""

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QPlainTextEdit, QPushButton, QVBoxLayout, QWidget


class DebugPanel(QWidget):
    """只读的文本面板，内容由外部定时刷新。"""

    def __init__(self):
        super().__init__()
        self.setWindowTitle("调试面板 - 网易云振假名桌面歌词")
        self.resize(820, 720)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)

        self._text = QPlainTextEdit()
        self._text.setReadOnly(True)              # 只读，防止用户误改
        self._text.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)  # 不换行，保持对齐
        # 等宽中文字体：报告里同时有中文和日文歌词。
        # 为什么不用 Consolas：Consolas 没有中日文字形，Qt 会加载整套回退字体，
        # 实测一打开面板就多占约 150MB；新宋体自带假名/汉字，只多几 MB，
        # 而且中文正好是英文的两倍宽，对齐效果和等宽字体一样。
        self._text.setFont(QFont("NSimSun", 10))
        self._text.setStyleSheet(
            "QPlainTextEdit { background:#1e1e1e; color:#dcdcdc; border:none; }"
        )
        layout.addWidget(self._text, 3)

        # ---- 13 条样例校验入口 ----
        # 放在面板里而不是只做命令行脚本，是为了让不熟悉命令行的用户也能一键验证。
        self._btn_check = QPushButton("运行 13 条样例校验")
        self._btn_check.clicked.connect(self._run_sample_check)
        layout.addWidget(self._btn_check)

        self._check_out = QPlainTextEdit()
        self._check_out.setReadOnly(True)
        self._check_out.setFont(QFont("NSimSun", 10))
        self._check_out.setStyleSheet(
            "QPlainTextEdit { background:#141414; color:#b8e0b8; border:none; }"
        )
        self._check_out.setPlaceholderText("点上面的按钮，这里会显示每条样例的通过情况")
        layout.addWidget(self._check_out, 2)

    def _run_sample_check(self):
        """调用 samples 模块跑 13 条样例，把结果写在下方的框里。"""
        # 延迟导入：这儿的按钮不是每次都用，避免启动时就加载一堆东西
        from samples import format_report, run_all
        self._check_out.setPlainText(format_report(run_all()))

    def set_report(self, text: str):
        """整段替换内容。"""
        # 记录滚动位置，刷新时不跳回顶部，方便用户边看边操作
        bar = self._text.verticalScrollBar()
        pos = bar.value()
        self._text.setPlainText(text)
        bar.setValue(pos)

    def text(self) -> str:
        """返回当前面板里的完整文字（用于打日志/复制）。"""
        return self._text.toPlainText()

    def keyPressEvent(self, event):
        # 按 Esc 关闭面板（不退出程序）
        if event.key() == Qt.Key.Key_Escape:
            self.hide()
            return
        super().keyPressEvent(event)
