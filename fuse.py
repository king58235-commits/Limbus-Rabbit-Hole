"""商店合成：辨識畫面、挑材料、決定關鍵詞。只回傳判斷，點擊由 bot.py 的 run_synth 做。

使用者規則（2026-12-22）：
- 目標四件（呼吸石、沉淪石、明鏡止水、美感）缺哪件就合哪件，選對應關鍵詞
- 4 級：2 件 3 級 + 1 件 2 級
- 材料不夠：優先用 3 件 2 級合成 3 級，關鍵詞隨便；1 級可以當材料
- 「銳利的針與線」「煙斗」不能當材料
- 抽到非目標 4 級：留著，用其他材料繼續合（使用者 12/23 示範）
- 每次合成 4 級都勾「祈愿」（5 星芒），可在 settings.json 關掉（使用者 12/23）；合 3、2 級不勾（使用者 12/25）
- 往下合也湊不出 4 級時，不把 2 級、1 級白白合掉
"""
import re
import unicodedata

import cv2
import numpy as np

import synth
from ocr import read, read_line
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
    if "获得" in read_line(color, (600, 235, 1300, 315)):
        return "result"
    if "是否合成" in read_line(color, (700, 730, 1250, 795)):
        return "confirm"
    title = read_line(color, (590, 110, 1330, 190))
    if "关键词" in title:
        return "keyword"
    if "合成E.G.O" in title:
        return "main"
    if find(gray, "share/mirror/shop/fuse_gift_assets.png", 0.88) and find(gray, "zh_cn/mirror/shop/leave_assets.png"):
        return "shop"
    return None


def label(gray, center, tier):
    """格子裡是不能用的飾品回傳 'protected'，目標回傳名稱，其他回傳 None。"""
    # 煙斗在不同位置只有 0.81~0.89，其他飾品都不到 0.6（12/23 實測）
    if any(tier == level and synth.slot_has(gray, center, image, 0.7) for image, level in synth.PROTECTED.values()):
        return "protected"
    return next((n for n, _, image in synth.TARGETS if synth.slot_has(gray, center, image)), None)


def visible_gifts(color):
    """目前畫面看得到的飾品 [(等級, 標籤, 位置)]。"""
    gray = cv2.cvtColor(color, cv2.COLOR_BGR2GRAY)
    return [(tier, label(gray, center, tier), center) for tier, center in synth.find_slots(color)]


class GiftList:
    """把邊捲邊截的清單接成一張長圖，記住每件飾品在長圖上的位置。"""
    X0, Y0, X1, Y1 = 950, 330, 1660, 740
    PROBE = 190            # 用畫面最上面這麼高的一條去長圖裡找位置
    TOP, BOTTOM = 382, 692  # 格子中心在這範圍內才完整看得到

    def __init__(self):
        self.long = None
        self.gifts = []  # [等級, 標籤, (欄, 長圖上的 y)]

    def view(self, color):
        return cv2.cvtColor(color[self.Y0:self.Y1, self.X0:self.X1], cv2.COLOR_BGR2GRAY)

    def locate(self, color):
        """目前畫面最上緣在長圖上的 y；對不上回傳 None。"""
        result = cv2.matchTemplate(self.long, self.view(color)[:self.PROBE], cv2.TM_CCOEFF_NORMED)
        _, score, _, (_, y) = cv2.minMaxLoc(result)
        return y if score >= 0.7 else None

    def add(self, color):
        """加入一張畫面，回傳它在長圖上的 y；接不起來回傳 None。"""
        view = self.view(color)
        if self.long is None:
            self.long, y = view, 0
        else:
            y = self.locate(color)
            if y is None:
                return None
            extra = y + view.shape[0] - self.long.shape[0]
            if extra > 0:
                self.long = np.vstack([self.long, view[-extra:]])
        for tier, name, (cx, cy) in visible_gifts(color):
            if not self.TOP <= cy <= self.BOTTOM:
                continue
            spot = (round((cx - 1012) / synth.COLUMN_STEP), cy - self.Y0 + y)
            if not any(c == spot[0] and abs(sy - spot[1]) < 40 for _, _, (c, sy) in self.gifts):
                self.gifts.append((tier, name, spot))
        self.gifts.sort(key=lambda gift: (round(gift[2][1] / 40), gift[2][0]))
        return y

    y = 0  # 清單目前捲到哪（長圖上的 y）；說明框蓋住清單時就靠它

    def on_screen(self, spot, y):
        """長圖上的位置換成畫面座標；看不完整時回傳要捲的方向（1 往上、-1 往下）。"""
        cy = spot[1] - y + self.Y0
        if cy < self.TOP:
            return 1
        if cy > self.BOTTOM:
            return -1
        return 1012 + synth.COLUMN_STEP * spot[0], cy


