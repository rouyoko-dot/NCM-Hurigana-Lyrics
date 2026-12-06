# -*- coding: utf-8 -*-
"""
网易云「真实播放进度」直连（读进度 + 唯一一种写操作：跳转）。

背景：网易云不向 Windows 媒体会话（SMTC）上报播放进度（实测 position 恒为 0），
所以歌词同步一直靠秒表估算 —— 用户在客户端拖动进度条后就必然失准。
本模块换一条路：通过网易云自己的本地调试端口（127.0.0.1:9222）读取它界面上的
进度条数值，交给上层当"锚点"校正秒表。

边界（很重要，改代码时别破坏）：
- 只允许两种操作：① 读一个返回字符串的表达式（进度条 value/max、播放按钮的
  aria-label、React 里的歌曲 id）；② 选句窗点歌词跳转时，派发一次客户端自己的
  Redux 动作 playing/setPlayingPosition（和 Utatomo 的做法一致，客户端会自己处理
  定位与缓冲）。
  除 seek 以外不派发任何动作、不注册任何监听、不在页面里创建任何全局对象，
  绝不改动播放/暂停状态。
- 客户端必须带 --remote-debugging-port=9222 启动，否则端口连不上，
  本模块只报告"未连接"，上层自动退回原来的秒表逻辑。
- 不修改网易云的任何文件。

精度：进度条以"歌曲时长的千分之一"为一格（实测 272 秒的歌一格 0.272 秒），
所以读数误差在 ±0.15 秒量级。上层拿它当锚点，两次锚点之间仍用单调时钟插值，
避免台阶带来抖动。

线程模型：后台单独一个线程做网络读写，主线程只调用 sample() 读最新结果，
不会因为网络卡住界面。
"""

import base64
import json
import socket
import struct
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, replace

# 网易云调试端口只在本机回环上监听
CDP_HOST = "127.0.0.1"
CDP_PORT = 9222

SAMPLE_SECONDS = 0.25       # 正常读数间隔（和歌词条刷新同频）
RECONNECT_SECONDS = 5.0     # 连不上时的重试间隔（别频繁打端口）
CONNECT_TIMEOUT = 1.5       # 探测端口 / 建立连接的短超时
READ_TIMEOUT = 2.0          # 一次读数的最长等待

# 读表达式（只读）：返回一个 JSON 字符串，不写任何东西到页面。
# 数据来源是网易云底栏播放器：进度条 <input type="range"> 的 value/max 就是
# 当前位置/总时长（秒），播放按钮的 aria-label 为 "pause" 表示正在播放。
READ_EXPRESSION = r"""
(() => {
  try {
    const footer = document.querySelector('footer');
    const bar = footer ? footer.querySelector('input[type="range"]') : null;
    if (!bar) return JSON.stringify({ok: false, why: 'no_player'});
    const max = Number(bar.max);
    const val = Number(bar.value);
    if (!Number.isFinite(max) || max <= 0 || !Number.isFinite(val)) {
      return JSON.stringify({ok: false, why: 'no_player'});
    }
    const btn = document.querySelector('[data-testid="tid_playbar_play_btn"]');
    const img = btn ? btn.querySelector('[role="img"]') : null;
    const aria = img ? img.getAttribute('aria-label') : null;
    // 歌曲 id / 歌名：顺着进度条节点的 React fiber 往上找带 curTrack 的组件
    let id = '', name = '';
    try {
      const key = Object.keys(bar).find(k => k.startsWith('__reactFiber') || k.startsWith('__reactInternalInstance'));
      if (key) {
        let node = bar[key];
        for (let depth = 0; node && depth < 24; depth++, node = node.return) {
          const props = node.memoizedProps;
          if (props && props.curTrack) {
            id = String(props.curTrack.id || '');
            name = String(props.curTrack.name || '');
            break;
          }
        }
      }
    } catch (e) { /* 取不到 id 不影响只要进度 */ }
    return JSON.stringify({ok: true, max, val, aria, id, name,
      hidden: document.visibilityState === 'hidden'});
  } catch (e) {
    return JSON.stringify({ok: false, why: 'read_error', note: String(e && e.message || e)});
  }
})()
""".strip()

