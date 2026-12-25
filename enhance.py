"""商店強化：辨識畫面、找四件目標、讀花費。只回傳判斷，點擊由 bot.py 的 run_enhance 做。

使用者規則：明鏡止水、美感強化到 ++（呼吸石、沉淪石本來就不能強化，圖示是暗的）；確認視窗可直接選「++」，經費夠就按確認。
"""
import cv2

import synth
from fuse import text
from ocr import read_line, read_price
from vision import ROOT, find, load_gray, match

LIST = (950, 310, 1660, 760)        # 右側飾品清單
PLATE = (460, 265, 835, 400)        # 清單畫面左上的飾品名稱
RESULT_PLATE = (1190, 265, 1685, 400)  # 確認視窗右側「強化後」的名稱
FUNDS = (1470, 125, 1552, 185)
COST = (460, 745, 540, 800)
PLUS_COST = 300                     # 直接強化到 ++（明镜止水、美感都是，12/23 實測）
BUTTONS = (950, 830, 1420, 920)     # 右下「强化／确认」
OPEN = "share/mirror/shop/enhance_gifts_assets.png"
ENHANCE = "zh_cn/mirror/shop/power_up_assets.png"
CONFIRM = "zh_cn/mirror/shop/power_up_confirm_assets.png"


def button(gray, name):
    x0, y0, x1, y1 = BUTTONS
    pos = find(gray[y0:y1, x0:x1], name, 0.85)
    return (x0 + pos[0], y0 + pos[1]) if pos else None


def kind(gray, color):
    """回傳 'confirm' / 'list' / 'shop' / None。"""
    if button(gray, CONFIRM) and "进行强化" in read_line(color, (330, 740, 770, 805)):
        return "confirm"
    if button(gray, ENHANCE) and "强化" in read_line(color, (640, 110, 1280, 200)):
        return "list"
    if find(gray, OPEN, 0.88) and find(gray, "zh_cn/mirror/shop/leave_assets.png"):
        return "shop"
    return None


def targets(gray):
    """四件目標在清單裡的狀態：[(名稱, 中心或 None, 是否亮著)]。暗的不能強化。"""
    x0, y0, x1, y1 = LIST
    area = gray[y0:y1, x0:x1]
    out = []
    for name, _, image in synth.TARGETS:
        icon = synth.mark(image)
        score, (x, y) = match(area, icon)
        if score < 0.85:
            out.append((name, None, False))
            continue
        h, w = icon.shape
        top, left = max(y - h // 2, 0), max(x - w // 2, 0)
        ratio = area[top:top + h, left:left + w].mean() / icon.mean()
        out.append((name, (x + x0, y + y0), ratio > 0.7))
    return out


def same_gift(name, plate):
    """name 例如「骄慢残片（呼吸石）」，plate 例如「骄慢残片++」。"""
    plate = plate.rstrip("+")
    return bool(plate) and name.split("（")[0] == plate


def plus_button(gray):
    """「强化阶段」右邊的 ++，由文字位置推算。"""
    label = load_gray(ROOT / "templates" / "enhance_stage.png")
    score, (x, y) = match(gray[700:830, 1000:1700], label)
    return (x + 1000 + 386, y + 700) if score >= 0.85 else None


def cost_and_funds(color):
    return read_price(color, COST), read_price(color, FUNDS)
