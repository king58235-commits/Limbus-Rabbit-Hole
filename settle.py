"""結算：打完整輪和中途放棄共用（使用者 2026-12-23）。

戰鬥勝利 → 探索完成 → 探索結束獎勵 → 是否領取 → 獲得獎勵、通行證升級 → 大廳
通行證經驗等於 30 是完整跑完，領取；低於 30 是中途放棄，放棄不領；讀不到重試，最多 3 次。
按鈕位置都由 OCR 讀到的文字決定。
"""
import re
import sys

from ocr import read
from vision import find

FULL_EXP = 30
MAX_READS = 3
# 經驗 x30 時自動按「是否领取奖励」的确认（12/23 實機核對過，使用者同意）；False 會停下
AUTO_CONFIRM = True

C = "share/mirror/claim_reward/"
failures = 0       # 連續幾次讀不到經驗
last_exp = None    # 上一次讀到的經驗，連續兩次相同才算數
progress = None    # 探索完成那頁的總進度（%）
finished = False   # 領完獎或放棄了獎勵，之後回到大廳就算這輪結束
gave_up = False    # 這一局是程式放棄的，回到大廳後要重新開局


def reset():
    global failures, last_exp, progress, finished, gave_up
    failures, last_exp, progress, finished, gave_up = 0, None, None, False, False


def button(color, label):
    """畫面上完全符合 label 的按鈕文字位置。"""
    return _where(_items(color), label, exact=True)


def find_text(color, word):
    """畫面上包含 word 的文字位置。"""
    return _where(_items(color), word)


def give_up_confirm(color):
    """「要终止迷宫探索吗」視窗的「确认」；文字不對回傳 None。"""
    items = _items(color)
    return _where(items, "确认", exact=True) if _where(items, "终止迷宫探索") else None


def _items(color):
    result = read(color)
    return [(text.replace(" ", ""), tuple(int(v) for v in box.mean(axis=0)))
            for box, text in zip(result.boxes, result.txts)] if result.txts else []


def _where(items, word, exact=False):
    for text, point in items:
        if text == word or (not exact and word in text):
            return point
    return None


def pass_exp(items):
    """「战斗通行证经验」同一列右邊的 x 數字。"""
    label = _where(items, "战斗通行证经验")
    if not label:
        return None
    for text, (x, y) in items:
        found = re.search(r"[xX×](\d{1,3})$", text)  # 前面的圖示偶爾會被讀成 0（「0x30」）
        if found and x > label[0] and abs(y - label[1]) < 25:
            return int(found[1])
    return None


def _reward(items):
    """探索結束獎勵：決定領取或放棄。"""
    global failures, last_exp, finished
    exp = pass_exp(items)
    if exp is None or exp > FULL_EXP:  # 不會超過 30（使用者 12/23），超過就是讀錯
        failures += 1
        print(f"  通行證經驗讀到 {exp}，不能用（第 {failures}/{MAX_READS} 次）")
        if failures >= MAX_READS:
            sys.exit("通行證經驗讀不到，不猜要不要領，停止。")
        return None
    failures = 0
    if exp != last_exp:
        last_exp = exp
        return None  # 再讀一次確認
    print(f"  通行證經驗 {exp}，總進度 {'？' if progress is None else progress}%")
    if exp == FULL_EXP:
        button = _where(items, "领取", exact=True)
        return [("完整跑完，領取獎勵", button)] if button else None
    if progress == 100:
        sys.exit(f"總進度 100% 但通行證經驗讀到 {exp}，互相矛盾，停止。")
    button = _where(items, "放弃奖励")
    if not button:
        return None
    finished = True  # 放棄後沒有獲得獎勵的彈窗，直接回大廳
    return [("中途放棄，放棄獎勵不領", button)]


def step(gray, color):
    """回傳 (畫面名稱, 動作)；不是結算畫面回傳 None。"""
    global progress, finished
    if find(gray, C + "battle_statistics_assets.png", 0.9):
        items = _items(color)
        button = _where(items, "确认", exact=True)
        if _where(items, "战斗胜利") and button:
            return "戰鬥勝利", [("確認", button)]
        if _where(items, "战斗失败"):
            # 打輸要不要重試還沒決定，只有程式自己放棄的才往下按
            return "戰鬥失敗", [("確認", button)] if gave_up and button else None
        return None
    # 後面每個畫面的右下都看得到「领取奖励」（彈窗時變暗）
    if not find(gray, C + "claim_rewards_assets.png", 0.9):
        return None
    items = _items(color)
    # 合成、強化、觀測的按鈕也像「领取奖励」，要讀到標題才算結算
    if not _where(items, "探索完成"):
        return None
    confirm = _where(items, "确认")
    if _where(items, "是否领取奖励"):
        if not AUTO_CONFIRM:
            sys.exit("【預定停下，不是當掉】已停在「是否领取奖励」，請核對後手動按确认，再重跑一次收尾。")
        if last_exp != FULL_EXP:
            sys.exit("領取確認視窗不是由這次判斷打開的，請手動處理。")
        return "領取確認", [("確認領取", confirm)] if confirm else None
    if _where(items, "不领取奖励"):  # 「要在不领取奖励的情况下结束探索吗？」（12/25 實機看到）
        # 只有這次自己讀到經驗低於 30、按了放棄獎勵才往下；不然可能是別的情況
        if last_exp is None or last_exp >= FULL_EXP:
            sys.exit("放棄獎勵的確認視窗不是由這次判斷打開的，請手動處理。")
        return "放棄獎勵確認", [("確認不領獎勵", confirm)] if confirm else None
    if _where(items, "放弃奖励"):
        return "探索結束獎勵", _reward(items)
    if _where(items, "获得奖励") or _where(items, "通行证等级提升"):
        finished = True
        return "領獎結果", [("確認", confirm)] if confirm else None
    button = _where(items, "领取奖励")
    if button:
        percent = re.search(r"总进度\D*(\d{1,3})%", "".join(text for text, _ in items))
        progress = int(percent[1]) if percent else None
        return "探索完成", [("領取獎勵", button)]
    return "結算", None
