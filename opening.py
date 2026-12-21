"""鏡牢開局。每次只回傳一個經畫面核對的操作。"""
from functools import lru_cache

import cv2

from ocr import read
from vision import ROOT, find, load_gray, match

ROAD = "share/mirror/road_to_mir/"
ZH = "zh_cn/mirror/road_to_mir/"


@lru_cache(None)
def mark(name):
    return load_gray(ROOT / "templates" / f"opening_{name}.png")


def visible(gray, name, x, y):
    """只接受原位置附近、亮度也相近的圖，排除彈窗背後變暗的按鈕。"""
    image = mark(name)
    h, w = image.shape
    area = gray[y-8:y+h+8, x-8:x+w+8]
    score, (cx, cy) = match(area, image)
    left, top = cx - w // 2, cy - h // 2
    return score >= 0.9 and cv2.absdiff(area[top:top+h, left:left+w], image).mean() < 15


def locate(gray, name, box, threshold=0.9):
    x, y, right, bottom = box
    pos = find(gray[y:bottom, x:right], name + ".png", threshold)
    if pos:
        return x + pos[0], y + pos[1]


def blessings(gray, color):
    # 已選的卡片左緣亮藍色。只接受這兩張，且升級按鈕仍是原始狀態。
    if not (visible(gray, "star1", 326, 278) and visible(gray, "star3", 918, 278)
            and visible(gray, "base1", 228, 499) and visible(gray, "base1", 823, 499)):
        return None
    selected = set()
    for i in range(10):
        x, y = 205 + 297 * (i % 5), 245 + 360 * (i // 5)
        blue = color[y:y+292, x:x+15, 0].mean()
        if blue > 110:
            selected.add(i)
        elif blue > 90:
            return None
    if selected - {0, 2}:
        return None
    if 0 not in selected:
        return [("選起始之星", (350, 307))]
    if 2 not in selected:
        return [("選星際旅行", (960, 305))]
    done = locate(gray, ROAD + "dreaming_star/dreaming_star_enter_assets", (1680, 935, 1915, 1055))
    return [("完成兩項基礎恩惠", (1790, 1006))] if done else None


def observe(gray):
    if visible(gray, "general", 1060, 247):
        return [("開啟泛用", (1100, 284))]
    if not visible(gray, "tab", 1060, 247):
        return None
    if visible(gray, "empty", 1560, 838) and visible(gray, "hospitality", 913, 439):
        return [("選盛情款待", (946, 470))]
    if visible(gray, "name1", 1390, 322):
        if visible(gray, "name2", 1390, 488):
            if (visible(gray, "pair", 1670, 835) and visible(gray, "price", 1697, 246)
                    and visible(gray, "digits", 1712, 251)):
                return [("選擇兩件觀測飾品（160 星芒）", (1615, 860))]
        elif visible(gray, "single", 1670, 835) and visible(gray, "needle", 409, 670):
            return [("選銳利的針與線", (447, 705))]
    return None


def next_step(gray, color, completed=()):
    if locate(gray, "share/mirror/theme_pack/feature_theme_pack_assets", (1730, 110, 1910, 250)):
        title = "".join(read(color[130:220, 745:1175]).txts or ()).replace(" ", "")
        if title != "选择1层主题卡包":
            return "未確認第 1 層", None
        hard = locate(gray, "share/mirror/theme_pack/hard_assets", (1200, 10, 1510, 120))
        normal = locate(gray, "share/mirror/theme_pack/normal_assets", (1200, 10, 1510, 120))
        if normal and not hard:
            return "第 1 層 NORMAL", None
        if hard and not normal and visible(gray, "floor1", 789, 145):
            return "第 1 層 HARD", [("切回 NORMAL", hard)]
        return "主題包難度未確認", None
    if visible(gray, "obtained", 787, 249) and visible(gray, "ok", 857, 774):
        if visible(gray, "gotpipe", 512, 350):
            return "開局取得飾品", [("收下煙斗", (955, 801))]
        if visible(gray, "gothospitality", 514, 350):
            return "開局取得飾品", [("收下盛情款待", (955, 801))]
        if visible(gray, "gotneedle", 514, 350):
            return "開局取得飾品", [("收下銳利的針與線", (955, 801))]
        return "開局取得飾品", None
    if visible(gray, "pay", 645, 494):
        if ("選擇兩件觀測飾品（160 星芒）" in completed
                and visible(gray, "amount", 811, 498) and visible(gray, "confirm", 1073, 720)):
            return "觀測費用", [("確認消耗 160 星芒", (1147, 744))]
        return "觀測費用", None
    if visible(gray, "observe", 216, 44):
        return "開局飾品觀測", observe(gray)
    if visible(gray, "cost", 839, 249):
        if "完成兩項基礎恩惠" not in completed or not visible(gray, "costlabel", 1153, 522):
            return "恩惠確認", None
        if visible(gray, "unchecked", 1100, 514) and visible(gray, "box", 1105, 519):
            if locate(gray, ROAD + "dreaming_star/select_star_confirm_assets", (970, 753, 1250, 845)):
                return "恩惠確認", [("確認不兌換經費", (1100, 801))]
        elif locate(gray, ROAD + "dreaming_star/convert_star_to_cost_assets", (1080, 490, 1180, 590)):
            return "恩惠確認", [("取消兌換經費", (1127, 540))]
        return "恩惠確認", None
    if visible(gray, "bonus", 206, 40):
        return "星之恩惠", blessings(gray, color)
    if visible(gray, "level", 681, 365) and visible(gray, "dim_team", 330, 162):
        confirm = locate(gray, ROAD + "level_confirm_assets", (980, 700, 1320, 795))
        return "隊伍等級警告", [("沿用隊伍", confirm)] if confirm else None
    if visible(gray, "entry", 776, 493):
        enter = locate(gray, ROAD + "enter_mirror_assets", (970, 680, 1320, 790))
        return "進入確認", [("確認進入西西弗之鏡", enter)] if enter else None
    if visible(gray, "team", 330, 162) and visible(gray, "faust", 575, 284):
        confirm = locate(gray, ZH + "select_team_confirm_assets", (1580, 810, 1860, 945), 0.85)
        return "鏡牢隊伍", [("確認目前隊伍", confirm)] if confirm else None
    if visible(gray, "fresh", 1610, 213) and visible(gray, "off", 1488, 498):
        enter = locate(gray, ZH + "enter_assets", (1510, 655, 1810, 830))
        return "鏡像迷宮", [("進入鏡牢", enter)] if enter else None
    mirror = locate(gray, "zh_cn/home/mirror_dungeons_assets", (480, 230, 820, 440))
    if mirror and locate(gray, "zh_cn/home/luxcavation_assets", (480, 90, 820, 260)):
        return "駕駛座", [("打開鏡像迷宮", mirror)]
    drive = locate(gray, "share/home/drive_assets", (1400, 910, 1540, 1040))
    if drive and locate(gray, "share/home/mail_assets", (1610, 115, 1750, 255)):
        return "大廳", [("打開駕駛座", drive)]
    poise = locate(gray, ZH + "poise_gift_assets", (435, 465, 650, 640))
    if poise and locate(gray, ZH + "sinking_gift_assets", (220, 465, 420, 640)):
        if locate(gray, ROAD + "activate_gift_search_off_assets", (1630, 195, 1800, 280)):
            return "開局飾品", [("開啟飾品觀測", (1715, 240))]
        if locate(gray, ROAD + "activate_gift_search_on_assets", (1630, 195, 1800, 280)):
            if visible(gray, "pipe", 1155, 313) and visible(gray, "one", 1508, 850):
                return "開局飾品", [("確認煙斗", (1580, 880))]
            if not visible(gray, "zero", 1510, 850):
                return "開局飾品", None
            pipe = locate(gray, ROAD + "select_init_gift/poise_ego_gift_1", (1150, 300, 1410, 490))
            if not pipe:
                return "開局飾品", [("選呼吸法", poise)]
            return "開局飾品", [("選煙斗", pipe)]
    return None, None