def decide(gifts):
    """gifts 是 [(等級, 標籤, 位置)]。
    回傳 (動作, 說明, 要放的位置, 關鍵詞)。動作：iv / make3 / make2 / done / stop。"""
    owned = {name for _, name, _ in gifts if name and name != "protected"}
    materials = {tier: [spot for t, name, spot in gifts if t == tier and not name] for tier in (1, 2, 3, 4)}
    have = {t: len(v) for t, v in materials.items()}
    info = f"非目標 IV {have[4]}、III {have[3]}、II {have[2]}、I {have[1]}，已有目標：{'、'.join(sorted(owned)) or '無'}"
    missing = [(n, keyword) for n, keyword, _ in synth.TARGETS if n not in owned]
    if not missing:
        return "done", "四件目標都有了。" + info, [], None
    name, keyword = missing[0]
    big = materials[3] + materials[4]  # 3 級不夠時，抽歪或買到的非目標 4 級也能放
    if len(big) >= 2 and have[2] >= 1:
        return "iv", f"缺 {name}，用 2 件 III + 1 件 II。{info}", big[:2] + materials[2][:1], keyword
    if not plan_all(have, 1)[0]:
        return "stop", f"缺 {name}，材料全部往上合也湊不出 4 級，停下。{info}", [], None
    if have[2] >= 3:
        return "make3", f"缺 {name}，材料不夠，先用 3 件 II 合成 III。{info}", materials[2][:3], ANY_KEYWORD
    if have[1] >= 3:
        return "make2", f"缺 {name}，材料不夠，用 3 件 I 合成 II。{info}", materials[1][:3], ANY_KEYWORD
    return "stop", f"缺 {name}，材料不夠（II 少於 3、I 少於 3），停下。{info}", [], None


def tooltip(color):
    """點飾品後跳出的「E.G.O GIFT」紅底說明框還在不在（有 16548 點，沒有最多 401）。"""
    area = color[380:760, 950:1720].astype(int)
    return int(((area[..., 2] > 120) & (area[..., 1] < 25) & (area[..., 0] < 25)).sum()) > 5000


def thumb(color):
    """清單捲軸的 (上緣, 下緣)；沒有捲軸（一頁就放得下）或被擋住回傳 None。最上面是 331，最下面是 716。"""
    area = color[310:745, 1668:1706].astype(int)
    light = ((area.min(axis=2) > 95) & (area[..., 2] > 150)).mean(axis=1) > 0.45
    rows = np.where(light)[0]
    if len(rows) < 25 or rows.max() - rows.min() > 55:
        return None
    return int(rows.min() + 310), int(rows.max() + 310)


def at_top(color, header=True):
    """清單是不是在最上面：捲軸在頂端；沒有捲軸時要看得到「所持E.G.O饰品」（強化、售賣畫面沒有這行字）。"""
    bar = thumb(color)
    return bar[0] <= 338 if bar else not header or "所持" in read_line(color, (955, 322, 1200, 368))


SLOTS = [(758, 528), (550, 320), (342, 528)]  # 左邊轉盤的三個材料格


def filled(gray):
    """已經放了幾件材料。空格全黑（0.5），放了最暗也有 35。"""
    return sum(gray[y - 38:y + 38, x - 38:x + 38].mean() > 10 for x, y in SLOTS)


