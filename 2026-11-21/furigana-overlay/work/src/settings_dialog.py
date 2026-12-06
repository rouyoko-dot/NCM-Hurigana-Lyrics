# -*- coding: utf-8 -*-
"""
设置窗口：调字号、颜色、背景透明度、副行内容（无 / 中文翻译 / 罗马音）。

设计原则：
- 改动立刻生效（不用点"应用"），方便边调边看效果；
- 关闭窗口时自动存盘；
- 只放四个真正会被反复调的项，不做成"设置中心"。
"""

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QKeySequence
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QFileDialog,
    QFontComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSlider,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

import hotkeys


class HotkeyRecorder(QPushButton):
    """快捷键录入按钮：点一下，再按下想用的组合键。

    - 只按修饰键时继续等主键；
    - 录入时按 Esc 取消；
    - 没有修饰键或不支持的键会给出提示并恢复原值。
    """

    captured = Signal(str)

    def __init__(self, combo: str = ""):
        super().__init__()
        self._combo = combo or ""
        self._capturing = False
        self._set_text()
        self.setToolTip("点击后按下组合键（必须带 Ctrl/Alt/Shift/Win 中的一个）\n录入时按 Esc 取消")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.clicked.connect(self.start_capture)

    def _set_text(self):
        self.setText(self._combo or "未设置（点击录入）")

    def set_combo(self, combo: str):
        """外部同步：更新当前显示的组合键。"""
        self._combo = combo or ""
        self._capturing = False
        self._set_text()

    def start_capture(self):
        self._capturing = True
        self.setText("请按下组合键…（Esc 取消）")
        self.setFocus()

    def _cancel(self):
        if self._capturing:
            self._capturing = False
            self._set_text()

    def keyPressEvent(self, event):
        if not self._capturing:
            super().keyPressEvent(event)
            return
        key = event.key()
        # 只按了修饰键：继续等真正的主键
        if key in (Qt.Key.Key_Control, Qt.Key.Key_Alt,
                   Qt.Key.Key_Shift, Qt.Key.Key_Meta):
            return
        if key == Qt.Key.Key_Escape:
            self._cancel()
            self.clearFocus()
            return
        # 没有修饰键的组合容易和正常打字冲突，不允许
        modifier_mask = (Qt.KeyboardModifier.ControlModifier
                         | Qt.KeyboardModifier.AltModifier
                         | Qt.KeyboardModifier.ShiftModifier
                         | Qt.KeyboardModifier.MetaModifier)
        if not (event.modifiers() & modifier_mask):
            self.setText("要带 Ctrl / Alt / Shift / Win")
            QTimer.singleShot(1200, self._cancel)
            return
        text = QKeySequence(event.keyCombination()).toString(
            QKeySequence.SequenceFormat.PortableText)
        try:
            combo = hotkeys.normalize_combo(text)
        except hotkeys.HotkeyError:
            self.setText("这个键不支持，换一个")
            QTimer.singleShot(1200, self._cancel)
            return
        self._capturing = False
        self._combo = combo
        self._set_text()
        self.clearFocus()
        self.captured.emit(combo)

    def focusOutEvent(self, event):
        # 点别处就取消录入，避免按钮一直停在"请按下组合键"
        self._cancel()
        super().focusOutEvent(event)


