"""自動合成第一版：只分析目前的合成畫面，列出打算放哪三件，不做任何點擊。

  python synth.py            分析目前遊戲畫面
  python synth.py 圖片.png   分析截圖
"""
import sys

import cv2
import numpy as np

from vision import ROOT, load_gray, match

LIST_AREA = (950, 340, 1660, 750)  # 飾品清單 (x0, y0, x1, y1)
COLUMN_X, COLUMN_STEP = 966, 144   # 各欄等級徽章的左緣
# 使用者指定的四件目標 -> (關鍵詞, 清單圖示)。合成順序沒有要求，
# 唯一限制：第 4 層打王前要全部合出來並強化到 ++
TARGETS = [
    ("骄慢残片（呼吸石）", "呼吸法", "gift_breath_stone"),  # 同關鍵詞排在一起，中途只要換一次
    ("明镜止水", "呼吸法", "gift_still_water"),
    ("蚕食残片（沉淪石）", "沉沦", "gift_sinking_stone"),
    ("美感", "沉沦", "gift_beauty"),
]
# 不能動的飾品 -> (圖示, 等級)。2 級「脏污的针与线」圖案幾乎一樣，要靠等級分開
PROTECTED = {"銳利的針與線": ("needle_and_thread", 3), "煙斗": ("pipe", 2)}


def mark(name):
    return load_gray(ROOT / "templates" / f"{name}.png")


def _runs(row):
    return int(np.count_nonzero(np.diff(np.concatenate(([0], row.astype(np.int8)))) == 1))


def find_slots(color, column_x=COLUMN_X, column_step=COLUMN_STEP, top=LIST_AREA[1]):
    """用等級徽章找出清單裡看得到的飾品，回傳 [(等級, 格子中心)]。"""
    x0, _, x1, y1 = LIST_AREA
    y0 = top
    blue, green, red = (color[y0:y1, x0:x1][..., i].astype(int) for i in range(3))
    mask = ((red > 230) & (green > 175) & (green < 215) & (blue < 45)).astype(np.uint8)
    # 同一個徽章的幾根直條併成一塊
    merged = cv2.dilate(mask, np.ones((1, 9), np.uint8))
    count, labels, stats, _ = cv2.connectedComponentsWithStats(merged)
    slots = []
    for index in range(1, count):
        x, y, w, h, _ = stats[index]
        offset = (x + x0 - column_x) % column_step
        if h < 18 or w > 55 or min(offset, column_step - offset) > 14:
            continue  # 不是徽章（例如 ++ 或圖示裡的黃色）
        part = mask[y:y + h, x:x + w] & (labels[y:y + h, x:x + w] == index)
        upper, lower = _runs(part[3]), _runs(part[-4])
        tier = 4 if upper == 3 and lower == 2 else lower
        if h > 31:  # 徽章高 30；更高就是黏到圖案裡的黃色（電路板的閃電），只看上半段
            rows = [_runs(row) for row in part[:18]]
            usual = max(set(rows), key=rows.count)
            tier = usual if usual in (1, 2) else tier
        if 1 <= tier <= 4:
            slots.append((tier, (int(x + x0 + 50), int(y + y0 + 50))))
    return sorted(slots, key=lambda s: (round(s[1][1] / 40), s[1][0]))


def shop_tier(corner):
    """商店格子左上角的等級標記（比清單的小），沒有或變暗（買過、買不起）回傳 None。"""
    blue, green, red = (corner[..., i].astype(int) for i in range(3))
    mask = ((red > 200) & (green > 130) & (green < 225) & (blue < 70)).astype(np.uint8)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(cv2.dilate(mask, np.ones((1, 7), np.uint8)))
    for index in range(1, count):
        x, y, w, h, _ = stats[index]
        if h < 14 or x >= 24 or y >= 24:
            continue
        part = mask[y:y + h, x:x + w] & (labels[y:y + h, x:x + w] == index)
        rows = [_runs(row) for row in part[:23]]
        top, bottom = (max(set(half), key=half.count) for half in (rows[1:9], rows[-9:-1]))
        tier = 4 if (top, bottom) == (3, 2) else top
        return tier if 1 <= tier <= 4 else None
    return None


def slot_has(gray, center, name, threshold=0.8):
    x, y = center
    area = gray[max(y - 60, 0):y + 60, x - 60:x + 60]
    image = mark(name)
    if area.shape[0] < image.shape[0] or area.shape[1] < image.shape[1]:
        return False
    return match(area, image)[0] >= threshold


def plan(color):
    """回傳 (說明文字列表, 要放的格子, 不能用的格子)。"""
    gray = cv2.cvtColor(color, cv2.COLOR_BGR2GRAY)
    slots = find_slots(color)
    owned, protected, materials = set(), [], {2: [], 3: []}
    for tier, center in slots:
        names = [label for label, (image, level) in PROTECTED.items() if tier == level and slot_has(gray, center, image, 0.7)]
        if names:
            protected.append((names[0], center))
        elif tier == 4:
            owned.update(n for n, _, image in TARGETS if slot_has(gray, center, image))
        elif tier in materials:
            materials[tier].append(center)
    counts = {t: sum(1 for tier, _ in slots if tier == t) for t in (4, 3, 2, 1)}
    lines = [f"清單看到：IV {counts[4]}、III {counts[3]}、II {counts[2]}、I {counts[1]}",
             "不能用：" + ("、".join(n for n, _ in protected) or "（畫面上沒看到）"),
             "已有目標：" + ("、".join(n for n, _, _ in TARGETS if n in owned) or "無")]
    missing = [(n, keyword) for n, keyword, _ in TARGETS if n not in owned]
    if not missing:
        return lines + ["四件目標都有了，不用合成"], [], protected
    name, keyword = missing[0]
    if len(materials[3]) < 2 or len(materials[2]) < 1:
        return lines + [f"缺 {name}，但可用材料不足：III {len(materials[3])}/2、"
                        f"II {len(materials[2])}/1"], [], protected
    chosen = materials[3][:2] + materials[2][:1]
    return lines + [f"缺 {name} -> 關鍵詞選「{keyword}」，放下面三件（圖上綠框）"], chosen, protected


def main():
    if len(sys.argv) > 1:
        color = cv2.imdecode(np.fromfile(sys.argv[1], np.uint8), 1)
    else:
        import bot
        color = bot.grab(bot.win.find_window())[1]
    lines, chosen, protected = plan(color)
    if not find_slots(color):
        lines = ["讀不到飾品清單：請先打開合成畫面並選好關鍵詞（清單不能是暗的）"]
    print("\n".join(lines))
    picture = color.copy()
    for boxes, tint in ((chosen, (0, 255, 0)), ([c for _, c in protected], (0, 0, 255))):
        for x, y in boxes:
            cv2.rectangle(picture, (x - 58, y - 58), (x + 58, y + 58), tint, 4)
    cv2.imencode(".png", picture)[1].tofile(ROOT / "synth_plan.png")
    print("標記圖：synth_plan.png（綠框＝要放，紅框＝不能用）")


if __name__ == "__main__":
    main()
