"""主題卡包的挑選。"""
import re

import cv2

from ocr import read
from vision import match

# 樓層 -> 依優先順序的包名關鍵字（攻略的首選與備用）
WANTED = {
    1: ["赌徒", "遗忘", "钉与锤"],
    2: ["地狱鸡"],
    3: ["困惑", "当贯"],
    4: ["绝望"],
    5: ["2号线"],  # 只認 2 號線，3 號線是長線戰鬥
}
HARD_FLOORS = {5}
# 第 1 層的備用包要刷光次數還沒有賭徒才用
FIRST_CHOICE_ONLY_WHILE_REFRESHING = True
NAME_Y = (640, 730)  # 包名所在高度


def read_screen(color):
    """回傳 (樓層, [(包名, x 座標)], 剩餘刷新次數)。次數讀不到是 None，不能當成 0。"""
    result = read(color)
    floor, packs, refreshes = None, [], None
    for box, text in zip(result.boxes, result.txts or ()):
        x, y = box.mean(axis=0)
        title = re.search(r"选择(\d)层", text)
        if title:
            floor = int(title.group(1))
        elif NAME_Y[0] < y < NAME_Y[1]:
            packs.append((text, int(x)))
        counter = re.search(r"(\d)\s*/\s*\d$", text.strip())
        if counter and y < 110 and x > 1500:
            refreshes = int(counter.group(1))
    return floor, packs, refreshes


LIST_AREA = (860, 240, 1790, 800)  # 观测清單右半邊的卡包區
# (樓層, 包名關鍵字) -> 在清單裡固定的（第幾排, 左數第幾包），使用者 12/23 提供。用來核對名字
LIST_POSITION = {(2, "地狱鸡"): (2, 2), (3, "困惑"): (2, 5)}
COLUMN_X, COLUMN_STEP, ROW_STEP = 967, 176, 320  # 清單捲到最上面時的卡包間隔
PATCH_Y, NAME_AT = 422, 550  # 第一排卡包圖案的中心、名字的高度
PATCH_W, PATCH_H = 120, 80


def position_patch(floor, keyword, color):
    """清單在最上面時，剪下固定位置那一包的圖案；沒有指定位置的回傳 None。"""
    if (floor, keyword) not in LIST_POSITION:
        return None
    row, column = LIST_POSITION[floor, keyword]
    x, y = COLUMN_X + COLUMN_STEP * (column - 1), PATCH_Y + ROW_STEP * (row - 1)
    return color[y - PATCH_H // 2:y + PATCH_H // 2, x - PATCH_W // 2:x + PATCH_W // 2].copy()


def same_patch(patch, color, found):
    """找到的卡包，圖案是不是固定位置那一包。found 是 find_in_list 的結果。"""
    x, y = found[1][0], found[1][1] + 90 - (NAME_AT - PATCH_Y)
    top, left = max(y - PATCH_H // 2 - 15, 0), x - PATCH_W // 2 - 15
    area = color[top:y + PATCH_H // 2 + 15, left:x + PATCH_W // 2 + 15]
    if area.shape[0] < PATCH_H or area.shape[1] < PATCH_W:
        return False
    return match(cv2.cvtColor(area, cv2.COLOR_BGR2GRAY), cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY))[0] >= 0.7


def list_floor(color):
    """观测清單標題「观测第N阶层主题卡包」的樓層，讀不到回傳 None。"""
    found = re.search(r"第(\d)阶层", "".join(read(color[155:235, 225:1025]).txts or ()).replace(" ", ""))
    return int(found[1]) if found else None


def list_items(color):
    """观测清單目前看得到的字 [((x, y), 文字)]。"""
    x0, y0, x1, y1 = LIST_AREA
    result = read(color[y0:y1, x0:x1])
    return [(box.mean(axis=0) + (x0, y0), text.replace(" ", ""))
            for box, text in zip(result.boxes, result.txts or ())] if result.txts else []


CARD_ABOVE_NAME = 270  # 名字往上這麼高才是卡包的上緣


def hidden_top(keyword, color):
    """這個卡包的上半截有幾像素捲到畫面外了，完整看得到回傳 0。"""
    y = next((int(y) for (_, y), text in list_items(color) if keyword in text), None)
    return 0 if y is None else max(LIST_AREA[1] + CARD_ABOVE_NAME - y, 0)


def find_in_list(keyword, color):
    """观测清單目前看得到的這個卡包，回傳 (包名, 卡片位置)；沒有回傳 None。
    標着「无法选择」＝已經在外面的可選卡包裡（使用者 12/23），位置回傳 None。"""
    y0 = LIST_AREA[1]
    items = list_items(color)
    for (x, y), text in items:
        # 名字在卡片下緣，「无法选择」在上緣
        blocked = any("无法选" in other and abs(cx - x) < 80 and 0 < y - cy < 260
                      for (cx, cy), other in items)
        if keyword in text:
            return text, None if blocked else (int(x), max(int(y) - 90, y0 + 40))
    return None


def choose(floor, packs, refreshes):
    """回傳要選的 (包名, x)；None 代表應該刷新，或沒有可選的包。"""
    wanted = WANTED.get(floor, [])
    if refreshes != 0 and FIRST_CHOICE_ONLY_WHILE_REFRESHING:
        wanted = wanted[:1]
    for keyword in wanted:
        for name, x in packs:
            if keyword in name.replace(" ", ""):  # OCR 有時在數字後多空格
                return name, x
    return None