# 跳转表达式：唯一一种"写"操作。目标秒数由 Python 端替换掉 __TARGET_SECONDS__。
# 思路沿用 Utatomo（Cloudmusic-Lyrics-Singing）：不去改进度条，而是顺着进度条的
# React fiber 往上找到带 curTrack + dispatch 的播放器组件，直接派发客户端自己的
# Redux 动作 playing/setPlayingPosition —— 由客户端处理定位、缓冲和播放权限。
# 只改位置，不调用播放/暂停按钮，所以播放/暂停状态保持不变（暂停时停在该句）。
SEEK_EXPRESSION = r"""
(async () => {
  const want = __TARGET_SECONDS__;
  try {
    const footer = document.querySelector('footer');
    const input = footer ? footer.querySelector('input[type="range"]') : null;
    if (!input) return JSON.stringify({ok: false, why: 'no_player'});
    if (input.disabled) return JSON.stringify({ok: false, why: 'not_seekable'});
    const key = Object.keys(input).find(
      k => k.startsWith('__reactFiber') || k.startsWith('__reactInternalInstance'));
    if (!key) return JSON.stringify({ok: false, why: 'no_player'});
    let fiber = input[key];
    // 找 React 根，再校正一次 fiber（真实现场可能挂的是只读的 alternate）
    let root = fiber;
    while (root && root.return) root = root.return;
    if (root && root.stateNode && root.stateNode.current
        && root.stateNode.current !== root && fiber.alternate) {
      fiber = fiber.alternate;
    }
    let player = null;
    for (let depth = 0; fiber && depth < 24; depth++, fiber = fiber.return) {
      const props = fiber.memoizedProps;
      if (props && props.curTrack && typeof props.dispatch === 'function') {
        player = props;
        break;
      }
    }
    if (!player) return JSON.stringify({ok: false, why: 'no_player'});
    const max = Number(input.max);
    const seconds = Math.max(0, Math.min(
      Number.isFinite(max) && max > 0 ? max : want, want));
    // 客户端 3.x 的这个动作虽然叫 duration，实际接收的是"目标秒数"
    await player.dispatch({
      type: 'playing/setPlayingPosition',
      payload: {duration: seconds},
    });
    return JSON.stringify({ok: true, by: 'redux', value: seconds});
  } catch (e) {
    return JSON.stringify({ok: false, why: 'seek_error', note: String(e && e.message || e)});
  }
})()
""".strip()

# 状态码 → 给界面看的一句话
REASON_TEXT = {
    "off": "未启用",
    "connecting": "正在连接…",
    "no_port": "未连接：网易云没有以调试端口启动",
    "no_page": "已连上端口，但没找到播放器页面",
    "no_player": "没找到进度条（客户端可能还在启动，或版本不兼容）",
    "read_error": "读取失败",
    "ok": "已连接",
}


@dataclass
class ProgressSnapshot:
    """一次读数的结果（主线程只读，不会被后台线程改）。"""
    ok: bool = False
    reason: str = "off"
    position_ms: float = 0.0     # 客户端当前播放位置
    duration_ms: float = 0.0     # 歌曲总时长
    playing: bool = False        # 客户端是否在播放
    song_id: str = ""            # 客户端当前歌曲 id（用来识别切歌）
    title: str = ""              # 客户端当前歌名（用来交叉验证）
    hidden: bool = False         # 客户端页面是否处于隐藏（最小化到托盘）
    sampled_at: float = 0.0      # 这次成功读数的 monotonic 时刻
    changed_at: float = 0.0      # 位置最近一次变化的 monotonic 时刻（判冻结用）
    note: str = ""               # 失败原因细节（只进日志/调试面板）

    @property
    def reason_text(self) -> str:
        return REASON_TEXT.get(self.reason, self.reason)