class SettingsDialog(QDialog):
    """所有设置项都在一条垂直表单里。"""

    def __init__(self, settings, on_change, on_commit, parent=None,
                 on_clean_cache=None, on_reset_data=None, on_hotkey_change=None,
                 on_progress_status=None, on_ncm_restart=None, on_ncm_manual=None,
                 on_ncm_exe_status=None, on_ncm_path_change=None,
                 on_export_pron=None, on_import_pron=None):
        super().__init__(parent)
        self.setWindowTitle("更多设置")
        self.setMinimumWidth(460)

        self.settings = settings
        self._on_change = on_change   # 实时生效的回调
        self._on_commit = on_commit   # 关闭时保存的回调
        self._on_clean_cache = on_clean_cache
        self._on_reset_data = on_reset_data
        # 快捷键改动回调：(动作, 组合键文本) -> (成功?, 失败原因)
        self._on_hotkey_change = on_hotkey_change
        # 网易云直连：状态文字回调 + 「重启客户端」回调
        self._on_progress_status = on_progress_status
        self._on_ncm_restart = on_ncm_restart
        self._on_ncm_manual = on_ncm_manual
        # 网易云可执行文件路径：显示解析结果 / 保存用户手选的路径
        self._on_ncm_exe_status = on_ncm_exe_status
        self._on_ncm_path_change = on_ncm_path_change
        # 纠错库导出/导入：从托盘菜单移进来的两个按钮（JSON 备份用）
        self._on_export_pron = on_export_pron
        self._on_import_pron = on_import_pron

        root = QVBoxLayout(self)
        # 两个标签页：常规（原有全部设置） / 快捷键（新增）
        tabs = QTabWidget()
        general = QWidget()
        general_layout = QVBoxLayout(general)
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        # ---- 歌词置顶：和齿轮菜单里的同一项，改哪边两边都会同步 ----
        self._top_box = QCheckBox("歌词条永远显示在其他窗口上面")
        self._top_box.setChecked(bool(settings.always_on_top))
        self._top_box.toggled.connect(self._on_top_toggled)
        form.addRow("歌词置顶", self._top_box)

        # ---- 字体（日文歌词 / 中文翻译各用一个下拉框）----
        # QFontComboBox 会列出系统里所有已安装字体，选完立刻生效
        self._lyric_font_combo = QFontComboBox()
        self._lyric_font_combo.setCurrentFont(QFont(settings.lyric_font))
        self._lyric_font_combo.currentFontChanged.connect(
            lambda font: self._on_font_family_changed("lyric_font", font)
        )
        form.addRow("日文字体", self._lyric_font_combo)

        self._translation_font_combo = QFontComboBox()
        self._translation_font_combo.setCurrentFont(QFont(settings.translation_font))
        self._translation_font_combo.currentFontChanged.connect(
            lambda font: self._on_font_family_changed("translation_font", font)
        )
        form.addRow("中文字体", self._translation_font_combo)

        # ---- 字号 ----
        self._font_slider = QSlider(Qt.Orientation.Horizontal)
        self._font_slider.setRange(60, 200)          # 60% ~ 200%
        self._font_slider.setValue(int(settings.font_scale * 100))
        self._font_label = QLabel()
        font_row = QHBoxLayout()
        font_row.addWidget(self._font_slider, 1)
        font_row.addWidget(self._font_label)
        self._font_slider.valueChanged.connect(self._on_font_changed)
        form.addRow("字号", font_row)

        # ---- 整体时间补偿：所有歌曲都叠加，正数=歌词延后，负数=歌词提前 ----
        self._offset_spin = QSpinBox()
        low, high = settings.GLOBAL_OFFSET_RANGE
        self._offset_spin.setRange(low, high)
        self._offset_spin.setSingleStep(50)
        self._offset_spin.setSuffix(" ms")
        self._offset_spin.setValue(int(settings.global_offset_ms))
        self._offset_spin.setToolTip(
            "作用所有歌曲。实际生效值 = 本曲偏移 + 整体补偿。\n"
            "正数让歌词晚出现，负数让歌词早出现。"
        )
        offset_reset = QPushButton("复位")
        offset_reset.setFixedWidth(60)
        offset_reset.setToolTip("把整体补偿归零（不影响每首歌自己的偏移）")
        offset_reset.clicked.connect(lambda: self._offset_spin.setValue(0))
        offset_row = QHBoxLayout()
        offset_row.addWidget(self._offset_spin, 1)
        offset_row.addWidget(offset_reset)
        self._offset_spin.valueChanged.connect(self._on_global_offset_changed)
        form.addRow("整体时间补偿", offset_row)

        # ---- 排版样式：单行 / 双行 ----
        self._layout_combo = QComboBox()
        self._layout_combo.addItem("双行显示", "double")
        self._layout_combo.addItem("单行显示", "single")
        self._set_combo_data(self._layout_combo, settings.layout_mode)
        self._layout_combo.currentIndexChanged.connect(self._on_layout_changed)
        form.addRow("排版样式", self._layout_combo)

        # ---- 对齐：居中 / 左 / 右 / 左右分离 ----
        # 左右分离 = 上行左对齐、下行右对齐；只对双行有意义，单行时自动置灰
        self._align_combo = QComboBox()
        self._align_combo.addItem("居中", "center")
        self._align_combo.addItem("左对齐", "left")
        self._align_combo.addItem("右对齐", "right")
        self._align_combo.addItem("左右分离（上行左 / 下行右）", "split")
        self._set_combo_data(self._align_combo, settings.align)
        self._align_combo.currentIndexChanged.connect(self._on_align_changed)
        form.addRow("对齐方式", self._align_combo)

        # ---- 文字方向：横排 / 竖排 ----
        # 竖排是"列从右往左"，排版规则和横排完全不同，但槽位、颜色规则一致
        self._orientation_combo = QComboBox()
        self._orientation_combo.addItem("横排", "horizontal")
        self._orientation_combo.addItem("竖排（列从右往左）", "vertical")
        self._set_combo_data(self._orientation_combo, settings.orientation)
        self._orientation_combo.currentIndexChanged.connect(self._on_orientation_changed)
        form.addRow("文字方向", self._orientation_combo)

        # ---- 更改字体配色：四项颜色单独成组，和字号/透明度等设置分开 ----
        color_group = QGroupBox("更改字体配色")
        color_form = QFormLayout(color_group)
        color_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        color_form.setContentsMargins(12, 14, 12, 10)
        color_form.setSpacing(8)

        self._current_color_btn = QPushButton()
        self._current_color_btn.clicked.connect(lambda: self._pick_color("current_color"))
        color_form.addRow("播放中", self._current_color_btn)

        self._next_color_btn = QPushButton()
        self._next_color_btn.clicked.connect(lambda: self._pick_color("next_color"))
        color_form.addRow("未播放", self._next_color_btn)

        self._translation_color_btn = QPushButton()
        self._translation_color_btn.clicked.connect(lambda: self._pick_color("translation_color"))
        color_form.addRow("副行", self._translation_color_btn)

        self._ruby_color_btn = QPushButton()
        self._ruby_color_btn.clicked.connect(lambda: self._pick_color("ruby_color"))
        color_form.addRow("注音", self._ruby_color_btn)

        form.addRow(color_group)

        # ---- 描边 ----
        self._outline_box = QCheckBox("文字加上描边")
        self._outline_box.setChecked(bool(settings.outline))
        self._outline_box.toggled.connect(self._on_outline_toggled)
        form.addRow("描边", self._outline_box)

        # ---- 背景不透明度 ----
        self._bg_slider = QSlider(Qt.Orientation.Horizontal)
        self._bg_slider.setRange(0, 100)             # 0 = 完全透明
        self._bg_slider.setValue(int(settings.bg_opacity))
        self._bg_label = QLabel()
        bg_row = QHBoxLayout()
        bg_row.addWidget(self._bg_slider, 1)
        bg_row.addWidget(self._bg_label)
        self._bg_slider.valueChanged.connect(self._on_bg_changed)
        form.addRow("背景不透明度", bg_row)

        # ---- 副行内容：无 / 中文翻译 / 罗马音（三选一）----
        self._secondary_combo = QComboBox()
        self._secondary_combo.addItem("无（只显示原文）", "none")
        self._secondary_combo.addItem("中文翻译", "translation")
        self._secondary_combo.addItem("罗马音", "romaji")
        self._set_combo_data(self._secondary_combo, settings.secondary_content)
        self._secondary_combo.currentIndexChanged.connect(self._on_secondary_changed)
        form.addRow("副行内容", self._secondary_combo)

        # ---- 联网抓词 ----
        # 关掉后完全不会发任何网络请求（连搜索都不发）
        self._fetch_box = QCheckBox("本地没有歌词时，联网向网易云抓取")
        self._fetch_box.setChecked(bool(settings.auto_fetch))
        self._fetch_box.toggled.connect(self._on_auto_fetch_toggled)
        form.addRow("联网抓词", self._fetch_box)

        # ---- 网易云直连：高级选项，默认关闭 ----
        # 打开后会通过客户端本地调试端口读它的进度条，用真实位置校正秒表；
        # 代价写在下面，用户必须知情（会重启客户端、端口对本机开放）。
        direct_group = QGroupBox("网易云直连")
        direct_layout = QVBoxLayout(direct_group)
        direct_layout.setContentsMargins(12, 14, 12, 10)
        direct_layout.setSpacing(8)

        note = QLabel(
            "请注意:运行中的网易云音乐会先关闭后再打开，当前播放会被打断；"
            "连不上时会自动改成手动对齐模式。"
        )
        note.setWordWrap(True)
        note.setStyleSheet("color:#888;")
        direct_layout.addWidget(note)

        self._direct_status = QLabel("状态：手动对齐模式")
        self._direct_status.setWordWrap(True)
        # 手动对齐：不碰客户端，立刻断掉直连，回到秒表 + 手动对准
        self._manual_btn = QPushButton("手动对齐")
        self._manual_btn.setToolTip("断开与网易云的连接，回到手动对准模式（不会重启客户端）")
        self._manual_btn.clicked.connect(self._on_manual_clicked)
        self._restart_btn = QPushButton("连接并重启网易云")
        self._restart_btn.setToolTip("会关闭当前网易云并重新打开；正在播放的歌会被打断")
        self._restart_btn.clicked.connect(self._on_restart_ncm_clicked)
        status_row = QHBoxLayout()
        status_row.addWidget(self._direct_status, 1)
        status_row.addWidget(self._manual_btn)
        status_row.addWidget(self._restart_btn)
        direct_layout.addLayout(status_row)

        # ---- 网易云可执行文件路径：自动识别优先显示，也可手动指定 ----
        self._ncm_path_label = QLabel("网易云路径：—")
        self._ncm_path_label.setWordWrap(True)
        self._ncm_path_label.setStyleSheet("color:#666;")
        self._ncm_path_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        self._browse_btn = QPushButton("浏览…")
        self._browse_btn.setToolTip("手动指定 cloudmusic.exe 的位置（换机器或装在非默认目录时用）")
        self._browse_btn.clicked.connect(self._on_browse_ncm)
        self._auto_btn = QPushButton("自动")
        self._auto_btn.setToolTip("清除手动指定的路径，改回自动识别")
        self._auto_btn.clicked.connect(self._on_ncm_auto)
        # 路径单独占一行（完整显示，必要时换行），按钮放下面一行：
        # 一行塞下"路径 + 两个按钮"会把路径挤成三行，很难读
        path_row = QHBoxLayout()
        path_row.addWidget(self._ncm_path_label, 1)
        direct_layout.addLayout(path_row)
        path_btn_row = QHBoxLayout()
        path_btn_row.addStretch(1)
        path_btn_row.addWidget(self._browse_btn)
        path_btn_row.addWidget(self._auto_btn)
        direct_layout.addLayout(path_btn_row)

        form.addRow(direct_group)

        # 状态每秒刷新一次（连接状态由后台线程维护，这里只取文字）
        self._status_timer = QTimer(self)
        self._status_timer.setInterval(1000)
        self._status_timer.timeout.connect(self._refresh_direct_status)
        self._status_timer.start()

        general_layout.addLayout(form)

        # ---- 数据维护：只删歌词缓存 / 清空纠错与对准记忆 ----
        data_row = QHBoxLayout()
        self._clean_btn = QPushButton("清理歌词缓存…")
        self._clean_btn.setToolTip("只删除联网抓词缓存的 LRC，保留自定义注音库和对准记忆")
        self._clean_btn.clicked.connect(self._on_clean_cache_clicked)
        data_row.addWidget(self._clean_btn)

        self._reset_btn = QPushButton("初始化数据…")
        self._reset_btn.setStyleSheet("color:#c62828;")
        self._reset_btn.setToolTip("清空读音纠错、罗马音手改和对准记忆（需要多步确认）")
        self._reset_btn.clicked.connect(self._on_reset_data_clicked)
        data_row.addWidget(self._reset_btn)
        data_row.addStretch(1)
        general_layout.addLayout(data_row)

        tip = QLabel("调整会立刻生效；关闭本窗口后自动保存。背景不透明度调到 0 就是纯文字浮在桌面上。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color:#888;")
        general_layout.addWidget(tip)
        general_layout.addStretch(1)

        tabs.addTab(general, "常规")
        tabs.addTab(self._build_hotkey_page(), "快捷键")
        tabs.addTab(self._build_pron_page(), "自定义注音库")
        root.addWidget(tabs)

        close_btn = QPushButton("完成")
        close_btn.clicked.connect(self.close)
        root.addWidget(close_btn, alignment=Qt.AlignmentFlag.AlignRight)

        self._refresh_labels()

    def _build_hotkey_page(self) -> QWidget:
        """快捷键标签页：三项全局热键，可录入 / 清除，失败会明确提示。"""
        page = QWidget()
        layout = QVBoxLayout(page)
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        # 动作名 → (设置字段, 界面文字)
        self._hotkey_specs = (
            ("lock", "hotkey_lock", "锁定/解锁"),
            ("topmost", "hotkey_topmost", "置顶/取消"),
            ("visible", "hotkey_visible", "显示/隐藏"),
        )
        self._hotkey_recorders = {}
        self._hotkey_clearers = {}
        for action, field, label in self._hotkey_specs:
            recorder = HotkeyRecorder(getattr(self.settings, field, ""))
            recorder.captured.connect(
                lambda combo, a=action: self._on_hotkey_captured(a, combo))
            clear_btn = QPushButton("清除")
            clear_btn.setFixedWidth(56)
            clear_btn.setToolTip("取消这一项的绑定")
            clear_btn.clicked.connect(
                lambda _checked=False, a=action: self._clear_hotkey(a))
            row = QHBoxLayout()
            row.addWidget(recorder, 1)
            row.addWidget(clear_btn)
            form.addRow(label, row)
            self._hotkey_recorders[action] = recorder
            self._hotkey_clearers[action] = clear_btn

        layout.addLayout(form)
        tip = QLabel(
            "点击按钮后按下组合键（必须带 Ctrl / Alt / Shift / Win），按 Esc 取消录入。\n"
            "设置完成立即生效，组合已被占用会提示。"
        )
        tip.setWordWrap(True)
        tip.setStyleSheet("color:#888;")
        layout.addWidget(tip)
        layout.addStretch(1)
        return page

    def _build_pron_page(self) -> QWidget:
        """纠错库标签页：导出 / 导入读音纠错与罗马音手改记录。

        这里只是两个按钮 + 说明，真正的读写文件在 main 里做
        （设置窗口不直接碰文件，方便以后换存储位置）。
        """
        page = QWidget()
        layout = QVBoxLayout(page)

        intro = QLabel(
            "自定义注音库保存了手动改过的读音和罗马音（不包含歌词缓存）。\n"
            "换电脑、重装程序或用「初始化数据」前，建议先导出一份备份。"
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        btn_row = QHBoxLayout()
        export_btn = QPushButton("导出")
        export_btn.setToolTip("把当前自定义注音库另存为 JSON，方便备份或换机带走")
        export_btn.clicked.connect(self._on_export_pron_clicked)
        btn_row.addWidget(export_btn)

        import_btn = QPushButton("导入")
        import_btn.setToolTip("从 JSON 导入并合并进当前库，同名条目以导入文件为准")
        import_btn.clicked.connect(self._on_import_pron_clicked)
        btn_row.addWidget(import_btn)
        btn_row.addStretch(1)
        layout.addLayout(btn_row)

        tip = QLabel(
            "导入是「合并」不是「覆盖」：文件里的条目会写进当前库，\n"
            "当前库里文件没有的条目会保留。"
        )
        tip.setWordWrap(True)
        tip.setStyleSheet("color:#888;")
        layout.addWidget(tip)
        layout.addStretch(1)
        return page

    def _on_export_pron_clicked(self):
        """导出按钮：交给 main 里的导出函数（弹保存对话框、写文件）。"""
        if self._on_export_pron is not None:
            # 把自己当父窗口传过去，文件对话框和提示框才会压在本窗口上面
            self._on_export_pron(self)

    def _on_import_pron_clicked(self):
        """导入按钮：交给 main 里的导入函数（弹打开对话框、合并、刷新显示）。"""
        if self._on_import_pron is not None:
            self._on_import_pron(self)

    def _on_hotkey_captured(self, action: str, combo: str):
        """录入完成：交给 main 去注册（成功才写设置）。"""
        if self._on_hotkey_change is None:
            return
        ok, message = self._on_hotkey_change(action, combo)
        field = self._hotkey_field(action)
        recorder = self._hotkey_recorders[action]
        if ok:
            recorder.set_combo(getattr(self.settings, field, ""))
        else:
            # 注册失败：明确弹窗，并把按钮恢复成原来的组合
            QMessageBox.warning(self, "快捷键注册失败", message)
            recorder.set_combo(getattr(self.settings, field, ""))

    def _clear_hotkey(self, action: str):
        """清除某一项的绑定（空字符串 = 不注册）。"""
        if self._on_hotkey_change is None:
            return
        ok, message = self._on_hotkey_change(action, "")
        if not ok:
            QMessageBox.warning(self, "快捷键清除失败", message)
        self._hotkey_recorders[action].set_combo("")

    def _hotkey_field(self, action: str) -> str:
        for name, field, _label in self._hotkey_specs:
            if name == action:
                return field
        return ""

    # ------------------------------------------------------------------
    # 显示与交互
    # ------------------------------------------------------------------
    def _refresh_labels(self):
        """把滑块当前值写成人能看懂的文字。"""
        self._font_label.setText(f"{self._font_slider.value()}%")
        self._bg_label.setText(f"{self._bg_slider.value()}%")
        self._update_color_button(self._current_color_btn, self.settings.current_color)
        self._update_color_button(self._next_color_btn, self.settings.next_color)
        self._update_color_button(self._translation_color_btn, self.settings.translation_color)
        self._update_color_button(self._ruby_color_btn, self.settings.ruby_color)
        self._update_split_availability()
        self._refresh_direct_status()

    def _refresh_direct_status(self):
        """刷新直连状态那一行（只读文字，不触发任何设置变更）。"""
        if self._on_progress_status is None:
            self._direct_status.setText("状态：手动对齐模式")
        else:
            try:
                text = self._on_progress_status()
            except Exception as exc:
                text = f"状态读取失败（{exc}）"
            self._direct_status.setText(f"状态：{text}")
        # 路径行跟着一起刷新：客户端可能刚启动/刚退出，来源会变
        if self._on_ncm_exe_status is not None:
            try:
                self._ncm_path_label.setText(f"网易云路径：{self._on_ncm_exe_status()}")
            except Exception as exc:
                self._ncm_path_label.setText(f"网易云路径：读取失败（{exc}）")

    def _on_browse_ncm(self):
        """浏览选择 cloudmusic.exe，选好后立即保存并生效。"""
        start_dir = ""
        if self._on_ncm_exe_status is not None:
            try:
                start_dir = self._on_ncm_exe_status()
            except Exception:
                start_dir = ""
        # 状态文字形如 "C:\...\cloudmusic.exe（自动识别）"，取括号前的路径做初始目录
        if "（" in start_dir:
            start_dir = start_dir.split("（", 1)[0]
        path, _ = QFileDialog.getOpenFileName(
            self, "选择网易云的可执行文件", start_dir,
            "网易云音乐 (cloudmusic.exe);;可执行文件 (*.exe);;所有文件 (*.*)")
        if not path:
            return
        if self._on_ncm_path_change is not None:
            self._on_ncm_path_change(path)
        self._refresh_direct_status()

    def _on_ncm_auto(self):
        """清除手动路径，恢复自动识别。"""
        if self._on_ncm_path_change is not None:
            self._on_ncm_path_change("")
        self._refresh_direct_status()

    def _on_restart_ncm_clicked(self):
        """「连接并重启网易云」：切到直连模式并立刻重启客户端（设置页不弹确认）。"""
        if self._on_ncm_restart is not None:
            self._on_ncm_restart()
        self._refresh_direct_status()

    def _on_manual_clicked(self):
        """「换回手动对齐」：断开直连，回到秒表 + 手动对准。"""
        if self._on_ncm_manual is not None:
            self._on_ncm_manual()
        self._refresh_direct_status()

    def sync_font_scale(self):
        """拖动/缩放改了字号后同步滑块。

        必须屏蔽信号：否则 setValue 会反过来触发一次"按字号重算窗口尺寸"，
        把用户刚拖好的框又改回自动尺寸。
        """
        self._font_slider.blockSignals(True)
        self._font_slider.setValue(int(round(self.settings.font_scale * 100)))
        self._font_slider.blockSignals(False)
        self._refresh_labels()

    def sync_from_settings(self):
        """齿轮菜单改了设置后，把窗口里的控件同步过来。

        两边操作的是同一个 Settings 对象，这里只是把控件显示刷新到最新值，
        全程屏蔽信号，避免又反向触发一次"设置变更"。
        """
        s = self.settings
        widgets = [self._font_slider, self._bg_slider, self._layout_combo,
                   self._align_combo, self._orientation_combo, self._outline_box,
                   self._fetch_box, self._top_box,
                   self._offset_spin, self._lyric_font_combo,
                   self._translation_font_combo, self._secondary_combo]
        for widget in widgets:
            widget.blockSignals(True)
        try:
            self._font_slider.setValue(int(round(s.font_scale * 100)))
            self._bg_slider.setValue(int(s.bg_opacity))
            self._set_combo_data(self._layout_combo, s.layout_mode)
            self._set_combo_data(self._align_combo, s.align)
            self._set_combo_data(self._orientation_combo, s.orientation)
            self._outline_box.setChecked(bool(s.outline))
            self._set_combo_data(self._secondary_combo, s.secondary_content)
            self._fetch_box.setChecked(bool(s.auto_fetch))
            self._top_box.setChecked(bool(s.always_on_top))
            self._offset_spin.setValue(int(s.global_offset_ms))
            self._lyric_font_combo.setCurrentFont(QFont(s.lyric_font))
            self._translation_font_combo.setCurrentFont(QFont(s.translation_font))
        finally:
            for widget in widgets:
                widget.blockSignals(False)
        # 快捷键按钮不参与上面的信号屏蔽（它只在点击后录入，不会自己改设置）
        for action, _field, _label in self._hotkey_specs:
            recorder = self._hotkey_recorders.get(action)
            if recorder is not None:
                recorder.set_combo(
                    getattr(s, self._hotkey_field(action), ""))
        self._refresh_labels()

    @staticmethod
    def _set_combo_data(combo: QComboBox, value: str):
        """按数据值选中下拉项（找不到就保持第一项）。"""
        index = combo.findData(value)
        if index >= 0:
            combo.blockSignals(True)
            combo.setCurrentIndex(index)
            combo.blockSignals(False)

    def _update_split_availability(self):
        """左右分离只在双行模式下有意义：单行时把它置灰。"""
        single = self.settings.layout_mode == "single"
        split_index = self._align_combo.findData("split")
        model = self._align_combo.model()
        item = model.item(split_index) if split_index >= 0 else None
        if item is not None:
            item.setEnabled(not single)
        if single and self.settings.align == "split":
            # 单行 + 左右分离 → 按居中处理，同时把下拉框也拨回居中
            self.settings.align = "center"
            self._set_combo_data(self._align_combo, "center")

    def _update_color_button(self, button: QPushButton, color_hex: str):
        """按钮上直接显示当前颜色，省得用户去猜。"""
        # 深色背景上用白字，浅色背景上用黑字
        color = QColor(color_hex)
        text_color = "#000000" if color.lightness() > 140 else "#FFFFFF"
        button.setText(color_hex.upper())
        button.setStyleSheet(
            f"QPushButton {{ background:{color_hex}; color:{text_color};"
            f" padding:4px 10px; border:1px solid #666; border-radius:4px; }}"
        )

    # ------------------------------------------------------------------
    # 各控件的变化处理
    # ------------------------------------------------------------------
    def _on_font_changed(self, value: int):
        self.settings.font_scale = value / 100.0
        self._refresh_labels()
        self._on_change(self.settings)

    def _on_font_family_changed(self, field_name: str, font: QFont):
        """字体下拉框变化：把字体名写进设置。"""
        setattr(self.settings, field_name, font.family())
        self._on_change(self.settings)

    def _on_bg_changed(self, value: int):
        self.settings.bg_opacity = value
        self._refresh_labels()
        self._on_change(self.settings)

    def _on_layout_changed(self, _index: int):
        """单行 / 双行切换：立即重排。"""
        self.settings.layout_mode = self._layout_combo.currentData()
        self._refresh_labels()
        self._on_change(self.settings)

    def _on_align_changed(self, _index: int):
        self.settings.align = self._align_combo.currentData()
        self._on_change(self.settings)

    def _on_orientation_changed(self, _index: int):
        self.settings.orientation = self._orientation_combo.currentData() or "horizontal"
        self._on_change(self.settings)

    def _on_outline_toggled(self, checked: bool):
        self.settings.outline = bool(checked)
        self._on_change(self.settings)

    def _on_secondary_changed(self, _index: int):
        """副行内容三档切换：无 / 中文翻译 / 罗马音。"""
        self.settings.secondary_content = (
            self._secondary_combo.currentData() or "none")
        self._on_change(self.settings)

    def _on_auto_fetch_toggled(self, checked: bool):
        self.settings.auto_fetch = bool(checked)
        self._on_change(self.settings)

    def _on_top_toggled(self, checked: bool):
        """歌词置顶：和齿轮菜单同一项，立即生效。"""
        self.settings.always_on_top = bool(checked)
        self._on_change(self.settings)

    def _on_global_offset_changed(self, value: int):
        """整体时间补偿：改完立刻按新位置重算当前行。"""
        self.settings.global_offset_ms = int(value)
        self._on_change(self.settings)

    def _on_clean_cache_clicked(self):
        if self._on_clean_cache is not None:
            self._on_clean_cache()

    def _on_reset_data_clicked(self):
        if self._on_reset_data is not None:
            self._on_reset_data()

    def _pick_color(self, field_name: str):
        current = QColor(getattr(self.settings, field_name))
        color = QColorDialog.getColor(current, self, "选择颜色")
        if not color.isValid():
            return
        setattr(self.settings, field_name, color.name())   # name() 返回 #rrggbb
        self._refresh_labels()
        self._on_change(self.settings)

    # ------------------------------------------------------------------
    # 关闭即保存
    # ------------------------------------------------------------------
    def showEvent(self, event):
        """每次打开都恢复状态刷新（关闭时会停掉，避免后台空转）。"""
        self._status_timer.start()
        self._refresh_direct_status()
        super().showEvent(event)

    def done(self, result):
        """无论点右上角 X、按 Esc 还是其它方式关闭，都先保存再退出。

        以前把保存写在 closeEvent 里，但 Esc 走的是 reject() → done()，
        不会触发 closeEvent，导致设置窗口里改的内容没存盘。
        """
        self._status_timer.stop()
        self._on_commit(self.settings)
        super().done(result)
