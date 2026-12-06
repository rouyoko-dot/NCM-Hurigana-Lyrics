# -*- coding: utf-8 -*-
"""
「修改读音」小窗口：预填当前读音，让用户改，并选择作用范围。

为什么单独做一个小窗口而不是用 QInputDialog：
- 需要同时收集"新读音"和"作用范围（仅本曲 / 全局）"两个值；
- 需要把"原文、当前读音"摆在最上面，用户能确认自己改的是哪个词；
- QInputDialog 只能收一个文本，无法满足这两点。
"""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

import pronunciation


# 五十音图（平假名）。片假名由这些字符整体后移 0x60 得到，长音符「ー」不变。
KANA_ROWS = [
    list("あいうえおかきくけこ"),
    list("さしすせそたちつてと"),
    list("なにぬねのはひふへほ"),
    list("まみむめもやゆよらり"),
    list("るれろわをんゃゅょっ"),
    list("がぎぐげござじずぜぞ"),
    list("だぢづでどばびぶべぼ"),
    list("ぱぴぷぺぽー"),
]


def _to_katakana(text: str) -> str:
    """平假名 → 片假名（只转假名区，长音符等符号保持原样）。"""
    out = []
    for ch in text:
        code = ord(ch)
        if 0x3041 <= code <= 0x3096:
            out.append(chr(code + 0x60))
        else:
            out.append(ch)
    return "".join(out)


class _CandidateChip(QFrame):
    """一个可点的小胶囊：点一下把这句读音填进输入框（填完仍可手改）。

    只给"来源是本曲库/全局库"的候选显示一个小标记（本曲 / 全局），
    内置候选表里的读音不标任何等级标签（不做"默认/常用/音读/训读"的区分）。
    """

    def __init__(self, reading: str, tag: str, on_click, parent=None):
        super().__init__(parent)
        self._reading = reading
        self._on_click = on_click
        # 鼠标移上去变成小手，明确告诉用户"这个可以点"
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet(
            "QFrame { background: #eef3ff; border: 1px solid #c9d8f0;"
            " border-radius: 11px; }"
            "QFrame:hover { background: #e2ecff; border-color: #9dbde8; }"
        )

        row = QHBoxLayout(self)
        row.setContentsMargins(10, 3, 10, 3)
        row.setSpacing(6)

        text = QLabel(reading)
        text.setStyleSheet("font-size: 15px; color: #1f3b6e; border: none;")
        row.addWidget(text)

        if tag:
            badge = QLabel(tag)
            badge.setStyleSheet("font-size: 11px; color: #8a94a6; border: none;")
            row.addWidget(badge)

    def mousePressEvent(self, event):
        """左键点胶囊 = 填入输入框；不抢输入框焦点。"""
        if event.button() == Qt.MouseButton.LeftButton:
            self._on_click(self._reading)
        super().mousePressEvent(event)


