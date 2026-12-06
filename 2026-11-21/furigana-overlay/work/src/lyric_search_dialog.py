# -*- coding: utf-8 -*-
"""手动联网搜词窗口：让用户自己搜、自己选正确的歌词。

为什么需要它：
自动匹配依靠"歌名 + 歌手 + 专辑 + 时长"猜投稿，遇到同名投稿、翻唱、
标题被改写的歌时仍可能猜错。这里把搜索结果原样列出来，由用户点选，
点中的那一条会被下载并按当前播放的歌曲名保存，以后切歌回来直接命中。

界面只做三件事：输入关键词、展示候选、返回选中项；下载与落盘由 main 负责。
"""

import threading

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
)

import netease_lyrics


def _fmt_duration(ms: int) -> str:
    """把毫秒变成 3:07 这种时长，方便用户核对是不是同一版。"""
    try:
        total = int(ms or 0) // 1000
    except (TypeError, ValueError):
        total = 0
    return f"{total // 60}:{total % 60:02d}" if total > 0 else "—"


class LyricSearchDialog(QDialog):
    """搜索结果选择框（非阻塞式下载，搜索在后台线程跑）。"""

    # 后台线程搜完把结果送回主线程（Qt 信号跨线程自动排队，界面不会卡）
    results_ready = Signal(object, str)

    def __init__(self, keyword: str = "", parent=None):
        super().__init__(parent)
        self.setWindowTitle("联网搜词")
        # 歌词条是置顶悬浮窗，搜词窗口必须也置顶并压到它上面，
        # 否则输入框会被歌词条挡住点不到。
        # 用「置顶 + 非模态」而不是 exec() 的应用级模态：
        # 模态会把歌词条禁用，点它不生效还响系统提示音（和重启确认框那次同一个坑）。
        self.setWindowFlags(
            Qt.WindowType.Dialog | Qt.WindowType.WindowStaysOnTopHint)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.resize(640, 440)
        self._rows = []
        self._thread = None

        root = QVBoxLayout(self)

        tip = QLabel("输入歌名或关键词进行搜索。")
        tip.setWordWrap(True)
        root.addWidget(tip)

        row = QHBoxLayout()
        self.edit = QLineEdit(keyword or "")
        self.edit.setPlaceholderText("歌名或「歌名 歌手」")
        self.edit.returnPressed.connect(self.start_search)
        self.btn_search = QPushButton("搜索")
        self.btn_search.clicked.connect(self.start_search)
        row.addWidget(self.edit, 1)
        row.addWidget(self.btn_search)
        root.addLayout(row)

        self.list = QListWidget()
        self.list.setAlternatingRowColors(True)
        self.list.itemDoubleClicked.connect(lambda _item: self._accept_current())
        root.addWidget(self.list, 1)

        self.status = QLabel("")
        self.status.setWordWrap(True)
        root.addWidget(self.status)

        bottom = QHBoxLayout()
        bottom.addStretch(1)
        self.btn_cancel = QPushButton("取消")
        self.btn_cancel.clicked.connect(self.reject)
        self.btn_ok = QPushButton("使用")
        self.btn_ok.setEnabled(False)
        self.btn_ok.clicked.connect(self._accept_current)
        bottom.addWidget(self.btn_cancel)
        bottom.addWidget(self.btn_ok)
        root.addLayout(bottom)

        self.list.currentItemChanged.connect(
            lambda item, _prev: self.btn_ok.setEnabled(item is not None))
        self.results_ready.connect(self._on_results)

        # 打开就自动搜一次，省得用户再点一下；关键词为空则等用户输入
        if (keyword or "").strip():
            QTimer.singleShot(0, self.start_search)

    def start_search(self):
        """点「搜索」或回车：关键词为空就提示，否则起后台线程。"""
        if self._thread is not None and self._thread.is_alive():
            return
        keyword = self.edit.text().strip()
        if not keyword:
            self.status.setText("请输入歌名或关键词")
            return
        self.btn_search.setEnabled(False)
        self.btn_ok.setEnabled(False)
        self.list.clear()
        self._rows = []
        self.status.setText("搜索中…")
        self._thread = threading.Thread(
            target=self._work, args=(keyword,), daemon=True)
        self._thread.start()

    def _work(self, keyword: str):
        """后台线程：只发请求，结果通过信号送回主线程。"""
        try:
            rows = netease_lyrics.search_candidates(keyword, limit=20)
            error = ""
        except Exception as exc:   # 网络/接口异常都在这里转成可读提示
            rows = []
            error = f"搜索失败：{exc}"
            hint = netease_lyrics.network_error_hint(exc)
            if hint:
                error = f"{error}\n{hint}"
        try:
            # 窗口可能已经被用户关掉：emit 失败只说明没人接收，忽略即可
            self.results_ready.emit(rows, error)
        except RuntimeError:
            pass

    def _on_results(self, rows, error: str):
        """主线程：把候选填进列表。"""
        self.btn_search.setEnabled(True)
        self._rows = list(rows or [])
        self.list.clear()
        if error:
            self.status.setText(error)
            return
        if not self._rows:
            self.status.setText("无搜索结果，请调整关键词")
            return
        for row in self._rows:
            text = (
                f"{row.get('name') or '—'}  —  {row.get('artists') or '未知歌手'}\n"
                f"专辑：{row.get('album') or '—'}    时长：{_fmt_duration(row.get('duration_ms'))}"
            )
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, row)
            self.list.addItem(item)
        self.list.setCurrentRow(0)
        self.status.setText(f"共 {len(self._rows)} 条结果")

    def _accept_current(self):
        if self.selected_song() is None:
            return
        self.accept()

    def selected_song(self):
        """返回用户选中的候选字典；没选返回 None。"""
        item = self.list.currentItem()
        if item is None:
            return None
        return item.data(Qt.ItemDataRole.UserRole)
