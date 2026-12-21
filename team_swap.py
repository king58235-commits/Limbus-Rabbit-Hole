"""開局換人：把星芒加成不是 +5 的隊員，換成同一位罪人的第一張 +5 人格。

編隊頁的 +5 是青色，其他加成是黃色；人格清單頁的 +5 沒有青色，改用 OCR 讀數字。
浮士德（第 2 格）固定不換。
"""
import re

import cv2

import opening
from ocr import engine

FAUST_SLOT = 1  # 編隊頁第 2 格


def _cyan(color, box):
    x, y, right, bottom = box
    a = color[y:bottom, x:right].astype(int)
    mask = (a[:, :, 2] < 170) & (a[:, :, 1] > 170) & (a[:, :, 0] > 170) & (abs(a[:, :, 0] - a[:, :, 1]) < 60)
    return int(mask.sum())


def team_slots(color):
    """編隊頁 12 格：回傳 (格號, 點擊座標, 是否已 +5)。"""
    out = []
    for i in range(12):
        row, col = divmod(i, 6)
        x, y = 480 + 198 * col, (262, 560)[row]
        out.append((i, (440 + 198 * col, (360, 660)[row]), _cyan(color, (x + 15, y, x + 70, y + 55)) >= 80))
    return out


def need_swap(color):
    return [(i, point) for i, point, full in team_slots(color) if i != FAUST_SLOT and not full]


def on_swap_screen(gray):
    return opening.visible(gray, "swap_tabs", 598, 60)


def _card_origin(i):
    row, col = divmod(i, 6)
    return 285 + 205 * col, 150 + 290 * row


def read_bonus(color, i):
    """人格清單第 i 張卡右上角的加成，讀不到回傳 None。"""
    x, y = _card_origin(i)
    crop = cv2.resize(color[y + 40:y + 82, x + 148:x + 200], None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
    result = engine()(crop, use_det=False, use_cls=False, use_rec=True)
    if not result.txts or not result.scores or result.scores[0] < 0.5:
        return None
    m = re.fullmatch(r"\+([0-5])", result.txts[0].replace(" ", ""))
    return int(m.group(1)) if m else None


def has_bonus(color, i):
    """這格是否真的有卡（有加成數字）。"""
    x, y = _card_origin(i)
    a = color[y + 45:y + 80, x + 162:x + 195].astype(int)
    return int(((a[:, :, 2] > 190) & (a[:, :, 1] > 140) & (a[:, :, 0] < 110)).sum()) > 80


def is_selected(color, i):
    x, y = _card_origin(i)
    a = color[y + 125:y + 175, x:x + 185].astype(int)
    return int(((a[:, :, 2] > 170) & (a[:, :, 1] < 70) & (a[:, :, 0] < 70)).sum()) > 600


def first_five(color):
    """人格清單裡由左到右、由上到下第一張 +5。回傳 (格號, 點擊座標)；沒有則 None。"""
    for i in range(18):
        if has_bonus(color, i) and read_bonus(color, i) == 5:
            x, y = _card_origin(i)
            return i, (x + 90, y + 130)
    return None