class WordEditDialog(QDialog):
    """改一个词的读音，并带一个内嵌的假名软键盘。"""

    def __init__(self, word: str, reading: str, song_label: str, parent=None,
                 candidates=None):
        super().__init__(parent)
        self.setWindowTitle("修改读音")
        self.setMinimumWidth(460)
        # 置顶：覆盖层本身是置顶的，设置窗口如果沉到下面会看不见
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        # ---- 顶部：告诉用户"你点的是哪个词、现在读什么" ----
        info = QFormLayout()
        word_label = QLabel(word)
        word_label.setStyleSheet("font-size: 18px; font-weight: bold;")
        reading_label = QLabel(reading or "（词典没有给读音）")
        reading_label.setStyleSheet("color: #555;")
        info.addRow("原文：", word_label)
        info.addRow("当前读音：", reading_label)
        layout.addLayout(info)

        # ---- 候选读音：可点的小胶囊，点一下填进输入框 ----
        # candidates: [(读音, 来源标记)]，标记为空 = 来自内置常用多音字表
        if candidates:
            layout.addWidget(QLabel("候选读音（点一下填入，仍可手改）："))
            chips = QWidget()
            chips_layout = QVBoxLayout(chips)
            chips_layout.setContentsMargins(0, 0, 0, 0)
            chips_layout.setSpacing(6)
            row = None
            for index, (value, tag) in enumerate(candidates):
                # 每行最多 4 个，避免弹窗被撑得太宽
                if index % 4 == 0:
                    row = QHBoxLayout()
                    row.setContentsMargins(0, 0, 0, 0)
                    row.setSpacing(6)
                    chips_layout.addLayout(row)
                row.addWidget(_CandidateChip(
                    value, tag, self._apply_candidate, chips))
            if row is not None:
                row.addStretch(1)
            layout.addWidget(chips)

        # ---- 输入框：预填当前读音并全选，直接打字就能替换 ----
        self._edit = QLineEdit(reading)
        self._edit.selectAll()
        self._edit.setPlaceholderText("例：きみ / キミ / kimi")
        layout.addWidget(QLabel("新读音（平假名 / 片假名 / 罗马字都行）："))
        layout.addWidget(self._edit)

        # ---- 内嵌假名软键盘：平假名 / 片假名切换 ----
        kb_head = QHBoxLayout()
        kb_head.addWidget(QLabel("假名软键盘："))
        self._kana_mode = QComboBox()
        self._kana_mode.addItem("平假名", "hiragana")
        self._kana_mode.addItem("片假名", "katakana")
        self._kana_mode.currentIndexChanged.connect(self._rebuild_kana_labels)
        kb_head.addWidget(self._kana_mode)
        kb_head.addStretch(1)
        layout.addLayout(kb_head)

        self._kana_buttons = []   # [(按钮, 平假名原文), ...]，切模式时只改文字
        kana_widget = QWidget()
        grid = QGridLayout(kana_widget)
        grid.setContentsMargins(2, 2, 2, 2)
        grid.setSpacing(3)
        for row, chars in enumerate(KANA_ROWS):
            for col, ch in enumerate(chars):
                btn = QPushButton(ch)
                btn.setFixedSize(36, 30)
                btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # 不抢输入框焦点
                btn.clicked.connect(lambda _checked=False, text=ch: self._insert_text(text))
                grid.addWidget(btn, row, col)
                self._kana_buttons.append((btn, ch))

        # 键盘放在滚动区里：屏幕矮的时候只缩小键盘区域，弹窗本身不会超出屏幕
        self._kana_scroll = QScrollArea()
        self._kana_scroll.setWidgetResizable(True)
        self._kana_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._kana_scroll.setWidget(kana_widget)
        self._kana_scroll.setMinimumHeight(140)
        self._kana_scroll.setMaximumHeight(330)
        layout.addWidget(self._kana_scroll)

        action_row = QHBoxLayout()
        back_btn = QPushButton("退格")
        back_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        back_btn.clicked.connect(self._backspace)
        clear_btn = QPushButton("清空")
        clear_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        clear_btn.clicked.connect(self._clear)
        action_row.addWidget(back_btn)
        action_row.addWidget(clear_btn)
        action_row.addStretch(1)
        layout.addLayout(action_row)

        # ---- 作用范围：默认"仅本曲"，因为影响面最小 ----
        layout.addWidget(QLabel(f"作用范围（当前歌曲：{song_label}）"))
        self._radio_song = QRadioButton("仅本曲（只改这一首，最安全）")
        self._radio_global = QRadioButton("全局（所有歌曲里这个词都改）")
        self._radio_song.setChecked(True)
        # 放进同一个按钮组，保证两个选项互斥（点一个另一个自动取消）
        self._scope_group = QButtonGroup(self)
        self._scope_group.addButton(self._radio_song)
        self._scope_group.addButton(self._radio_global)
        layout.addWidget(self._radio_song)
        layout.addWidget(self._radio_global)

        # ---- 底部：确定 / 取消 ----
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("保存并立即生效")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        # 空输入时不允许点确定（避免把读音改成空字符串）
        self._edit.textChanged.connect(self._update_ok_state)
        self._update_ok_state(self._edit.text())

        # 保证弹窗不超出屏幕：高度留给标题栏和任务栏，键盘区自己滚动
        screen = QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            self.setMaximumHeight(max(320, avail.height() - 80))
            self.setMaximumWidth(max(420, avail.width() - 60))

    # ------------------------------------------------------------------
    # 软键盘
    # ------------------------------------------------------------------
    def _apply_candidate(self, reading: str):
        """点候选胶囊：把读音填进输入框（光标放到末尾），用户还能继续手改。"""
        self._edit.setText(reading)
        self._edit.setFocus()
        self._edit.setCursorPosition(len(reading))

    def _insert_text(self, hiragana: str):
        """在光标处插入字符，不覆盖已有内容；光标留在输入框里方便继续点。"""
        text = _to_katakana(hiragana) if self._kana_mode.currentData() == "katakana" \
            else hiragana
        self._edit.insert(text)
        self._edit.setFocus()

    def _backspace(self):
        """退格：有选中内容就删选中，否则删光标前一个字符。"""
        if self._edit.hasSelectedText():
            self._edit.del_()
        else:
            self._edit.backspace()
        self._edit.setFocus()

    def _clear(self):
        self._edit.clear()
        self._edit.setFocus()

    def _rebuild_kana_labels(self, _index: int = 0):
        """平假名 / 片假名切换：只改按钮上的字。"""
        katakana = self._kana_mode.currentData() == "katakana"
        for button, hiragana in self._kana_buttons:
            button.setText(_to_katakana(hiragana) if katakana else hiragana)

    def _update_ok_state(self, text: str):
        ok_button = self.findChild(QDialogButtonBox).button(
            QDialogButtonBox.StandardButton.Ok
        )
        ok_button.setEnabled(bool(text.strip()))

    def values(self):
        """返回 (新读音, 作用范围)。范围是 pronunciation.SCOPE_SONG / SCOPE_GLOBAL。"""
        scope = (
            pronunciation.SCOPE_GLOBAL
            if self._radio_global.isChecked()
            else pronunciation.SCOPE_SONG
        )
        return self._edit.text().strip(), scope


