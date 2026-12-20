"""把 LimbusCompany 視窗內容區調成 1920x1080 並截一張圖。不會送出任何滑鼠或鍵盤輸入。"""
import ctypes
import struct
import sys
import time
import zlib
from ctypes import wintypes
from pathlib import Path

TITLE = "LimbusCompany"
WIDTH, HEIGHT = 1920, 1080

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
# 不設定的話，顯示縮放非 100% 時座標會偏掉
user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))

user32.FindWindowW.restype = wintypes.HWND
user32.GetDC.restype = wintypes.HDC
user32.GetDC.argtypes = [wintypes.HWND]
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteDC.argtypes = [wintypes.HDC]
gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
                            ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]


def find_window():
    hwnd = user32.FindWindowW(None, TITLE)
    if not hwnd:
        sys.exit(f"找不到視窗「{TITLE}」，請先開遊戲。")
    return hwnd


def client_size(hwnd):
    rect = wintypes.RECT()
    user32.GetClientRect(hwnd, ctypes.byref(rect))
    return rect.right, rect.bottom


def resize_client(hwnd, width, height):
    if user32.IsIconic(hwnd) or user32.IsZoomed(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        time.sleep(0.5)
    style = user32.GetWindowLongW(hwnd, -16)
    ex_style = user32.GetWindowLongW(hwnd, -20)
    rect = wintypes.RECT(0, 0, width, height)
    user32.AdjustWindowRectExForDpi(ctypes.byref(rect), style, False, ex_style,
                                    user32.GetDpiForWindow(hwnd))
    # NOZORDER | NOACTIVATE：只改位置與大小，不搶焦點
    ok = user32.SetWindowPos(hwnd, None, 0, 0, rect.right - rect.left,
                             rect.bottom - rect.top, 0x0004 | 0x0010)
    if not ok:
        err = ctypes.get_last_error()
        sys.exit(f"無法調整視窗（錯誤碼 {err}）。遊戲若以系統管理員執行，腳本也要。")


def capture_client(hwnd):
    """回傳 (寬, 高, BGRA bytes)。用 PrintWindow，視窗被遮住也能截。"""
    width, height = client_size(hwnd)
    screen = user32.GetDC(None)
    memory = gdi32.CreateCompatibleDC(screen)
    bitmap = gdi32.CreateCompatibleBitmap(screen, width, height)
    previous = gdi32.SelectObject(memory, bitmap)
    try:
        if not user32.PrintWindow(hwnd, memory, 0x1 | 0x2):  # CLIENTONLY | RENDERFULLCONTENT
            sys.exit("截圖失敗（PrintWindow）。")
        gdi32.SelectObject(memory, previous)
        # BITMAPINFOHEADER，高度取負值代表由上往下
        header = ctypes.create_string_buffer(
            struct.pack("<IiiHHIIiiII", 40, width, -height, 1, 32, 0, 0, 0, 0, 0, 0))
        pixels = ctypes.create_string_buffer(width * height * 4)
        if gdi32.GetDIBits(memory, bitmap, 0, height, pixels, header, 0) != height:
            sys.exit("讀取截圖像素失敗。")
        return width, height, pixels.raw
    finally:
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(memory)
        user32.ReleaseDC(None, screen)


def save_png(path, width, height, bgra):
    rgb = bytearray(width * height * 3)
    rgb[0::3], rgb[1::3], rgb[2::3] = bgra[2::4], bgra[1::4], bgra[0::4]
    stride = width * 3
    raw = b"".join(b"\0" + rgb[y * stride:(y + 1) * stride] for y in range(height))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    path.write_bytes(b"\x89PNG\r\n\x1a\n"
                     + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(raw, 6))
                     + chunk(b"IEND", b""))


def main():
    hwnd = find_window()
    print("調整前內容區：%dx%d" % client_size(hwnd))
    resize_client(hwnd, WIDTH, HEIGHT)
    time.sleep(2)  # 等遊戲重繪，也看它會不會把尺寸彈回去
    print("調整後內容區：%dx%d" % client_size(hwnd))
    out = Path(__file__).with_name("capture.png")
    width, height, pixels = capture_client(hwnd)
    save_png(out, width, height, pixels)
    print(f"已存檔：{out}（{width}x{height}）")


if __name__ == "__main__":
    main()
