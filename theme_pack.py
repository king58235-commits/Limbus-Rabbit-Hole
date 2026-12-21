"""主題卡包的挑選。"""
import re

from ocr import read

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
    """回傳 (樓層, [(包名, x 座標)], 剩餘刷新次數)。"""
    result = read(color)
    floor, packs, refreshes = None, [], 0
    for box, text in zip(result.boxes, result.txts or ()):
        x, y = box.mean(axis=0)
        title = re.search(r"选择(\d)层", text)
        if title:
            floor = int(title.group(1))
        elif NAME_Y[0] < y < NAME_Y[1]:
            packs.append((text, int(x)))
        counter = re.fullmatch(r"(\d)/\d", text.strip())
        if counter and y < 110:
            refreshes = int(counter.group(1))
    return floor, packs, refreshes


LIST_AREA = (860, 240, 1790, 800)  # 观测清單右半邊的卡包區


def find_in_list(floor, color):
    """观测清單目前看得到的目標卡包，回傳 (包名, 卡片位置)；沒有回傳 None。"""
    x0, y0, x1, y1 = LIST_AREA
    result = read(color[y0:y1, x0:x1])
    items = [(box.mean(axis=0) + (x0, y0), text.replace(" ", ""))
             for box, text in zip(result.boxes, result.txts or ())] if result.txts else []
    for keyword in WANTED.get(floor, []):
        for (x, y), text in items:
            # 名字在卡片下緣；标着「无法选择」的不能點
            blocked = any("无法" in other and abs(cx - x) < 80 and 0 < y - cy < 260
                          for (cx, cy), other in items)
            if keyword in text and not blocked:
                return text, (int(x), max(int(y) - 90, y0 + 40))
    return None


def choose(floor, packs, refreshes):
    """回傳要選的 (包名, x)；None 代表應該刷新，或沒有可選的包。"""
    wanted = WANTED.get(floor, [])
    if refreshes and FIRST_CHOICE_ONLY_WHILE_REFRESHING:
        wanted = wanted[:1]
    for keyword in wanted:
        for name, x in packs:
            if keyword in name.replace(" ", ""):  # OCR 有時在數字後多空格
                return name, x
    return None