class _CdpConnection:
    """最小可用的 CDP WebSocket 连接（只用标准库，不引入新依赖）。"""

    def __init__(self, ws_url: str):
        # ws://127.0.0.1:9222/devtools/page/xxxx
        rest = ws_url[5:]
        hostport, path = rest.split("/", 1)
        host, port = hostport.split(":")
        self._sock = socket.create_connection(
            (host, int(port)), timeout=CONNECT_TIMEOUT)
        key = base64.b64encode(bytes(range(16))).decode()
        request = (
            f"GET /{path} HTTP/1.1\r\n"
            f"Host: {hostport}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self._sock.sendall(request.encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise ConnectionError("调试端口没有响应握手")
            head += chunk
        status = head.split(b"\r\n", 1)[0].decode("latin1", "replace")
        if " 101 " not in status:
            raise ConnectionError(f"调试端口拒绝握手：{status}")
        self._next_id = 0

    # ---- 底层收发 ----
    def _read_exact(self, count: int) -> bytes:
        data = b""
        while len(data) < count:
            chunk = self._sock.recv(count - len(data))
            if not chunk:
                raise ConnectionError("调试端口已断开")
            data += chunk
        return data

    def _send_frame(self, payload: bytes, opcode: int = 0x1):
        """客户端发往服务端的帧必须加掩码。"""
        header = bytearray([0x80 | opcode])
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header += struct.pack(">H", length)
        else:
            header.append(0x80 | 127)
            header += struct.pack(">Q", length)
        mask = b"\x01\x02\x03\x04"
        header += mask
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self._sock.sendall(bytes(header) + masked)

    def _recv_message(self) -> str:
        chunks = []
        while True:
            first, second = self._read_exact(2)
            fin = first & 0x80
            opcode = first & 0x0F
            length = second & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._read_exact(8))[0]
            payload = self._read_exact(length) if length else b""
            if opcode == 0x8:          # 服务端要求关闭
                raise ConnectionError("调试端口主动关闭连接")
            if opcode == 0x9:          # ping → 回 pong
                self._send_frame(payload, 0xA)
                continue
            if opcode == 0xA:          # pong，忽略
                continue
            if opcode in (0x1, 0x0):   # 文本帧 / 续帧
                chunks.append(payload)
                if fin:
                    return b"".join(chunks).decode("utf-8", "replace")

    # ---- 对外 ----
    def evaluate(self, expression: str, await_promise: bool = False) -> dict:
        """执行一次页面表达式（读进度或 seek），返回 CDP 的原始响应。

        await_promise=True 时等待页面里的 Promise 完成再返回：
        seek 用的 async IIFE 会 await 客户端 dispatch，必须等它结束才知道结果。
        """
        self._next_id += 1
        message = {
            "id": self._next_id,
            "method": "Runtime.evaluate",
            "params": {
                "expression": expression,
                "returnByValue": True,
                # 不要求用户手势：纯读取，或客户端自己的播放定位动作
                "awaitPromise": await_promise,
            },
        }
        self._send_frame(json.dumps(message).encode("utf-8"))
        deadline = time.monotonic() + READ_TIMEOUT
        while True:
            remain = deadline - time.monotonic()
            if remain <= 0:
                raise TimeoutError("读取超时")
            self._sock.settimeout(remain)
            response = json.loads(self._recv_message())
            if response.get("id") == self._next_id:
                return response

    def close(self):
        try:
            self._sock.close()
        except Exception:
            pass


