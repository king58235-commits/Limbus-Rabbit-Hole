"""商店合成：辨識畫面、挑材料、決定關鍵詞。只回傳判斷，點擊由 bot.py 的 run_synth 做。

使用者規則（2026-12-22）：
- 目標四件（呼吸石、沉淪石、明鏡止水、美感）缺哪件就合哪件，選對應關鍵詞
- 4 級：2 件 3 級 + 1 件 2 級
- 材料不夠：優先用 3 件 2 級合成 3 級，關鍵詞隨便；1 級可以當材料
- 「銳利的針與線」「煙斗」不能當材料
- 抽到非目標 4 級：先停下（4 級可當材料，但配方使用者還沒示範）
"""
import cv2

import synth
from ocr import read
from vision import find

TARGET_KEYWORD = {"呼吸法": "poise", "沉沦": "sinking"}
ANY_KEYWORD = "呼吸法"  # 合成 3 級／2 級時關鍵詞隨便
PRED_BOX = (425, 672, 740, 728)  # 「預期結果」那一列
KEYWORD_DIR = "share/mirror/shop/keyword/keyword_"
CONFIRM = "share/mirror/shop/fuse_gift_confirm_assets.png"


def text(color, box):
    x0, y0, x1, y1 = box
    return "".join(read(color[y0:y1, x0:x1]).txts or ()).replace(" ", "")


def kind(gray, color):
    """回傳 'result' / 'confirm' / 'keyword' / 'main' / 'shop' / None。"""
    if "获得" in text(color, (600, 235, 1300, 315)):
        return "result"
    if "是否合成" in text(color, (700, 730, 1250, 795)):
        return "confirm"
    title = text(color, (590, 110, 1330, 190))
    if "关键词" in title:
        return "keyword"
    if "合成E.G.O" in title:
        return "main"
    if find(gray, "share/mirror/shop/fuse_gift_assets.png", 0.88) and find(gray, "zh_cn/mirror/shop/leave_assets.png"):
        return "shop"
    return None


def decide(color):
    """回傳 (動作, 說明, 要放的格子, 關鍵詞)。動作：iv / make3 / make2 / done / stop。"""
    gray = cv2.cvtColor(color, cv2.COLOR_BGR2GRAY)
    slots = synth.find_slots(color)
    owned, materials = set(), {1: [], 2: [], 3: []}
    other_iv = 0
    for tier, center in slots:
        if any(synth.slot_has(gray, center, image, 0.85) for image in synth.PROTECTED.values()):
            continue
        if tier == 4:
            hit = [n for n, _, image in synth.TARGETS if synth.slot_has(gray, center, image)]
            owned.update(hit)
            other_iv += not hit
        elif tier in materials:
            materials[tier].append(center)
    have = {t: len(v) for t, v in materials.items()}
    info = f"III {have[3]}、II {have[2]}、I {have[1]}，已有目標：{'、'.join(sorted(owned)) or '無'}"
    missing = [(n, keyword) for n, keyword, _ in synth.TARGETS if n not in owned]
    if not missing:
        return "done", "四件目標都有了。" + info, [], None
    name, keyword = missing[0]
    if have[3] >= 2 and have[2] >= 1:
        return "iv", f"缺 {name}，用 2 件 III + 1 件 II。{info}", materials[3][:2] + materials[2][:1], keyword
    if have[2] >= 3:
        return "make3", f"缺 {name}，材料不夠，先用 3 件 II 合成 III。{info}", materials[2][:3], ANY_KEYWORD
    if have[1] >= 3:
        return "make2", f"缺 {name}，材料不夠，用 3 件 I 合成 II。{info}", materials[1][:3], ANY_KEYWORD
    return "stop", f"缺 {name}，材料不夠（II 少於 3、I 少於 3），停下。{info}", [], None


def predicted_tier(color):
    """預期結果那列最前面的等級，I/II/III/IV；讀不到回傳 None。"""
    words = read(color[PRED_BOX[1]:PRED_BOX[3], PRED_BOX[0]:PRED_BOX[2]]).txts or ()
    if not words:
        return None
    first = words[0].replace(" ", "").upper().replace("L", "I").replace("1", "I")
    if first in ("I", "II", "III", "IV"):
        return first
    return None


EXPECT = {"iv": "IV", "make3": "III", "make2": "II"}


def keyword_point(gray, keyword):
    """關鍵詞視窗裡該關鍵詞圖示的位置。"""
    return find(gray, f"{KEYWORD_DIR}{TARGET_KEYWORD[keyword]}.png", 0.9)


def button(gray, box):
    """在 box=(x0,y0,x1,y1) 裡找「合成／确认」那種打勾按鈕，回傳絕對座標。"""
    x0, y0, x1, y1 = box
    pos = find(gray[y0:y1, x0:x1], CONFIRM, 0.85)
    return (x0 + pos[0], y0 + pos[1]) if pos else None


def result_name(color):
    return text(color, (480, 630, 750, 710))