def plan_all(have, missing):
    """照 decide 的規則一路合下去，回傳 (合得出幾件 4 級, 剩下的材料)。have 是 {等級: 件數}。"""
    have, made = {4: 0, **have}, 0
    while made < missing:
        if have[3] + have[4] >= 2 and have[2] >= 1:
            three = min(have[3], 2)
            have[3] -= three
            have[4] -= 2 - three
            have[2] -= 1
            made += 1
        elif have[2] >= 3:
            have[2] -= 3
            have[3] += 1
        elif have[1] >= 3:
            have[1] -= 3
            have[2] += 1
        else:
            break
    return made, have


SELL_VALUE = {4: 180, 3: 125, 2: 95, 1: 70}  # 實際看過：4 級 187~200、3 級 126~138、2 級 99、1 級 71~83（殘影較低，1 級 50）


def count(gifts):
    """清單 → (可用材料 {等級: 件數}, 還缺幾件目標)。"""
    owned = {name for _, name, _ in gifts if name and name != "protected"}
    have = {t: sum(1 for tier, name, _ in gifts if tier == t and not name) for t in (1, 2, 3, 4)}
    return have, len(synth.TARGETS) - len(owned)


def value(left):
    return sum(SELL_VALUE[t] * n for t, n in left.items())


def gap(have, missing):
    """要合齊還差多少：(幾件 3 級, 幾件 2 級, 合完剩下的材料大約能賣多少)。"""
    for total in range(20):
        for two in range(total + 1):
            made, left = plan_all({**have, 3: have[3] + total - two, 2: have[2] + two}, missing)
            if made == missing:
                return total - two, two, value(left)
    return 20, 0, 0


def two_only(have, missing):
    """只補 2 級（三合一變 3 級）要幾件才合得齊。"""
    return next(n for n in range(60) if plan_all({**have, 2: have[2] + n}, missing)[0] == missing)


def buy_plan(have, missing, goods, money, keep):
    """只買這一頁就能合齊時，回傳最便宜的買法（goods 的子集合）；不行回傳 None。

    goods 是 [(等級, 價格, 位置)]，非目標 4 級當 3 級用。keep 是強化要留的錢，不足的可以靠賣剩下的材料補。"""
    shelf = {t: sorted((g for g in goods if min(g[0], 3) == t), key=lambda g: g[1]) for t in (1, 2, 3)}
    best = None
    for three in range(len(shelf[3]) + 1):
        for two in range(len(shelf[2]) + 1):
            for one in range(len(shelf[1]) + 1):
                made, left = plan_all({**have, 3: have[3] + three, 2: have[2] + two, 1: have[1] + one}, missing)
                chosen = shelf[3][:three] + shelf[2][:two] + shelf[1][:one]
                cost = sum(g[1] for g in chosen)
                if (made == missing and cost <= money and money - cost + value(left) >= keep
                        and (best is None or cost < best[0])):
                    best = cost, chosen
    return best and best[1]


def wish_box(gray):
    """還沒勾的「祈愿」格子位置；已經勾了或看不到回傳 None。"""
    x0, y0, x1, y1 = 360, 720, 760, 800
    pos = find(gray[y0:y1, x0:x1], "share/mirror/shop/fuse_use_starlight_assets.png", 0.9)
    return (x0 + pos[0], y0 + pos[1]) if pos else None


def wished(gray):
    """「祈愿」已經打勾：框裡有白色勾（勾了 252 點，沒勾 0）。"""
    return int((gray[745:770, 398:423] > 150).sum()) > 100


def predicted_tier(color):
    """預期結果那列最前面的等級，I/II/III/IV；讀不到回傳 None。"""
    # 「III」會讀成「Ⅲ」這種符號，甚至「ⅢI」
    words = unicodedata.normalize("NFKC", read_line(color, PRED_BOX)).upper()
    found = re.match(r"[IVL1|]+", words)
    if not found:
        return None
    tier = re.sub(r"[L1|]", "I", found[0])
    if tier in ("I", "II", "III", "IV"):
        return tier
    return "III" if set(tier) == {"I"} else None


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
    return read_line(color, (480, 630, 750, 710))
