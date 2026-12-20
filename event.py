"""事件選項的挑選。"""
import re

import cv2

from ocr import engine, read

OPTION_LEFT = 1040   # 選項框在畫面右半邊
OPTION_TOP = 240
LINE_GAP = 70        # 兩行文字相距超過這個距離就是不同選項
NUMBERS = {"一": 1, "两": 2, "二": 2, "三": 3}


RIGHT_HALF = (1000, 150, 1800, 880)  # 選項和判定面板的範圍 (x0, y0, x1, y1)


def read_panel(color):
    """辨識右半邊面板，回傳 [(中心座標（整張圖）, 文字)]。"""
    x0, y0, x1, y1 = RIGHT_HALF
    result = read(color[y0:y1, x0:x1])
    if result.txts is None:
        return []
    return [(box.mean(axis=0) + (x0, y0), text) for box, text in zip(result.boxes, result.txts)]


def read_options(items):
    """回傳 [(整個選項的文字, 中心座標)]，由上到下。沒有「选项」標題就回傳空清單。"""
    if not any(text.strip() == "选项" for _, text in items):
        return []
    lines = sorted(((x, y, t) for (x, y), t in items if x > OPTION_LEFT and y > OPTION_TOP
                    and y < 880), key=lambda line: line[1])
    groups = []
    for x, y, text in lines:
        if groups and y - groups[-1][-1][1] < LINE_GAP:
            groups[-1].append((x, y, text))
        else:
            groups.append([(x, y, text)])
    return [(" ".join(t for _, _, t in group),
             (1390, int(sum(y for _, y, _ in group) / len(group)))) for group in groups]


def has_fight(text):
    # 文字辨識會認錯字（實際遇過「战斗胜利后」讀成「战让胜利后」），
    # 所以多比幾種特徵，任一符合就當作戰鬥
    return bool(re.search(r"战\s*斗|交\s*战|胜\s*利\s*后|战.{0,2}胜|[进開开]入?.?战", text))


def has_cost(text):
    hurt = re.search(r"(理智|体力|生命)[^，。]*(减少|降低|扣|-)|(失去|减少|扣除|消耗)[^，。]*(理智|体力|经费|饰品)", text)
    return bool(hurt)


def gift_count(text):
    if "饰品" not in text:
        return 0
    counts = [int(n) if n.isdigit() else NUMBERS[n]
              for n in re.findall(r"(\d+|[一两二三])件", text)]
    return sum(counts) or 1


def is_uncertain(text):
    """不保證拿得到：要判定、看後續選項或有機率。"""
    return "判定" in text or "后续" in text or "概率" in text or "%" in text


def best_option(options):
    """使用者規則：不選戰鬥（判定可以，但排在直接拿之後）；有給飾品的優先（直接拿 > 要判定），其次沒代價，
    再其次呼吸/沉淪飾品、件數多，最後取第一個。

    沒有可自動選的選項時回傳 None。"""
    usable = [(index, text, point) for index, (text, point) in enumerate(options)
              if not has_fight(text)]
    if not usable:
        return None
    return min(usable, key=lambda o: (
        gift_count(o[1]) == 0, is_uncertain(o[1]), has_cost(o[1]),
        not ("呼吸" in o[1] or "沉沦" in o[1]), -gift_count(o[1]), o[0]))


CHECK_LEVELS = {"极低": 1, "低": 2, "一般": 3, "高": 4, "极高": 5}
LABEL_Y = (905, 955)  # 罪人頭像上方的成功率標籤
PORTRAIT_Y = 985
SINNER_FIRST_X, SINNER_STEP = 117, 104  # 12 人出戰時頭像的水平位置


def best_checker(color, items):
    """判定畫面：回傳 (標籤, 要點的頭像座標)；不是判定畫面回傳 None。"""
    if not any("进行判定" in text for _, text in items):
        return None
    # 整張圖一起讀會漏掉部分小標籤，把那一列單獨放大再讀
    row = cv2.resize(color[LABEL_Y[0]:LABEL_Y[1]], None, fx=2, fy=2,
                     interpolation=cv2.INTER_CUBIC)
    labels = []
    for x in range(SINNER_FIRST_X, SINNER_FIRST_X + 12 * SINNER_STEP, SINNER_STEP):
        cell = row[:, (x - 48) * 2:(x + 48) * 2]
        found = engine()(cell, use_det=False, use_cls=False)
        text = "".join(found.txts or ()).strip()
        if text in CHECK_LEVELS:
            labels.append((CHECK_LEVELS[text], -x, text))
    if not labels:
        return None
    _, negative_x, label = max(labels)
    return label, (-negative_x, PORTRAIT_Y)