class RomajiEditDialog(QDialog):
    """改"这一行的罗马音"。

    和改读音的区别：
    - 读音纠错是按"词"生效，所有含这个词的行都会变；
    - 罗马音纠错是按"歌曲 + 行"生效，只影响当前这一行。
    留空保存 = 删掉这一行的手改记录，恢复自动转写。
    """

    def __init__(self, original: str, romaji_text: str, song_label: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("修改本行罗马音")
        self.setMinimumWidth(520)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        info = QFormLayout()
        original_label = QLabel(original)
        original_label.setStyleSheet("font-size: 18px; font-weight: bold;")
        original_label.setWordWrap(True)
        info.addRow("原文：", original_label)
        song = QLabel(song_label)
        song.setStyleSheet("color: #555;")
        info.addRow("歌曲：", song)
        layout.addLayout(info)

        layout.addWidget(QLabel("这一行的罗马音（留空 = 恢复自动转写）："))
        self._edit = QLineEdit(romaji_text)
        self._edit.selectAll()
        self._edit.setPlaceholderText("例：kono sekai no katasumi")
        layout.addWidget(self._edit)

        tip = QLabel(
            "保存后立刻生效，并跟着「导出」「导入」一起备份。\n"
            "手改的罗马音优先于自动转写；改读音不会覆盖手改的行。"
        )
        tip.setWordWrap(True)
        tip.setStyleSheet("color:#888;")
        layout.addWidget(tip)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("保存并立即生效")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def value(self) -> str:
        """返回输入的罗马音（可能是空字符串 = 恢复自动）。"""
        return self._edit.text().strip()
