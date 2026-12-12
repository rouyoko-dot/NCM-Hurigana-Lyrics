# -*- coding: utf-8 -*-
"""
「修改读音」小窗口：预填当前读音，让用户改，并选择作用范围。

为什么单独做一个小窗口而不是用 QInputDialog：
- 需要同时收集"新读音"和"作用范围（仅本曲 / 全局）"两个值；
- 需要把"原文、当前读音"摆在最上面，用户能确认自己改的是哪个词；
- QInputDialog 只能收一个文本，无法满足这两点。
"""

import re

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
                 candidates=None, scope: str = pronunciation.SCOPE_SONG,
                 kind: str = "", show_kind: bool = True,
                 show_occurrence: bool = True):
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
        # 打开时预填的是旧读音：第一次点软键盘应当整体替换，而不是接在后面。
        # 用一个标记记录"还没开始输入"，比依赖选中状态可靠（窗口焦点变化时
        # 选中状态可能已经失效，insert() 就变成在末尾追加了）。
        self._pending_replace = bool((reading or "").strip())
        # 用户自己用键盘改过之后，就不再自动清空，避免把刚打的字冲掉
        self._edit.textEdited.connect(
            lambda _text: setattr(self, "_pending_replace", False))
        layout.addWidget(QLabel("新读音（平假名 / 片假名 / 罗马字都行）："))
        layout.addWidget(self._edit)
        # 明确告诉用户：清空也能保存，而且清空就是删除这条自定义
        empty_tip = QLabel(
            "留空保存 = 删除当前作用范围的自定义读音，恢复默认。\n"
            "如果这是片假名自动注音，留空不会关闭开关；要完全不显示，"
            "请把「片假名标注」选为「无」。\n"
            "如果「当前字词」「仅本曲」「全局」都改过，需要分别清一次。"
        )
        empty_tip.setWordWrap(True)
        empty_tip.setStyleSheet("color:#888;")
        layout.addWidget(empty_tip)

        # 读音类型：决定这条自定义会在哪个标注模式下显示。
        # 手动补读音（汉字）不受片假名开关影响，所以那种弹窗不显示这一项。
        self._kind_combo = None
        self._kind_touched = False
        # 类型只对纯片假名词有意义；汉字/数字的注音不受片假名开关影响
        is_katakana_word = bool(
            re.search(r"[\u30a1-\u30fa\u30fc]", word)
            and not re.search(r"[\u3041-\u3096]", word)
        )
        if show_kind and is_katakana_word:
            layout.addWidget(QLabel("这条注音按什么类型显示："))
            self._kind_combo = QComboBox()
            self._kind_combo.addItem("平假名", pronunciation.KIND_HIRAGANA)
            self._kind_combo.addItem("英文", pronunciation.KIND_ENGLISH)
            target = kind if kind in pronunciation.READING_KINDS \
                else pronunciation.infer_kind(reading)
            index = self._kind_combo.findData(target)
            self._kind_combo.setCurrentIndex(max(0, index))
            # 用户一旦自己改过类型，就不再自动跟着文字变
            self._kind_combo.activated.connect(
                lambda _index: setattr(self, "_kind_touched", True))
            layout.addWidget(self._kind_combo)
            type_tip = QLabel(
                "罗马音选平假名，英文单词选英文。\n"
                "直接打字时程序会先自动判断，判断不对再手动改。"
            )
            type_tip.setWordWrap(True)
            type_tip.setStyleSheet("color:#888;")
            layout.addWidget(type_tip)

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
        self._show_occurrence = bool(show_occurrence)
        # "仅当前这一处"：同一个词在歌里出现多次、读法不同时用这个
        self._radio_occurrence = QRadioButton("仅当前字词")
        self._radio_song = QRadioButton("仅本曲")
        self._radio_global = QRadioButton("全局（所有歌曲）")
        # 放进同一个按钮组，保证三个选项互斥（点一个另外两个自动取消）
        self._scope_group = QButtonGroup(self)
        self._scope_group.addButton(self._radio_occurrence)
        self._scope_group.addButton(self._radio_song)
        self._scope_group.addButton(self._radio_global)
        # 预选当前自定义读音所在的范围，避免删除时删错地方
        if scope == pronunciation.SCOPE_OCCURRENCE and self._show_occurrence:
            self._radio_occurrence.setChecked(True)
        elif scope == pronunciation.SCOPE_GLOBAL:
            self._radio_global.setChecked(True)
        else:
            self._radio_song.setChecked(True)
        if self._show_occurrence:
            layout.addWidget(self._radio_occurrence)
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

        # 空内容也允许保存：用户可以用它删除已有的自定义读音
        self._edit.textChanged.connect(self._update_ok_state)
        # 用户没手动选类型时，跟着输入内容自动切换（きみ/ speed / ru-ru）
        self._edit.textChanged.connect(self._auto_kind)
        self._update_ok_state(self._edit.text())

        # 保证弹窗不超出屏幕：高度留给标题栏和任务栏，键盘区自己滚动
        screen = QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            self.setMaximumHeight(max(320, avail.height() - 80))
            self.setMaximumWidth(max(420, avail.width() - 60))
        # 打开就把焦点放到输入框：预填的旧读音保持全选，直接打字即可替换
        self._edit.setFocus()

    # ------------------------------------------------------------------
    # 软键盘
    # ------------------------------------------------------------------
    def _apply_candidate(self, reading: str):
        """点候选胶囊：把读音填进输入框（光标放到末尾），用户还能继续手改。"""
        self._pending_replace = False
        self._edit.setText(reading)
        self._edit.setFocus()
        self._edit.setCursorPosition(len(reading))

    def _insert_text(self, hiragana: str):
        """点软键盘输入一个假名。

        刚打开窗口时输入框里预填着旧读音：第一次点假名要先清空再输入，
        否则会出现"在旧读音后面追加"的问题。清空之后再次点击就是正常追加。
        """
        text = _to_katakana(hiragana) if self._kana_mode.currentData() == "katakana" \
            else hiragana
        if self._pending_replace:
            self._edit.clear()
            self._pending_replace = False
        elif self._edit.hasSelectedText():
            # 用户手动选中了一段文字：先删掉选中的部分，符合"打字替换"的直觉
            self._edit.del_()
        self._edit.insert(text)
        self._edit.setFocus()

    def _backspace(self):
        """退格：有选中内容就删选中，否则删光标前一个字符。"""
        self._pending_replace = False
        if self._edit.hasSelectedText():
            self._edit.del_()
        else:
            self._edit.backspace()
        self._edit.setFocus()

    def _clear(self):
        self._pending_replace = False
        self._edit.clear()
        self._edit.setFocus()

    def _rebuild_kana_labels(self, _index: int = 0):
        """平假名 / 片假名切换：只改按钮上的字。"""
        katakana = self._kana_mode.currentData() == "katakana"
        for button, hiragana in self._kana_buttons:
            button.setText(_to_katakana(hiragana) if katakana else hiragana)

    def _auto_kind(self, text: str):
        """用户没手动选类型时，按输入内容自动切到平假名/英文。"""
        if self._kind_combo is None or self._kind_touched:
            return
        kind = pronunciation.infer_kind(text)
        if not kind:
            return
        index = self._kind_combo.findData(kind)
        if index >= 0 and index != self._kind_combo.currentIndex():
            self._kind_combo.setCurrentIndex(index)

    def _update_ok_state(self, text: str):
        """空内容也允许点保存：留空 = 删除这条自定义读音。"""
        ok_button = self.findChild(QDialogButtonBox).button(
            QDialogButtonBox.StandardButton.Ok
        )
        ok_button.setEnabled(True)

    def values(self):
        """返回 (新读音, 作用范围, 读音类型)。

        范围是 pronunciation.SCOPE_OCCURRENCE / SCOPE_SONG / SCOPE_GLOBAL；
        类型是 pronunciation.KIND_HIRAGANA / KIND_ENGLISH。
        """
        if self._show_occurrence and self._radio_occurrence.isChecked():
            scope = pronunciation.SCOPE_OCCURRENCE
        elif self._radio_global.isChecked():
            scope = pronunciation.SCOPE_GLOBAL
        else:
            scope = pronunciation.SCOPE_SONG
        kind = (self._kind_combo.currentData()
                if self._kind_combo is not None
                else pronunciation.KIND_HIRAGANA)
        return self._edit.text().strip(), scope, kind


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
