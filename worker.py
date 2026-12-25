"""GUI 在背景啟動的腳本本體：跑 bot.main()，把進度和停止原因傳回 GUI。"""
import ctypes
import io
import msvcrt
import os
import sys
import threading
import time
import traceback
from ctypes import wintypes

import status
from paths import DATA

STOPS = DATA / "停止紀錄"
KEEP_STOPS = 10


def listen():
    """GUI 從標準輸入傳指令。GUI 不見了也停。

    不能直接卡著等輸入：Windows 上有執行緒正在讀標準輸入時，其他執行緒載入 DLL 會跟著卡住
    （12/25 實機：按開始後一直沒動作）。所以先看有沒有東西，有才讀。
    """
    peek = ctypes.WinDLL("kernel32").PeekNamedPipe
    peek.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
                     ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    pipe, waiting, rest = msvcrt.get_osfhandle(0), wintypes.DWORD(), b""
    while peek(pipe, None, 0, None, ctypes.byref(waiting), None):
        if waiting.value:
            *lines, rest = (rest + os.read(0, waiting.value)).split(b"\n")
            for word in (line.strip().decode() for line in lines):
                if word == "stop":
                    status.stop_now = True
                elif word in ("after on", "after off"):
                    status.stop_after_round = word == "after on"
        time.sleep(0.1)
    status.stop_now = True


def keep_shot():
    """異常停止時留下當時的畫面，只保留最近幾次。回傳檔案路徑，失敗回傳 None。"""
    try:
        import bot
        import cv2
        STOPS.mkdir(exist_ok=True)
        width, height, raw = bot.win.capture_client(bot.win.find_window())
        image = bot.np.frombuffer(raw, bot.np.uint8).reshape(height, width, 4)[..., :3]
        path = STOPS / time.strftime("%Y-%m-%d_%H%M%S.png")
        cv2.imencode(".png", image)[1].tofile(path)
        for old in sorted(STOPS.glob("*.png"))[:-KEEP_STOPS]:
            old.unlink()
            old.with_suffix(".txt").unlink(missing_ok=True)
        return str(path)
    except (Exception, SystemExit):
        return None


def use_pipes():
    """視窗版 EXE 沒有終端機，要自己接上 GUI 給的管線，並開始等指令。"""
    sys.stdout = io.TextIOWrapper(os.fdopen(1, "wb", 0), encoding="utf-8", errors="replace", write_through=True)
    sys.stderr = sys.stdout
    threading.Thread(target=listen, daemon=True).start()


def check(files):
    """自我檢查（--check 截圖...）：只讀圖片，確認打包後的模型、範本、文字辨識都能用，不碰遊戲。"""
    use_pipes()
    import tempfile
    from pathlib import Path

    import bot
    import cv2
    spare = Path(tempfile.mkdtemp())
    bot.FLOOR_FILE, bot.floor_map.FILE = spare / "floor.txt", spare / "map.json"
    for name in files:
        color = cv2.imdecode(bot.np.fromfile(name, bot.np.uint8), 1)
        title, actions = bot.recognize(cv2.cvtColor(color, cv2.COLOR_BGR2GRAY), color)
        print(f"{Path(name).name}：{title}，{[label for label, _ in actions or ()]}，"
              f"合成畫面 {bot.fuse.kind(cv2.cvtColor(color, cv2.COLOR_BGR2GRAY), color)}，"
              f"加成 {bot.team_swap.team_bonuses(color)[:3]}")
    print("檢查完成")


def main():
    use_pipes()
    status.enabled = True
    kind, reason = "error", ""
    try:
        import bot
        sys.argv = ["bot.py", "--live", "--loop"]
        bot.main()
        kind, reason = "done", "跑完了"
    except status.UserStop:
        kind, reason = "user", "手動停止"
    except status.Finished as stop:
        kind, reason = "done", str(stop)
    except SystemExit as stop:
        reason = str(stop)
    except BaseException as error:
        print(traceback.format_exc())
        reason = f"程式出錯：{type(error).__name__}：{error}"
    status.send("stopped", {"kind": kind, "reason": reason, "shot": keep_shot() if kind == "error" else None})
    sys.stdout.flush()
    os._exit(0)  # 不等其他執行緒收尾
