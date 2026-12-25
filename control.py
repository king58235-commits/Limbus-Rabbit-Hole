"""滑鼠與鍵盤操作。用真實的滑鼠鍵盤，遊戲必須在最前面。"""
import ctypes
import sys
import time
from ctypes import wintypes

import status
import window_capture as win

user32 = win.user32


idle = time.sleep  # 等待時用的函式；bot.py 換成會檢查停止鈕的版本


def require_ready(hwnd):
    """遊戲不在最前面就不動作，避免點到其他程式；等使用者切回遊戲再繼續。"""
    if user32.GetForegroundWindow() == hwnd:
        return
    print("遊戲不在最前面，暫停中。點一下遊戲視窗就會繼續。")
    status.send("paused", True)
    while user32.GetForegroundWindow() != hwnd:
        if not user32.IsWindow(hwnd):
            sys.exit("遊戲視窗不見了，停止。")
        idle(0.3)
    idle(0.5)
    print("回到遊戲，繼續")
    status.send("paused", False)


def move_to(hwnd, x, y):
    point = wintypes.POINT(int(x), int(y))
    user32.ClientToScreen(hwnd, ctypes.byref(point))
    user32.SetCursorPos(point.x, point.y)
    user32.mouse_event(0x0001, 0, 0, 0, 0)  # 拖曳時遊戲要收得到移動


def button_down(hwnd):
    require_ready(hwnd)
    user32.mouse_event(0x0002, 0, 0, 0, 0)


def button_up(hwnd):
    user32.mouse_event(0x0004, 0, 0, 0, 0)


def wheel(hwnd, notches):
    """滾輪，負數往下。游標要先移到要捲的區域上。"""
    require_ready(hwnd)
    user32.mouse_event(0x0800, 0, 0, ctypes.c_ulong(notches * 120 & 0xFFFFFFFF), 0)


def tap_key(hwnd, key):
    require_ready(hwnd)
    scan = user32.MapVirtualKeyW(key, 0)
    user32.keybd_event(key, scan, 0, 0)
    time.sleep(0.08)
    user32.keybd_event(key, scan, 0x0002, 0)
