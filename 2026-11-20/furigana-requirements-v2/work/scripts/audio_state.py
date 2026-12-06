# -*- coding: utf-8 -*-
"""只读检测：各进程的音频会话状态与峰值，用来判断"是否真的在出声"。
AudioSessionState: 0=Inactive(停了) 1=Active(正在出声) 2=Expired(已过期)
"""
from pycaw.pycaw import AudioUtilities

def main():
    sessions = AudioUtilities.GetAllSessions()
    print(f"音频会话数 = {len(sessions)}")
    for s in sessions:
        name = "-"
        pid = "-"
        try:
            if s.Process is not None:
                name = s.Process.name()
                pid = s.Process.pid
        except Exception:
            pass
        try:
            state = int(s.State)
        except Exception:
            state = -1
        label = {0: "Inactive(未出声)", 1: "Active(正在出声)", 2: "Expired"}.get(state, "?")
        print(f"  pid={pid:<7} {name:<24} state={state} {label}")

if __name__ == "__main__":
    main()