class NcmProgressProbe:
    """后台轮询网易云进度条，主线程随时 sample()。

    用法：
        probe = NcmProgressProbe()
        probe.set_active(True)    # 开启开关且程序已启动时调用
        snap = probe.sample()     # 立即返回，不卡界面
        probe.set_active(False)   # 关闭开关或停止程序时调用
    """

    def __init__(self, interval: float = SAMPLE_SECONDS):
        self.interval = interval
        self._lock = threading.Lock()
        self._active = threading.Event()
        self._stop = False
        self._conn = None
        self._snapshot = ProgressSnapshot(reason="off")
        self._last_position = None      # 上一次成功读到的位置（判"位置有没有变"）
        self._last_logged = ""          # 上一次打印过的状态，避免刷屏
        # 待执行的跳转目标（毫秒）。主线程只写这里，真正发 CDP 由后台线程做，
        # 避免两处同时用同一条 WebSocket 连接、也避免界面被网络等待卡住。
        self._seek_lock = threading.Lock()
        self._seek_target = None
        # 后台跳转的最近一次结果：主线程用 take_seek_result() 取走并提示用户
        self._seek_result = None
        self._thread = threading.Thread(
            target=self._thread_main, name="ncm-progress", daemon=True)
        self._thread.start()

    # ---- 对外 ----
    def set_active(self, active: bool):
        if active:
            self._active.set()
            # 立刻从"未启用"切到"正在连接"，避免前一两秒状态文字误导用户
            with self._lock:
                if not self._snapshot.ok and self._snapshot.reason in ("off", ""):
                    self._snapshot = ProgressSnapshot(reason="connecting")
        else:
            self._active.clear()

    def sample(self) -> ProgressSnapshot:
        with self._lock:
            return replace(self._snapshot)

    def seek(self, position_ms: float) -> bool:
        """请求客户端跳到指定位置（毫秒），立即返回是否已受理。

        只排队、不在这里发网络请求：主线程调用不会卡界面。
        返回 False 表示当前没连上（上层据此提示"无法跳转"）。
        不改播放/暂停状态：执行端派发客户端的定位动作，不点播放/暂停按钮。
        """
        with self._lock:
            if not self._snapshot.ok:
                return False
        with self._seek_lock:
            self._seek_target = max(0.0, float(position_ms))
        return True

    def take_seek_result(self):
        """取走最近一次跳转结果（没有就返回 None）。

        主线程在 refresh 里调用；结果里 ok=True/False、why 是失败原因、
        target_ms 是提交的目标位置。取走后清空，避免重复提示。
        """
        with self._seek_lock:
            result = self._seek_result
            self._seek_result = None
        return result

    def close(self):
        self._stop = True
        self._active.clear()

    # ---- 内部 ----
    def _log(self, text: str):
        """只在状态变化时打印，避免 250ms 一条刷屏。"""
        if text == self._last_logged:
            return
        self._last_logged = text
        print(f"[直连] {text}", flush=True)

    def _publish(self, snapshot: ProgressSnapshot):
        with self._lock:
            self._snapshot = snapshot
        self._log(f"{snapshot.reason_text}"
                  + (f"（{snapshot.note}）" if snapshot.note else ""))

    def _thread_main(self):
        while not self._stop:
            if not self._active.is_set():
                # 关掉开关就把连接释放掉，别占着客户端
                self._close_connection()
                with self._lock:
                    if self._snapshot.reason != "off":
                        self._snapshot = ProgressSnapshot(reason="off")
                self._last_logged = ""
                time.sleep(0.2)
                continue

            try:
                if self._conn is None:
                    self._conn = self._connect()
                # 先处理排队中的跳转，再读数：这样本轮读数就能拿到跳转后的新位置
                self._run_pending_seek()
                snapshot = self._read_once()
                self._publish(snapshot)
            except Exception as exc:
                self._close_connection()
                reason = self._describe_error(exc)
                self._publish(ProgressSnapshot(reason=reason, note=str(exc)))
                # 连不上就慢一点重试，别把客户端端口打满
                time.sleep(RECONNECT_SECONDS)
                continue

            time.sleep(self.interval)

    def _run_pending_seek(self):
        """把主线程排队的跳转真正发给客户端（只在后台线程调用）。

        失败只记录结果并打日志，不影响后续读数：连接坏了就关掉，下一轮自动重连。
        成功/失败都会写进 _seek_result，主线程下一拍取走给用户真实反馈。
        """
        with self._seek_lock:
            target = self._seek_target
            self._seek_target = None
        if target is None:
            return
        seconds = target / 1000.0
        expression = SEEK_EXPRESSION.replace(
            "__TARGET_SECONDS__", f"{seconds:.3f}")

        def finish(ok: bool, why: str = "", detail: str = ""):
            """记录结果并打一条日志（成功也记，方便排障）。"""
            with self._seek_lock:
                self._seek_result = {
                    "ok": ok, "why": why or detail,
                    "target_ms": target, "at": time.monotonic(),
                }
            if ok:
                print(f"[直连] 已跳转到 {seconds:.3f}s", flush=True)
            else:
                print(f"[直连] 跳转失败：{why or 'unknown'}"
                      + (f"（{detail}）" if detail else ""), flush=True)

        try:
            # 表达式是 async IIFE，要等客户端 dispatch 真正完成再判断结果
            response = self._conn.evaluate(expression, await_promise=True)
        except Exception as exc:
            self._close_connection()
            finish(False, "连接异常", str(exc))
            return
        result = response.get("result") or {}
        details = result.get("exceptionDetails")
        if details:
            finish(False, "页面执行出错", str(details.get("text") or ""))
            return
        value = (result.get("result") or {}).get("value")
        if not value:
            finish(False, "没有返回结果")
            return
        try:
            data = json.loads(value)
        except Exception:
            finish(False, "返回值无法解析", str(value)[:120])
            return
        if not data.get("ok"):
            note = data.get("note") or ""
            finish(False, str(data.get("why") or "unknown"), note)
            return
        finish(True)

    def _describe_error(self, exc: Exception) -> str:
        text = str(exc)
        if isinstance(exc, ConnectionError) and "页面" in text:
            return "no_page"
        if isinstance(exc, (urllib.error.URLError, ConnectionRefusedError)):
            return "no_port"
        if "no_player" in text:
            return "no_player"
        return "read_error"

    def _close_connection(self):
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def _connect(self) -> _CdpConnection:
        """请求 /json/list 找到播放器页面，再建立 WebSocket 连接。"""
        url = f"http://{CDP_HOST}:{CDP_PORT}/json/list"
        with urllib.request.urlopen(url, timeout=CONNECT_TIMEOUT) as response:
            targets = json.loads(response.read().decode("utf-8", "replace"))
        page = None
        for item in targets:
            if item.get("type") == "page" and "orpheus://" in (item.get("url") or ""):
                page = item
                break
        if page is None:
            raise ConnectionError("没有找到网易云播放器页面")
        return _CdpConnection(page["webSocketDebuggerUrl"])

    def _read_once(self) -> ProgressSnapshot:
        """读一次。返回的快照里 changed_at 用来判断"读数是不是冻住了"。"""
        response = self._conn.evaluate(READ_EXPRESSION)
        result = response.get("result") or {}
        details = result.get("exceptionDetails")
        if details:
            raise RuntimeError(f"页面执行出错：{details.get('text')}")
        value = (result.get("result") or {}).get("value")
        if not value:
            raise RuntimeError("页面没有返回读数")

        data = json.loads(value)
        if not data.get("ok"):
            why = data.get("why") or "no_player"
            raise RuntimeError("no_player" if why == "no_player" else why)

        now = time.monotonic()
        position_ms = float(data["val"]) * 1000.0
        duration_ms = float(data["max"]) * 1000.0
        changed_at = now
        if self._last_position is not None:
            if abs(position_ms - self._last_position) > 1.0:
                changed_at = now
            else:
                with self._lock:
                    changed_at = self._snapshot.changed_at or now
        self._last_position = position_ms

        return ProgressSnapshot(
            ok=True,
            reason="ok",
            position_ms=position_ms,
            duration_ms=duration_ms,
            # 播放按钮显示"暂停"图标（aria-label = pause）时说明正在播
            playing=(data.get("aria") == "pause"),
            song_id=str(data.get("id") or ""),
            title=str(data.get("name") or ""),
            hidden=bool(data.get("hidden")),
            sampled_at=now,
            changed_at=changed_at,
        )
