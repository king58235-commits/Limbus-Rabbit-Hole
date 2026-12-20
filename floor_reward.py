"""樓層結算的「飾品 + 追加苦難」三選一。"""
import re

import cv2
import numpy as np

from ocr import read

GIFT_LABEL = "饰品"                 # 每張卡右上角的「获得E.G.O饰品」
CARD_HALF_WIDTH = 180
NAME_OFFSET = 120                   # 卡片中心在右上角標籤左邊多少
CURSE_TOP, CURSE_BOTTOM = 630, 825  # 苦難文字的高度範圍
BADGE_Y = (322, 343)                # 飾品等級羅馬數字


HP_LIMIT = 7.5  # 敵方體力上限增加在這個百分比以內可以接受


def curse_penalty(text, tier=1):
    """越大越該避開。使用者方針：敵人血越少越好，避開讓敵人受傷變少的苦難；
    體力只加一點點（HP_LIMIT 以內）不扣分，好拿 3、4 級飾品。"""
    text = text.replace(" ", "")
    # 敵人減傷 25% 以上很危險，使用者一般不選，比其他苦難都優先避開
    cut = re.search(r"受到的?伤害-(\d+(?:\.\d+)?)%", text)
    if cut and float(cut[1]) >= 25:
        return 3
    if "护盾" in text:
        return 2
    if "体力" in text or "生命" in text:
        percent = re.search(r"(?:体力|生命)上限\+?(\d+(?:\.\d+)?)%", text)
        if not percent or float(percent[1]) > HP_LIMIT:
            return 2
    defense = re.search(r"防御等级\+(\d+)", text)
    if "抗性" in text:
        return 1
    # 3、4 級飾品值得用敵方防禦 +1 來換
    if "防御等级" in text and not (tier >= 3 and defense and int(defense[1]) <= 1):
        return 1
    # 敵人減傷有兩種寫法：「受到的伤害-7.5%」和「伤害减少/降低」
    if re.search(r"受到的?伤害-", text) or ("伤害" in text and ("减少" in text or "降低" in text)):
        return 1
    return 0


def _runs(row):
    """一列像素裡有幾段連續的 True。"""
    return int(np.count_nonzero(np.diff(np.concatenate(([0], row.astype(np.int8)))) == 1))


def gift_tier(color, center_x):
    """數徽章的橘色直條。IV 的上緣是 3 段、下緣是 2 段。II 以上還沒用實際畫面驗證過。"""
    # 範圍放寬，文字位置偏幾個像素也切不到直條；圖示靠精確顏色排除
    crop = color[BADGE_Y[0]:BADGE_Y[1], center_x - 24:center_x + 30]
    blue, green, red = (crop[..., i].astype(int) for i in range(3))
    orange = (red > 230) & (green > 175) & (green < 215) & (blue < 45)
    rows = np.nonzero(orange.any(axis=1))[0]
    if len(rows) < 6:
        return 1
    top, bottom = _runs(orange[rows[2]]), _runs(orange[rows[-3]])
    if top == 3 and bottom == 2:
        return 4
    return bottom if 1 <= bottom <= 3 else 1


def read_cards(color):
    result = read(color)
    if result.txts is None:
        return []
    items = [(box.mean(axis=0), text) for box, text in zip(result.boxes, result.txts)]
    cards = []
    for (label_x, label_y), text in items:
        if not (GIFT_LABEL in text and text.startswith("获得") and label_y < 300):
            continue
        x = int(label_x) - NAME_OFFSET
        column = [t for (cx, cy), t in items
                  if abs(cx - x) < CARD_HALF_WIDTH and CURSE_TOP < cy < CURSE_BOTTOM]
        curse = " ".join(column)
        level = next((int(t[1:]) for t in column if t[:1] == "+" and t[1:].isdigit()), 9)
        tier = gift_tier(color, x)
        cards.append({"x": x, "curse": curse, "penalty": curse_penalty(curse, tier),
                      "tier": tier, "level": level,
                      "owned": any("已持有" in t and abs(cx - x) < CARD_HALF_WIDTH and cy < 300
                                   for (cx, cy), t in items)})
    return sorted(cards, key=lambda card: card["x"])


def is_selected(color, card):
    """選中的卡有橘色外框。實測：選中的卡左緣整欄是橘色（1.0），沒選中是 0。"""
    left = card["x"] - 195
    hsv = cv2.cvtColor(color[300:580, left:left + 35], cv2.COLOR_BGR2HSV)
    hue, sat, val = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    orange = (hue >= 8) & (hue <= 25) & (sat > 180) & (val > 200)
    return bool(orange.mean(axis=0).max() > 0.6)


def best_card(cards):
    """先避開壞苦難，再挑等級高的飾品。完全同分時取最左邊那張。"""
    return min(cards, key=lambda card: (card["penalty"], -card["tier"]))
