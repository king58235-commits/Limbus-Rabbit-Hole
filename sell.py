"""商店售賣飾品：辨識畫面、挑可以賣的。只回傳判斷，點擊由 bot.py 的 run_sell 做。

使用者規則（2026-12-23）：經費不夠強化時可以賣飾品湊錢；四件 4 級目標、銳利的針與線、煙斗不賣，其他都能賣。
"""
import re

import cv2

import fuse
import synth
from enhance import BUTTONS, PLATE, same_gift
from ocr import read, read_line
from vision import find

OPEN = "share/mirror/shop/sell_gift_assets.png"
FUNDS = (1400, 120, 1680, 190)      # 選了飾品後可能變成「626 ▸ 676」，取第一個數字
COLUMN_X, COLUMN_STEP = 974, 137.6  # 欄距比合成畫面窄（12/23 shop4_auto_002）
TOP, BOTTOM = 375, 680              # 格子中心在這範圍內才完整看得到
POPUP = (950, 620, 1420, 800)       # 確認視窗的按鈕（沒看過，位置照 AALC 範本）
KEEP_NAMES = ("针与线", "烟斗")


def is_open(color):
    return "售卖" in read_line(color, (590, 110, 1330, 200))


def funds(color):
    x0, y0, x1, y1 = FUNDS
    found = re.search(r"\d+", " ".join(read(color[y0:y1, x0:x1]).txts or ()))
    return int(found.group()) if found else None


def sellable(color):
    """看得完整、可以賣的飾品 [(等級, 位置)]。"""
    gray = cv2.cvtColor(color, cv2.COLOR_BGR2GRAY)
    slots = synth.find_slots(color, COLUMN_X, COLUMN_STEP, top=320)
    return [(tier, point) for tier, point in slots
            if TOP <= point[1] <= BOTTOM and not fuse.label(gray, point, tier)]


def keep(name):
    """選到的飾品名稱是不能賣的（讀不到也當作不能賣）。"""
    if "针与线" in name and ("脏" in name or "污" in name):
        return False  # 2 級「脏污的针与线」可以賣
    return (not name or "?" in name or "？" in name or any(k in name for k in KEEP_NAMES)
            or any(same_gift(target, name) for target, *_ in synth.TARGETS))


def button(gray):
    return fuse.button(gray, BUTTONS)


def popup(gray):
    x0, y0, x1, y1 = POPUP
    for image in (fuse.CONFIRM, "share/mirror/shop/sell_gift_confirm_assets.png"):
        pos = find(gray[y0:y1, x0:x1], image, 0.85)
        if pos:
            return x0 + pos[0], y0 + pos[1]
    return None
