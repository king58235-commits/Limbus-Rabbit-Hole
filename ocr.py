"""畫面文字、價格與戰鬥理智辨識。"""
import logging
import re
from functools import lru_cache

import cv2


@lru_cache(maxsize=1)
def engine():
    from rapidocr import RapidOCR
    logging.getLogger("RapidOCR").setLevel(logging.ERROR)  # 「沒讀到字」的警告很多，不印
    # 偵測尺寸維持預設：限制長邊雖然快約 0.5 秒，但實際漏讀過卡片名稱
    return RapidOCR(params={"Global.log_level": "error"})


def read(image):
    """讀整張圖（偵測位置 + 辨識）。

    RapidOCR 會記住上一次傳入的 use_det 等參數，每次都要明講。"""
    return engine()(image, use_det=True, use_cls=False, use_rec=True)


def read_line(color, box):
    """讀 box=(x0, y0, x1, y1) 裡的一行字。不先找文字位置，只要 0.02 秒；位置固定的標題、按鈕用這個。"""
    x0, y0, x1, y1 = box
    result = engine()(color[y0:y1, x0:x1], use_det=False, use_cls=False, use_rec=True)
    return "".join(result.txts or ()).replace(" ", "")


def read_negative_sanity(crop):
    """紅底理智必須讀到完整負數。價格讀法會丟掉負號，不能共用。"""
    image = cv2.resize(crop, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
    result = engine()(image, use_det=False, use_cls=False, use_rec=True)
    if not result.txts or len(result.txts) != 1 or not result.scores or result.scores[0] < 0.90:
        return None
    text = result.txts[0].strip().replace("−", "-")
    if re.fullmatch(r"-[1-9][0-9]?", text) and int(text) >= -45:
        return int(text)
    return None


def read_price(color, box):
    """讀 box=(x0, y0, x1, y1) 裡的價格，讀不到數字回傳 None。"""
    x0, y0, x1, y1 = box
    crop = cv2.resize(color[y0:y1, x0:x1], None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
    result = engine()(crop, use_det=False, use_cls=False)
    digits = re.sub(r"\D", "", "".join(result.txts or ()))
    return int(digits) if digits else None


CARD_NAME_ROW = (495, 548, 300, 1620)  # EGO 清單卡片名稱列 (y0, y1, x0, x1)


def find_ego_card(color, name):
    """在 EGO 清單找名稱以 name 開頭的卡片（實際顯示如「空洞(le trou)」）。

    只讀名稱那一列並放大：整塊畫面一起讀會漏掉這行字。"""
    y0, y1, x0, x1 = CARD_NAME_ROW
    row = cv2.resize(color[y0:y1, x0:x1], None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    result = read(row)
    if result.txts is None:
        return None
    for box, found in zip(result.boxes, result.txts):
        # 有灰色子彈時卡名會變成「填补空洞」
        if found.strip().startswith((name, "填补" + name)):
            x, y = box.mean(axis=0) / 2
            return int(x) + x0, int(y) + y0
    return None
