"""兔子洞鏡牢輔助。預設「試跑」只印出打算點哪裡；加 --live 才會真的點擊。

  python bot.py --once    判斷一次目前畫面
  python bot.py           持續觀察（不點擊）
  python bot.py --live    實際操作，按 F8 停止
  python bot.py --opening 只判斷開局步驟，搭配 --live 才會操作
"""
import argparse
import ctypes
import re
import sys
import time

import cv2
import numpy as np

import enhance
import event
import floor_map
import fuse
import heal
import theme_pack
import control
import nodes
import opening
import sell
import settings
import settle as ending
import status
import synth
import team_swap
import window_capture as win
from floor_reward import best_card, read_cards, is_selected
from paths import DATA, ROOT
from ocr import read, read_line, find_ego_card, read_negative_sanity, read_price
from vision import find, find_all, load_gray, match, template

STOP_KEY = 0x77  # F8（F12 是 Steam 截圖鍵，避開）
MAX_IDLE = 12    # 秒； 認得畫面但沒動作時，看幾次才停
SKIP_CLICKS = 6  # 事件劇情要點很多下，一次連點
PARK = (1900, 600)  # 點完把游標移開，免得按鈕的滑過效果讓範本認不出來
MAX_REPEAT = 3   # 同一畫面做了幾次還沒變就停下
MAX_UNKNOWN = 90  # 秒； 連續認不出畫面幾次才停（換場、載入中會暫時認不出）
# 認畫面的相似度門檻。門的圖示很小，縮放取整後實測只有 0.887
THRESHOLD = {"節點資訊": 0.82, "地圖（縮太遠）": 0.82, "事件": 0.8, "樓層結算獎勵": 0.85}

# 下一個節點相對於公車的位置（1080p）
ROADS = {"上": (375, -283), "中": (375, 37), "下": (375, 357)}
WARNING_RATIO = 0.05  # 危險節點外圈的黃色比例；實測危險 0.09 以上、一般 0
# 節點種類 -> 優先分數，越大越優先
NODE_SCORE = {"shop": 3, "event": 3, "battle": 2, "boss_battle": 2, "focused_encounter": 1,
              "risky_encounter": 0, "abnormality_focused_encounter": 0}
# 攻略要避開的：精銳遭遇戰、異想體遭遇戰
DANGEROUS = ("risky_encounter", "abnormality_focused_encounter")
NODE_RADIUS = 110  # 模型框的中心離節點位置多近才算同一個

# 遭遇戰獎勵卡的挑選順序。攻略沒寫，先拿經費給商店用，可自行調整
REWARD_PRIORITY = ["gain_cost_and_ego", "gain_cost", "gain_ego",
                   "gain_starlight", "gain_ego_resource"]


def selection_count(color, top, bottom, left, right):
    """讀「已選/可選」計數（例如 0/2），讀不到回傳 None。"""
    result = read(color[top:bottom, left:right])
    found = re.search(r"(\d)\s*/\s*(\d)", " ".join(result.txts or ()))
    return (int(found[1]), int(found[2])) if found else None


def reward_card(screen, color):
    """選滿可選張數才按確認。沒選滿就按確認會跳提示框，按下去等於放棄剩下的次數。"""
    count = selection_count(color, 150, 260, 1290, 1600)
    if not count:
        return None
    selected, limit = count
    if selected == limit:
        # 只找按鈕列，提示框上長得一樣的「确认」不在這個範圍
        confirm = find(screen[755:830], "share/mirror/get_reward_card/get_reward_card_confirm_assets.png")
        return [("確認", (confirm[0], confirm[1] + 755))] if confirm else None
    if selected:
        print(f"  只選到 {selected}/{limit} 張，請手動選完")
        return None
    cards = []
    for name in REWARD_PRIORITY:
        cards += [(f"選獎勵卡 {name}", point) for point in
                  find_all(screen, f"share/mirror/get_reward_card/{name}.png")]
    if len(cards) < limit:
        print(f"  可以選 {limit} 張，但只認得 {len(cards)} 張，請手動選")
        return None
    return cards[:limit]


ROAD_CONTRAST = 20  # 48 張地圖實測：有路最低 26，沒路最高 16


def road_is_lit(color, start, end):
    """兩格之間有沒有路。沿著路的方向取中位數，背景花紋會消掉，連遠處很暗的路也看得出來。

    路大半在畫面外、無法判斷時回傳 None。"""
    height, width = color.shape[:2]
    direction = np.subtract(end, start).astype(float)
    normal = np.array([-direction[1], direction[0]]) / np.linalg.norm(direction)
    lines = []
    for t in np.linspace(0.3, 0.7, 30):
        points = np.round(start + direction * t + normal * np.arange(-25, 26)[:, None]).astype(int)
        if (points >= 0).all() and (points[:, 0] < width).all() and (points[:, 1] < height).all():
            lines.append(color[points[:, 1], points[:, 0]].max(axis=1))
    if len(lines) < 10:
        return None
    profile = np.median(np.array(lines, int), axis=0)
    beside = np.median(np.r_[profile[:17], profile[34:]])
    return bool(profile[21:30].max() - beside > ROAD_CONTRAST)


def node_kind(found, center):
    """模型在這個位置認到的節點種類，沒有則 None。"""
    near = [(abs(x - center[0]) + abs(y - center[1]), kind) for kind, (x, y), _ in found
            if abs(x - center[0]) < NODE_RADIUS and abs(y - center[1]) < NODE_RADIUS]
    return min(near)[1] if near else None


def is_dangerous(color, node, found):
    """精銳、異想體遭遇戰外圈有黃色 WARNING 光環。避開上方的金幣圖示和水平連線。"""
    kind = node_kind(found, node)
    if kind:
        return kind in DANGEROUS
    # 模型沒認到時，退回看光環顏色
    x, y = node
    top, left = max(y - 115, 0), max(x - 115, 0)
    hsv = cv2.cvtColor(color[top:y + 116, left:x + 116], cv2.COLOR_BGR2HSV)
    yy, xx = np.mgrid[:hsv.shape[0], :hsv.shape[1]]
    dx, dy = xx + left - x, yy + top - y
    radius = np.hypot(dx, dy * 1.15)
    ring = (radius >= 65) & (radius <= 100) & (dy > -30) & (np.abs(dy) > 14)
    if not ring.any():
        return False
    hue, saturation, value = (hsv[..., i][ring].astype(int) for i in range(3))
    yellow = (hue >= 18) & (hue <= 36) & (saturation > 150) & (value > 70)
    return bool(yellow.mean() > WARNING_RATIO)


# 公車想放的位置：越靠左，右邊看得越遠。地圖固定三排、間距 320，
# 公車在哪一排決定要放多高，三排才會同時看得到。
# 上排不能太靠左，會被左上角的樓層名稱和飾品列蓋住而認不出來（12/23 實機卡住過）
BUS_AT = {"上": (470, 190), "中": (220, 460), "下": (220, 780)}
BUS_TOLERANCE = (110, 60)
ROW_GAP = 320
CLEAR_Y = (140, 860)     # 節點在這個高度之間，才不會被上方資源列、下方隊伍列擋到
MAX_DOUBTS = 3           # 眼前的畫面跟存好的地圖不一樣，看幾次後重記
GIVE_UP_LOOKS = 3        # 判定避不掉危險節點，要連續幾次都一樣才放棄
MAX_NODE_CLICKS = 3      # 點了節點卻一直還在地圖上，幾次後停
node_clicks = 0
MAX_MAP_DRAGS = 4        # 地圖拉到邊界就拉不動了，試幾次後照目前的位置判斷
map_drags = 0


def find_bus(screen):
    """公車位置。左上角會被樓層名稱蓋住，那一塊放寬門檻（實測被蓋住 0.76，其他畫面最高 0.59）。"""
    name = "share/mirror/mybus_default_distance.png"
    return find(screen, name) or find(screen[:300, :520], name, 0.7)


def drag_map(hwnd, delta):
    """按住地圖拖動，邊拖邊看公車實際移到哪，到位就放開。

    游標只能在地圖範圍內移動，一次拖不到的距離由下一次繼續。"""
    def clamp(value, low, high):
        return int(max(low, min(high, value)))

    dx, dy = delta
    # 起點選在移動方向的另一端，才有最長的拖曳距離
    pointer = [1600 if dx < 0 else 320, clamp(540 - dy // 2, 250, 830)]
    control.require_ready(hwnd)
    control.move_to(hwnd, *pointer)
    pause(0.2)
    control.button_down(hwnd)
    try:
        pause(0.2)
        last, stuck, goal = None, 0, None
        for _ in range(10):
            bus = find_bus(grab(hwnd)[0])
            if not bus:
                break  # 看不到公車就不要再拖
            goal = goal or (bus[0] + dx, bus[1] + dy)
            error = (goal[0] - bus[0], goal[1] - bus[1])
            if abs(error[0]) <= BUS_TOLERANCE[0] // 2 and abs(error[1]) <= BUS_TOLERANCE[1] // 2:
                break
            stuck = stuck + 1 if last and abs(bus[0] - last[0]) + abs(bus[1] - last[1]) < 8 else 0
            if stuck >= 2:
                break  # 地圖到邊界了，或拖曳沒被收到
            last = bus
            target = [clamp(pointer[0] + clamp(error[0], -250, 250), 200, 1720),
                      clamp(pointer[1] + clamp(error[1], -150, 150), 220, 870)]
            if target == pointer:
                break  # 游標到邊了
            for step in range(1, 11):
                control.move_to(hwnd, pointer[0] + (target[0] - pointer[0]) * step / 10,
                                pointer[1] + (target[1] - pointer[1]) * step / 10)
                time.sleep(0.02)
            pointer = target
            pause(0.25)
        pause(0.3)  # 放開前停一下，避免地圖因慣性繼續滑
    finally:
        control.button_up(hwnd)


GIVE_UP = "放棄這一局"


ROW_NAMES = "上中下"


def guess_row(color, bus, seen):
    """記憶和固定規律都用不上時，猜公車在第幾排。看不清楚就當中排，先放中間看上下兩邊。"""
    above, below = (any(row == side for _, row in seen)
                    or road_is_lit(color, (bus[0], bus[1] + 37), (bus[0] + 384, bus[1] + 37 + side * ROW_GAP))
                    for side in (-1, 1))
    clear_above, clear_below = bus[1] + 37 - ROW_GAP > CLEAR_Y[0], bus[1] + 37 + ROW_GAP < CLEAR_Y[1]
    if below and not above and clear_above:
        return 0
    if above and not below and clear_below:
        return 2
    return 1


def remember_view(plan, color, bus, found, seen):
    """把這張畫面看到的格子和道路記進整層地圖。"""
    column, row = plan.bus
    for (dx, dy), kind in seen.items():
        if 0 <= row + dy <= 2:
            plan.add_node(column + dx, row + dy, kind)
    queue, done = [(0, 0)], set()
    while queue:  # 從公車開始，沿著看得到的路往右找
        dx, dy = queue.pop()
        if (dx, dy) in done:
            continue
        done.add((dx, dy))
        x, y = bus[0] + dx * 384, bus[1] + 37 + dy * ROW_GAP
        for step in (-1, 0, 1):
            to = (x + 384, y + step * ROW_GAP)
            if not (0 <= row + dy + step <= 2 and to[0] < color.shape[1] - 60 and 0 < to[1] < 930):
                continue
            lit = road_is_lit(color, (x, y), to)
            # 沒看到路的時候，要看得清楚的位置才算「沒有路」
            if lit or lit is False and CLEAR_Y[0] < to[1] < CLEAR_Y[1]:
                plan.add_road(column + dx, row + dy, row + dy + step, lit)
            if lit:
                if (dx + 1, dy + step) not in seen:
                    kind = "risky_encounter" if is_dangerous(color, to, found) else None
                    plan.add_node(column + dx + 1, row + dy + step, kind)
                queue.append((dx + 1, dy + step))


def describe_route(plan, path):
    return " → ".join(f"{ROW_NAMES[row]}（{plan.kind((column, row)) or '不明'}）" for column, row in path)


def map_screen(screen, color):
    """進樓層時看一次整張地圖，存下路線；之後照著走，對不上才重看。"""
    global buying
    buying = False
    leave_shop()
    bus = find_bus(screen)
    if abandon:
        return [(GIVE_UP, bus)]
    found = nodes.detect(color)
    seen = floor_map.cells(bus, found)
    plan = floor_map.FloorMap.load(current_floor())
    if plan and not (plan.locate(seen) and (plan.sure or floor_map.sure_row(bus, seen) is None)):
        print("  跟存好的地圖對不上，重新看這一層")
        plan = None
    if not plan:
        row = floor_map.sure_row(bus, seen)
        plan = floor_map.FloorMap(current_floor(), guess_row(color, bus, seen) if row is None else row,
                                  row is not None)
    remember_view(plan, color, bus, found, seen)

    name = ROW_NAMES[plan.bus[1]]
    offset = (BUS_AT[name][0] - bus[0], BUS_AT[name][1] - bus[1])
    placed = abs(offset[0]) <= BUS_TOLERANCE[0] and abs(offset[1]) <= BUS_TOLERANCE[1]
    plan.looks += placed
    # 還沒把整層看過、或不確定公車在哪一排，先把公車擺好
    if (not plan.looks or not plan.sure) and not placed and map_drags < MAX_MAP_DRAGS:
        plan.save()
        return [("拉地圖", offset)]

    danger, broken, _, path = plan.best(plan.bus, DANGEROUS, NODE_SCORE)
    if not path:
        plan.save()
        return None
    print(f"  路線：{describe_route(plan, path)}，危險節點 {danger}{'，後面還沒看清楚' if broken else ''}")
    if danger:
        plan.dangers += placed and plan.sure
        plan.save()
        if not placed and map_drags < MAX_MAP_DRAGS:
            return [("拉地圖", offset)]
        if not plan.sure or not placed:
            print("  看得到的路都避不掉危險節點，但不能確定三排都看到了，不判定放棄")
            return None
        if plan.dangers < GIVE_UP_LOOKS:  # 放棄不能反悔，連續幾次都這樣才決定
            return None
        print("  每條路都避不掉精銳／異想體遭遇戰，放棄這一局（使用者 12/23）")
        return [(GIVE_UP, bus)]
    plan.dangers = 0
    step = path[0][1] - plan.bus[1]
    direction = {-1: "上", 0: "中", 1: "下"}[step]
    node = (bus[0] + ROADS[direction][0], bus[1] + ROADS[direction][1])
    if not (150 < node[1] < 900 and node[0] < 1780) and not placed and map_drags < MAX_MAP_DRAGS:
        plan.save()
        return [("拉地圖", offset)]  # 要點的格子被上方資源列或下方隊伍列蓋住
    # 點之前用眼前的畫面核對：種類不同或看不到路就不點，多看幾次還是不同就整張重記（使用者 12/25）
    now, planned = seen.get((1, step)), plan.kind(path[0])
    base = (bus[0], bus[1] + 37)
    target = (base[0] + 384, base[1] + step * ROW_GAP)
    no_road = CLEAR_Y[0] < target[1] < CLEAR_Y[1] and road_is_lit(color, base, target) is False
    if no_road or now and now != planned:
        plan.doubts += 1
        print(f"  {direction}方節點跟存好的地圖不一樣（圖上 {planned or '不明'}，現在看到 "
              f"{'沒有路' if no_road else now}），先不點")
        if plan.doubts >= MAX_DOUBTS:
            print("  看了幾次都不一樣，這一層的地圖重新記")
            floor_map.forget()
        else:
            plan.save()
        return None
    plan.doubts, plan.next = 0, path[0]
    plan.save()
    return [(f"點{direction}方節點（{plan.kind(path[0]) or '種類不明'}）", node)]


def node_popup(screen, color):
    door = find(screen, "share/mirror/road_in_mir/enter_assets.png", THRESHOLD["節點資訊"])
    return [("進入節點", door)]


# 買飾品的進度。只有自己點過飾品後，才會按購買和確認，避免誤按別的對話框
buying = False


REFRESH_MAX_PRICE = 30  # 第 4、5 層平常的刷新上限；第 1~3 層和補材料時的條件在 settings.py
STOCK_REFRESH_LIMIT = 30  # 保險：第 4 層補材料看剩餘經費決定，正常不會刷到這麼多次
TWO_PRICE = 190           # 2 級飾品大約的價格（看過 138~217）
CHEAPEST_GIFT = 138       # 看過最便宜的材料（2 級）；刷新後連這個都買不起就不刷了
REFRESH_LIMIT = 6       # 保險：價格讀錯時，一間店最多刷幾次
REFRESH_PRICE_BOX = (1455, 222, 1545, 252)

HEAL_FLOORS = (4, 5)
CRAFT_FLOORS = (4,)       # 離開前要合成、強化
refreshes = 0    # 目前這間店刷了幾次
stock = None        # 第 4 層補材料中：[可用材料 {等級: 件數}, 還缺幾件目標]
stock_over = False  # 所有手段都用完了，重數一次還是不夠就放棄這一局
expected = None     # 手段用完時，照買過的東西推算應該有的材料；重數要跟它一樣才能放棄
one_plus = False    # 留 600 湊不齊四件，改成只留 300（只強化一件）
recounts = 0        # 重數跟推算不一樣的次數
abandon = False     # 四件湊不齊、打不贏：離開商店後放棄這一局（使用者 12/25）
leaving = False  # 按過「離開」，下一個確認框才可以按


# 記住目前樓層，程式重開也還在
FLOOR_FILE = DATA / "floor.txt"


def set_floor(floor):
    FLOOR_FILE.write_text(str(floor))
    status.send("floor", floor)


def current_floor():
    try:
        return int(FLOOR_FILE.read_text())
    except (OSError, ValueError):
        return None


def shop(screen, color):
    """有 4 級、3 級飾品就買；沒有就刷新，刷新太貴就離開。"""
    global buying, refreshes, leaving
    status.send("money", read_price(color, SHOP_FUNDS))
    if abandon:
        leaving = True
        return [("離開商店", find(screen, "zh_cn/mirror/shop/leave_assets.png"))]
    # 使用者規定：第 4、5 層先治療，再買飾品和刷新
    if current_floor() in HEAL_FLOORS and not heal.sanity_full(color):
        return [("治療浮士德（理智未滿 45）", heal.HEAL_BUTTON)]
    if crafted:  # 合成強化完就走，不再買
        leaving = True
        return [("離開商店", find(screen, "zh_cn/mirror/shop/leave_assets.png"))]
    if stock:
        return stock_up(screen, color)
    if current_floor() in CRAFT_FLOORS:  # 先數材料，夠了直接合，不夠才買
        return [(CRAFT, find(screen, "share/mirror/shop/fuse_gift_assets.png", 0.88))]
    goods = shelf(color)
    if current_floor() in (1, 2, 3):  # 非目標的 4 級要 400 多、只抵一件 3 級，不買（使用者 12/26）
        goods = [g for g in goods if g[0] != 4 or missing_target(color, g[2])]
    gift = max((g for g in goods if g[0] >= 3), default=None)
    if gift:
        buying = True
        return [(f"點 {gift[0]} 級飾品", gift[2])]
    price = refresh_price(color)
    if price is None:
        print("  讀不到刷新價格")
        return None
    # 免費時的「0」常被讀成其他單一數字；個位數一律當作很便宜
    most, limit = REFRESH_MAX_PRICE, REFRESH_LIMIT
    if current_floor() in (1, 2, 3):
        most = settings.get("refresh_max_early")
    print(f"  沒看到要買的 3、4 級飾品，刷新價格讀到 {price}")
    if price <= most and refreshes < limit:
        button = find(screen, "share/mirror/shop/refresh_assets.png", 0.8)
        if not button:
            return None
        return [(f"刷新（第 {refreshes + 1} 次）", button)]
    leaving = True
    return [("離開商店", find(screen, "zh_cn/mirror/shop/leave_assets.png"))]


TOO_EXPENSIVE = 9999


def refresh_price(color):
    """刷新價格。錢不夠時數字變暗紅色、常被讀成 0，直接當成付不起。"""
    x0, y0, x1, y1 = REFRESH_PRICE_BOX
    blue, green, red = (color[y0:y1, x0:x1][..., i].astype(int) for i in range(3))
    if ((red > 110) & (red < 190) & (green < 25) & (blue < 25)).sum() > 100:
        return TOO_EXPENSIVE
    return read_price(color, REFRESH_PRICE_BOX)


SHELF_X, SHELF_Y = (936, 1166, 1397, 1627), (396, 626)  # 商店飾品格子的中心


def shelf(color):
    """這一頁買得到的飾品 [(等級, 價格, 位置)]。買過或錢不夠的會變暗，自然認不到。"""
    goods = []
    for y in SHELF_Y:
        for x in SHELF_X:
            tier = synth.shop_tier(color[y - 52:y - 4, x - 48:x + 4])
            price = tier and read_price(color, (x - 14, y + 67, x + 56, y + 99))
            if price:
                goods.append((tier, price, (x, y)))
    return goods


owned = set()  # 上次數材料時已經有的目標


def missing_target(color, point):
    """貨架上這件是還沒有的目標就回傳名稱，否則 None。"""
    x, y = point
    name = read_line(color, (x - 105, y + 98, x + 105, y + 136))
    return next((target for target, *_ in synth.TARGETS
                 if target not in owned and enhance.same_gift(target, name)), None)


def stock_up(screen, color):
    """第 4 層材料不夠合四件：買、刷新，直到湊齊或真的沒有辦法（使用者 12/25）。"""
    global buying, stock, stock_over, expected, one_plus
    money, price = read_price(color, SHOP_FUNDS), refresh_price(color)
    if money is None or price is None:
        print("  讀不到經費或刷新價格")
        return None
    craft = [(CRAFT, find(screen, "share/mirror/shop/fuse_gift_assets.png", 0.88))]
    have, missing = stock
    three, two, left = fuse.gap(have, missing)
    keep = enhance.PLUS_COST * (1 if one_plus else 2)  # 兩件強化要 600
    goods = sorted(shelf(color), key=lambda g: g[1])
    plan = fuse.buy_plan(have, missing, goods, money, keep)
    if not three and not two and not plan:  # 材料夠了，也沒有「多買一件、少合掉可以賣的」這種計畫要做完
        stock = None
        return craft
    room = money - max(0, keep - left)    # 合完剩的材料可以賣掉補，所以能花的是這麼多
    print(f"  補材料：還差 {three} 件 3 級、{two} 件 2 級，經費 {money}，扣掉強化要留的還能花 {room}")
    cheap = [g for g in goods if g[1] <= room]
    aims = [g for g in cheap if g[0] == 4 and missing_target(color, g[2])]
    big, small = [g for g in cheap if g[0] >= 3], [g for g in cheap if g[0] == 2]
    # 只靠 2 級三合一也湊得齊，但再刷下去就湊不起了：開始買 2 級
    need = fuse.two_only(have, missing)
    by_two = need * TWO_PRICE + max(0, need - len(small)) * price // 2
    # 這條路連 1 級都會合掉，剩下能賣的比較少，要留的錢另外算
    room_two = money - max(0, keep - fuse.value(fuse.plan_all({**have, 2: have[2] + need}, missing)[1]))
    last_chance = room_two - price < by_two <= room_two
    pick = (aims or plan or (big if three else []) or (small if two or last_chance else []) or [None])[0]
    if pick:
        buying = True
        if aims:
            stock[1] -= 1
            owned.add(missing_target(color, pick[2]))
        else:
            have[pick[0]] += 1
        return [(f"點 {pick[0]} 級飾品（{pick[1]}，補材料）", pick[2])]
    after = money - price
    button = find(screen, "share/mirror/shop/refresh_assets.png", 0.8)
    if button and refreshes < STOCK_REFRESH_LIMIT and after >= 0 and (
            after >= min(settings.get("stock_keep_money"), keep) or room - price >= CHEAPEST_GIFT):
        return [(f"刷新（第 {refreshes + 1} 次，{price}）", button)]
    if not one_plus and settings.get("on_one_plus") == settings.FIGHT:
        print("  留兩件強化的錢湊不齊四件，改成只留一件的（300）")
        one_plus = True
        return stock_up(screen, color)
    print("  買不起也刷不起了，重數一次材料")
    stock, stock_over, expected = None, True, (dict(have), missing)
    return craft


def leave_confirm(screen, color):
    """只有自己按過「離開」才確認。旗標等回到地圖才清，這一下沒按到還可以再按。"""
    if not leaving:
        return None
    return [("確認離開",
             find(screen, "share/mirror/shop/leave_shop_confirm_assets.png"))]


def leave_shop():
    """已經回到地圖：這間店的狀態歸零。"""
    global leaving, refreshes, crafted, stock, stock_over, recounts
    leaving, refreshes, crafted, stock, stock_over, recounts = False, 0, False, None, False, 0


BUTTON_TOP, BUTTON_BOTTOM = 650, 820  # 購買視窗按鈕列


def purchase_popup(screen, color):
    if not buying:
        return None
    # 標題「购买E.G.O饰品」也會比中按鈕範本，只在按鈕那一帶找
    button = find(screen[BUTTON_TOP:BUTTON_BOTTOM], "zh_cn/mirror/shop/purchase_assets.png")
    if not button:
        return None
    return [("購買", (button[0], button[1] + BUTTON_TOP))]


def gift_obtained(screen, color):
    # 很多對話框的「确认」長得一樣，看到標題寫著獲得飾品才按
    title = read(color[235:315, 600:1300])
    if "饰品" not in "".join(title.txts or ()) or "获得" not in "".join(title.txts or ()):
        return None
    return [("確認取得飾品",
             find(screen, "share/mirror/road_in_mir/ego_gift_get_confirm_assets.png"))]


def team_screen(screen, color):
    """戰鬥前編隊：使用者平常直接開打，不改隊伍。連續戰和一般戰的按鈕不同。"""
    for name in ("chaim_to_battle_assets", "normal_to_battle_assets"):
        button = find(screen, f"zh_cn/battle/{name}.png")
        if button:
            return [("開始戰鬥", button)]
    return None


HOLD_SECONDS = 1.2          # 長按多久
PORTRAIT = (908, 995)       # 單人出戰時浮士德頭像的位置
SANITY_BOX = (915, 1022, 957, 1054)  # 頭像右下的理智值
DEBUG_DIR = DATA / "debug"
TURN_BOX = (75, 88, 145, 132)   # 左上角回合數
WARNING_MARK = (742, 455, 1165, 522)  # 放棄獎勵提示框的文字
WARNING_CANCEL = (803, 700)
EGO_LIST_MARK = (440, 832, 562, 862)  # EGO 清單左下的「抗性信息」
TEMPLATE_DIR = ROOT / "templates"  # 自己從遊戲畫面裁的範本
EGO_MARKS = {"ego_label": (893, 784, 924, 801), "start_sign": (1006, 744, 1066, 767),
             "ego_label_normal": (897, 810, 920, 825),
             "overclock": (864, 888, 954, 908)}


_told = set()


def tell_once(message):
    """同一句話只印一次，免得洗版。"""
    if message not in _told:
        _told.add(message)
        print(message)


BOSS_FAILED = "頭目兩回合沒打死"
boss_retries = 0   # 目前這場戰鬥重試了幾次
turn_misreads = 0  # 連續幾次「讀到第 3 回合、再讀卻不是」


def is_floor4_boss(screen):
    """認背景門上的徽章。名字會被技能欄蓋住、頭目本體一直在動，都不可靠。
    實測：是這個頭目 0.8~1.0，其他畫面最高 0.39。"""
    image = load_gray(TEMPLATE_DIR / "boss4_bg_door.png")
    area = screen[0:760, 200:1600]
    return any(match(area, cv2.resize(image, None, fx=k, fy=k))[0] >= 0.7
               for k in (1.0, 0.95, 1.05, 0.9, 1.1))


PORTRAIT_TURN2 = (850, 995)  # 第 2 回合多一個行動格，頭像會左移


def faust_portrait(screen, color):
    """浮士德頭像的位置。侵蝕時頭像會變、認不出來，就看回合數。"""
    found = find_mark(screen, "faust_portrait", (500, 900, 1400, 1070), 0.75)
    if found:
        return PORTRAIT if abs(found[0] - PORTRAIT[0]) < 10 else found
    return PORTRAIT_TURN2 if read_price(color, TURN_BOX) == 2 else PORTRAIT


def sanity_at(portrait):
    """頭像右下的理智值，跟著頭像移動。"""
    x, y = portrait
    return (x + 7, y + 27, x + 49, y + 59)


def battle_select(screen, color):
    """只回傳頭像位置；開 EGO 之後的步驟在 run_battle。"""
    if current_floor() in (4, 5):
        # 只有使用者確認過打法的頭目才自動打
        if not find(screen, "share/battle/gear_right.png") and not ego_ready(color):
            return None
        # 第 5 層的戰鬥打法和第 4 層一樣（使用者指定），不必認是哪個頭目
        if current_floor() == 4 and not is_floor4_boss(screen):
            tell_once(f"  第 {current_floor()} 層這場戰鬥的打法還沒設定，請手動打")
            return None
        if ego_ready(color):
            return [("EGO 已選好，按 Enter", PORTRAIT)]
        turn = read_price(color, TURN_BOX)
        portrait = find_mark(screen, "faust_portrait", (500, 900, 1400, 1070), 0.75)
        if not portrait:
            return None
        if turn == 2:
            return [("頭目第 2 回合", portrait)]
        if turn == 3:
            return [(BOSS_FAILED, portrait)]
        if turn != 1:
            print(f"  頭目第 {turn} 回合的打法還沒設定，請手動打")
            return None
        return [("頭目戰：正常使用空洞", PORTRAIT)]
    # 侵蝕時只要 START 亮著就是選好了
    portrait = faust_portrait(screen, color)
    if (ego_ready(color) or (start_lit(color) and is_corroded(color, sanity_at(portrait)))
            or focused_ego_selected(screen, color)):
        return [("EGO 已選好，按 Enter", PORTRAIT)]
    # 右側齒輪出現才是真的可以選招；攻擊動畫中也認得到「胜率」。
    # 左側齒輪在頭目戰長得不一樣，不能拿來判斷
    if not find(screen, "share/battle/gear_right.png"):
        return None
    return [("長按浮士德頭像開 EGO", portrait)]


deselected = []  # 取消過一次選錯的卡


def floor_reward(screen, color):
    global buying
    cards = read_cards(color)
    refuse = find(screen, "zh_cn/mirror/road_in_mir/refuse_gift_assets.png", 0.85)
    if not cards or not refuse:
        return None
    confirm = ("選擇", (refuse[0] + 282, refuse[1]))
    count = selection_count(color, 835, 905, 1590, 1830)
    if count and count[0] == count[1]:
        buying = True
        # 已經選滿也要看選的對不對：可能是誤點到的
        wrong = [card for card in cards if is_selected(color, card)]
        if count[1] != 1 or not wrong or wrong[0] is best_card(cards):
            deselected.clear()
            return [confirm]
        if deselected:
            print("  選到的不是該選的卡，取消不掉，請手動改選")
            return None
        deselected.append(True)
        return [("取消選錯的卡", (wrong[0]["x"], 430))]
    for number, card in enumerate(cards, 1):
        owned = "（已持有）" if card["owned"] else ""
        print(f"  卡{number}：{card['tier']} 級{owned}，扣分 {card['penalty']}，{card['curse']}")
    best = best_card(cards)
    buying = True  # 選完會跳「取得飾品」，允許按確認
    # 「选择」按鈕在「拒绝饰品」右邊
    return [(f"選第 {cards.index(best) + 1} 張卡", (best["x"], 430)),
            confirm]


def theme_pack_screen(screen, color):
    floor, packs, refreshes = theme_pack.read_screen(color)
    if floor is None:
        return None
    set_floor(floor)
    floor_map.forget()  # 新的一層，地圖重新記
    print(f"  第 {floor} 層，卡包：{'、'.join(name for name, _ in packs)}，可刷新 {'？' if refreshes is None else refreshes} 次")
    normal = find(screen, "share/mirror/theme_pack/normal_assets.png")
    hard = find(screen, "share/mirror/theme_pack/hard_assets.png")
    current, wrong = ("困難", hard) if hard else ("普通", normal)
    if not (normal or hard):
        return None
    if (floor in theme_pack.HARD_FLOORS) != bool(hard):
        return [(f"切換難度（目前{current}）", wrong)]
    picked = theme_pack.choose(floor, packs, refreshes)
    if picked:
        return [(f"拖動卡包 {picked[0]}", (picked[1], 500))]
    if refreshes is None:
        print("  讀不到剩餘刷新次數，先不刷新也不觀測（避免白花星芒）")
        return None
    button = find(screen, "share/mirror/theme_pack/refresh_assets.png")
    if refreshes and button:
        return [(f"刷新卡包（剩 {refreshes} 次）", button)]
    if floor >= 2 and refreshes == 0:
        # 使用者指定：第 2 層以後刷新用完仍沒有目標包，就用主题卡包观测花星芒指定
        arrow = observing(screen)
        if arrow:
            return [("點卡包右上角的箭頭，打開观测清單", arrow)]
        return [("打開主题卡包观测", OBSERVE_BUTTON)]
    print("  刷新用完仍沒有要的卡包，請手動選")
    return None


OBSERVE_BUTTON = (282, 69)


def observing(screen):
    """观测打開後，卡包右上角的放大鏡會變成圓形箭頭。"""
    return find_mark(screen, "observe_arrow", (200, 280, 1750, 380))


def find_mark(screen, name, box, threshold=0.85):
    """在指定範圍找自己裁的範本，回傳畫面座標。"""
    x0, y0, x1, y1 = box
    score, (x, y) = match(screen[y0:y1, x0:x1], load_gray(TEMPLATE_DIR / f"{name}.png"))
    return (x + x0, y + y0) if score >= threshold else None


OBSERVE_CONFIRM = (1184, 871)


def confirm_lit(color):
    """清單下方的「确认」變亮＝有選到卡。實測亮度超過 130 的像素比例：沒選 0.057、選到 0.176。"""
    button = color[850:895, 1125:1245]
    return float((button.min(axis=2) > 130).mean()) > 0.11


def confirm_observe(hwnd):
    """按「确认」花星芒（使用者同意自動按），清單要關掉才算成功。"""
    if not confirm_lit(snapshot(hwnd, "observe_picked")):
        sys.exit("點了卡包但「确认」沒亮，請手動選。畫面在 debug 資料夾。")
    for attempt in (1, 2, 3):
        print("  按「确认」" if attempt == 1 else "  清單還開著，再按一次「确认」")
        click(hwnd, OBSERVE_CONFIRM, hold=0.12)
        pause(0.3)  # 游標太快移開，遊戲會不認這一下
        park(hwnd)
        for _ in range(6):
            pause(0.5)
            color = snapshot(hwnd, "observe_done")
            gray = cv2.cvtColor(color, cv2.COLOR_BGR2GRAY)
            if not find_mark(gray, "observe_list", (540, 140, 860, 250)):
                pause(1.0)
                return
        # 清單還開著代表沒扣星芒，按鈕仍亮著才可以再按
        if not confirm_lit(color):
            break
    sys.exit("按了「确认」清單沒關掉，請手動處理。畫面在 debug 資料夾。")


def run_observe(hwnd):
    """观测清單：捲到目標卡包，點它並按「确认」。"""
    floor, area = current_floor(), (1310, 600)

    def view(color):
        x0, y0, x1, y1 = theme_pack.LIST_AREA
        return cv2.cvtColor(color[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY)

    def scroll(notches):
        """遊戲一次滾輪訊號只捲一格（32 像素），要捲幾格就送幾次。"""
        control.require_ready(hwnd)
        control.move_to(hwnd, *area)
        for _ in range(abs(notches)):
            pause(0.05)
            control.wheel(hwnd, 1 if notches > 0 else -1)
        pause(0.35)

    def same_view(a, b):
        return cv2.matchTemplate(a, b, cv2.TM_CCOEFF_NORMED)[0, 0] > 0.97

    shown = theme_pack.list_floor(snapshot(hwnd, "observe_scan"))
    if shown != floor:
        sys.exit(f"观测清單寫的是第 {shown} 層，記錄是第 {floor} 層，不選。畫面在 debug/observe_scan.png。")

    # 首選整份清單都找不到，才找備用。
    # 一頁高 560 像素＝17 格，一次捲 15 格不會跳過整排；辨識漏字的話，再一次 4 格掃第二遍
    for keyword, speed in [(k, s) for k in theme_pack.WANTED.get(floor, []) for s in (15, 4)]:
        print(f"  在觀測清單找「{keyword}」")
        before = view(grab(hwnd)[1])
        for _ in range(15):  # 回最上面，捲到不會動為止
            scroll(15)
            now = view(grab(hwnd)[1])
            if same_view(before, now):
                break
            before = now
        patch = theme_pack.position_patch(floor, keyword, snapshot(hwnd, "observe_top"))
        previous, same = None, 0
        for _ in range(60):
            color = snapshot(hwnd, "observe_scan")
            found = theme_pack.find_in_list(keyword, color)
            hidden = theme_pack.hidden_top(keyword, color) if found else 0
            if hidden:  # 卡包上半截在畫面外，看不到「无法选择」和圖案，往回捲到整張露出來
                scroll(-(-hidden // 32))
                color = snapshot(hwnd, "observe_scan")
                found = theme_pack.find_in_list(keyword, color)
            if found:
                if found[1] is None:
                    # 再找下去會花星芒買備用的
                    sys.exit(f"「{found[0]}」已經在外面可以直接選，卻沒認出來。請按取消後手動選。"
                             "畫面在 debug/observe_scan.png。")
                if patch is not None and not theme_pack.same_patch(patch, color, found):
                    sys.exit(f"找到「{found[0]}」，但不是清單固定位置 {theme_pack.LIST_POSITION[floor, keyword]} 那一包，"
                             "不選。畫面在 debug/observe_top.png、observe_scan.png。")
                print(f"  清單找到「{found[0]}」，點選 {found[1]}")
                click(hwnd, found[1])
                pause(1.0)
                confirm_observe(hwnd)
                return
            now = view(color)
            same = same + 1 if previous is not None and same_view(previous, now) else 0
            if same >= 2:
                break  # 捲不動了
            previous = now
            scroll(-speed)
    sys.exit("观测清單捲到底也沒找到目標卡包，請手動選。畫面在 debug/observe_scan.png。")


def event_screen(screen, color):
    global buying
    # 選完之後的「繼續／前進」按鈕
    for name in ("continue_assets", "proceed_assets", "commence_assets"):
        button = find(screen, f"zh_cn/event/{name}.png")
        if button:
            return [("事件繼續", button)]
    items = event.read_panel(color)
    options = event.read_options(items)
    checker = None if options else event.best_checker(color, items)
    if checker:
        # 選完罪人後「開始」按鈕亮起，由事件結果那組處理
        return [(f"判定：選成功率「{checker[0]}」的罪人", checker[1])]
    if not options:
        skip = find(screen, "share/event/skip_assets.png", THRESHOLD["事件"])
        return [("跳過劇情", skip)]
    for number, (text, _) in enumerate(options, 1):
        print(f"  選項{number}：{text}")
    best = event.best_option(options)
    if best is None:
        print("  所有選項都是戰鬥，請手動選")
        return None
    buying = True  # 選項常會給飾品，允許按取得確認
    return [(f"選第 {best[0] + 1} 個選項", best[2])]


def event_continue(screen, color):
    for name in ("continue_assets", "proceed_assets", "commence_assets"):
        button = find(screen, f"zh_cn/event/{name}.png")
        if button:
            return [("事件繼續", button)]
    return None


def map_zoomed_out(screen, color):
    print("  地圖縮到最遠了，請用滑鼠滾輪放大回預設大小再重跑")
    return None


# (畫面名稱, 用來認畫面的範本, 處理函式)。認到畫面才會找按鈕，避免誤按長得一樣的「確認」
SCREENS = [
    ("主題包", "share/mirror/theme_pack/feature_theme_pack_assets.png", theme_pack_screen),
    # 彈窗會蓋在別的畫面上（背後標題還看得到），要先檢查
    ("取得飾品", "share/mirror/road_in_mir/ego_gift_get_confirm_assets.png", gift_obtained),
    ("遭遇戰獎勵卡", "zh_cn/mirror/road_in_mir/select_encounter_reward_card_assets.png", reward_card),
    ("購買飾品", "zh_cn/mirror/shop/purchase_assets.png", purchase_popup),
    ("節點資訊", "share/mirror/road_in_mir/enter_assets.png", node_popup),
    ("編隊", "zh_cn/battle/chaim_to_battle_assets.png", team_screen),
    ("編隊", "zh_cn/battle/normal_to_battle_assets.png", team_screen),
    ("地圖", "share/mirror/mybus_default_distance.png", map_screen),
    ("地圖（縮太遠）", "share/mirror/mybus_maximum_distance.png", map_zoomed_out),
    ("離開商店確認", "share/mirror/shop/leave_shop_confirm_assets.png", leave_confirm),
    ("戰鬥選招", "share/battle/win_rate_assets.png", battle_select),
    ("樓層結算獎勵", "zh_cn/mirror/road_in_mir/refuse_gift_assets.png", floor_reward),
    ("事件結果", "zh_cn/event/continue_assets.png", event_continue),
    ("事件結果", "zh_cn/event/proceed_assets.png", event_continue),
    ("事件結果", "zh_cn/event/commence_assets.png", event_continue),
    ("事件", "share/event/skip_assets.png", event_screen),
    ("商店", "zh_cn/mirror/shop/leave_assets.png", shop),
]


def grab(hwnd):
    """回傳 (灰階, BGR) 兩張圖。"""
    width, height, bgra = win.capture_client(hwnd)
    if (width, height) != (win.WIDTH, win.HEIGHT):
        win.resize_client(hwnd, win.WIDTH, win.HEIGHT)
        time.sleep(1.0)
        width, height, bgra = win.capture_client(hwnd)
    if (width, height) != (win.WIDTH, win.HEIGHT):
        sys.exit(f"視窗內容區變成 {width}x{height}，停止。")
    color = np.frombuffer(bgra, np.uint8).reshape(height, width, 4)[..., :3].copy()
    return cv2.cvtColor(color, cv2.COLOR_BGR2GRAY), color


def stop_requested():
    return status.stop_now or bool(win.user32.GetAsyncKeyState(STOP_KEY) & 0x8001)


def pause(seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if stop_requested():
            raise status.UserStop("收到停止，已停下")
        time.sleep(0.02)


control.idle = pause  # 遊戲不在最前面、暫停等待時也能按停止


def press(hwnd, key):
    control.tap_key(hwnd, key)


def click(hwnd, point, hold=0.05):
    control.require_ready(hwnd)
    control.move_to(hwnd, *point)
    pause(0.08)
    control.button_down(hwnd)
    try:
        # 長按途中一直把游標釘在原位，使用者動到滑鼠也不會中斷
        end = time.monotonic() + hold
        while time.monotonic() < end:
            control.move_to(hwnd, *point)
            pause(0.05)
    finally:
        control.button_up(hwnd)


def park(hwnd):
    control.move_to(hwnd, *PARK)


def drag_down(hwnd, point, distance=450):
    """按住卡包往下拖。"""
    x, y = point
    control.require_ready(hwnd)
    control.move_to(hwnd, x, y)
    pause(0.2)
    control.button_down(hwnd)
    try:
        for step in range(1, 21):
            control.move_to(hwnd, x, y + distance * step // 20)
            time.sleep(0.02)
        pause(0.2)
    finally:
        control.button_up(hwnd)
    pause(2.0)  # 等進場動畫


def snapshot(hwnd, name):
    """存下每一步的畫面，方便事後檢查。"""
    color = grab(hwnd)[1]
    if not settings.get("save_debug"):
        return color
    DEBUG_DIR.mkdir(exist_ok=True)
    cv2.imencode(".png", color)[1].tofile(DEBUG_DIR / f"{name}.png")
    return color


def mark_score(gray, name):
    x0, y0, x1, y1 = EGO_MARKS[name]
    image = load_gray(TEMPLATE_DIR / f"{name}.png")
    # 有兩個技能格時，START 和卡片的位置會左右移動，往兩側多找一些
    return match(gray[y0 - 25:y1 + 45, x0 - 150:x1 + 200], image)


def start_lit(color):
    """右側亮起 START：已經有選招。"""
    return mark_score(cv2.cvtColor(color, cv2.COLOR_BGR2GRAY), "start_sign")[0] >= 0.8


def overclock_card(color, threshold=0.8):
    """技能格上超頻 EGO 卡片的位置，找不到回傳 None。"""
    score, (x, y) = mark_score(cv2.cvtColor(color, cv2.COLOR_BGR2GRAY), "overclock")
    x0, y0 = EGO_MARKS["overclock"][:2]
    return (x + x0 - 150, y + y0 - 25) if score >= threshold else None


def other_skill_glow(color):
    """超頻卡上方亮起來的比例，找不到超頻卡回傳 None。

    只看卡片上方 112~150 像素：再低會碰到火焰和「共鸣」緞帶（12/25 第 3 層王第 2 回合誤判過）。
    實測：選到一般技能 0.17，選到 EGO 全是 0。"""
    card = overclock_card(color)
    if not card:
        return None
    x, y = card
    hsv = cv2.cvtColor(color[y - 150:y - 112, x - 45:x + 45], cv2.COLOR_BGR2HSV)
    bright = (hsv[..., 1].astype(int) > 120) & (hsv[..., 2].astype(int) > 170)
    return float(bright.mean())


def other_skill_lit(color):
    """超頻卡上方有亮起來的技能＝P 選到的是一般技能。找不到超頻卡也算。"""
    glow = other_skill_glow(color)
    return glow is None or glow > 0.05


def focused_ego_selected(screen, color):
    """停下後重跑用：集中戰、START 亮著、沒有亮起一般技能。"""
    return (start_lit(color) and not find(screen, "share/battle/gear_left.png")
            and bool(overclock_card(color)) and not other_skill_lit(color))


def ego_ready(color):
    """START 亮起且看得到「EGO」字樣。寧可判定沒選好：OVERCLOCK 圖樣就算
    沒被選中也一直在格子裡，不能拿來當依據。"""
    gray = cv2.cvtColor(color, cv2.COLOR_BGR2GRAY)
    return start_lit(color) and (mark_score(gray, "ego_label")[0] >= 0.8
                                 or mark_score(gray, "ego_label_normal")[0] >= 0.85)


DRAG_TRIES = 4      # P 選到一般技能時，手動拖幾次還沒選到就停
COLUMN_WIDTH = 121  # 相鄰技能格的水平距離


def column_count(left, right):
    """非集中戰的技能格數（做法參考 AALC）。"""
    return max(1, int((right[0] - 75 - (left[0] + 70)) / 109))


DRAG_SEARCH_TOP = 750  # 拖曳中技能卡會整排下移約 140 像素，整個下半畫面都要找


def card_while_dragging(color):
    """拖曳中超頻卡片的位置，找不到回傳 None。"""
    gray = cv2.cvtColor(color, cv2.COLOR_BGR2GRAY)
    image = load_gray(TEMPLATE_DIR / "overclock.png")
    score, (x, y) = match(gray[DRAG_SEARCH_TOP:], image)
    print(f"  拖曳中卡片相似度 {score:.2f}")
    # 沒有卡片的畫面實測最高 0.71，門檻要高於它
    return (x, y + DRAG_SEARCH_TOP) if score >= 0.8 else None


DRAG_SHIFT = 60  # 真的拖起來時，超頻卡會往下移約 140 像素；沒拖起來完全不動


def drag_to_ego(hwnd, left, right, slot):
    """從左齒輪拖到超頻卡片。拖的途中視角會移動，所以邊拖邊重新找卡片。

    已經有選招時，按住左齒輪只會取消它、拖不起來，這時回傳 False，要再拖一次（12/25 實機）。"""

    def move(start, end):
        for step in range(1, 16):
            control.move_to(hwnd, start[0] + (end[0] - start[0]) * step / 15,
                            start[1] + (end[1] - start[1]) * step / 15)
            time.sleep(0.012)
        return end

    control.require_ready(hwnd)
    at = move(left, left)
    pause(0.2)
    control.button_down(hwnd)
    try:
        pause(0.2)
        # 稍微拖開讓卡片移到定位，再看它實際在哪
        at = move(at, (left[0] + 60, left[1] + 40))
        for attempt in (1, 2):
            pause(0.45)
            card = card_while_dragging(snapshot(hwnd, f"battle_3_drag_{attempt}"))
            if not card:
                break  # 找不到就原地放開，寧可沒選到也不要亂選
            if card[1] - slot[1] < DRAG_SHIFT:
                return False
            print(f"  拖曳中卡片位置 {card}")
            at = move(at, (card[0], card[1] - 25))
        for _ in range(1, column_count(left, right) if card else 1):
            at = move(at, (at[0] + COLUMN_WIDTH, at[1]))
        pause(0.3)
        return True
    finally:
        control.button_up(hwnd)


SANITY_READS = 40


def is_corroded(color, box=SANITY_BOX):
    """紅底只用來篩選疑似負理智。只有讀到完整的 -45 才算侵蝕；紅底但讀不清楚回傳 None。"""
    x0, y0, x1, y1 = box
    crop = color[y0:y1, x0:x1]
    blue, green, red = (crop[..., i].astype(int) for i in range(3))
    red_ratio = ((red > 90) & (red > 2 * green) & (red > 2 * blue)).mean()
    if red_ratio <= 0.15:
        return False
    sanity = read_negative_sanity(crop)
    return None if sanity is None else sanity == -45


def check_corroded(hwnd, name, box=SANITY_BOX):
    """侵蝕時 WARNING 動畫會一直蓋住理智數字，讀不清楚就重新截圖再讀。

    實測（12/23）每張約三成讀得到，最長連續 8 張讀不到。"""
    for _ in range(SANITY_READS):
        result = is_corroded(snapshot(hwnd, name), box)
        if result is not None:
            return result
        pause(0.25)
    sys.exit(f"紅底理智數字讀了 {SANITY_READS} 次都不清楚，無法確認是否侵蝕，停止選招。")


def open_ego_list(hwnd, portrait, tries=3, sanity_box=None):
    """長按頭像打開 EGO 清單，回傳空洞卡片位置。

    戰鬥開頭的對白期間可能按不開，所以多試幾次。"""
    card = find_ego_card(snapshot(hwnd, "battle_1_ego_list"), "空洞")
    if card:
        return card  # 清單本來就開著
    for attempt in range(1, tries + 1):
        click(hwnd, portrait, HOLD_SECONDS)
        pause(1.0)
        card = find_ego_card(snapshot(hwnd, "battle_1_ego_list"), "空洞")
        if card:
            return card
        if check_corroded(hwnd, "battle_1_ego_list", sanity_box or SANITY_BOX):
            return None  # 侵蝕中打不開清單
        print(f"  清單沒打開（第 {attempt} 次），稍等再試")
        pause(1.5)
    sys.exit("打不開 EGO 清單或找不到「空洞」，停止。畫面在 debug 資料夾。")


def run_normal_ego(hwnd, portrait):
    """第 4 層頭目：正常使用空洞（不超頻）：開清單 → 點一下空洞 → P → Enter。"""
    if check_corroded(hwnd, "battle_0_start"):
        print("  理智 -45，直接按 P")
        finish_turn(hwnd)
        return
    card = open_ego_list(hwnd, portrait)
    if not card:
        print("  理智 -45，直接按 P")
        finish_turn(hwnd)
        return
    print(f"  點一下空洞（不超頻） {card}")
    click(hwnd, card)
    pause(0.8)
    click(hwnd, card)  # 再點一次確認
    pause(1.5)
    color = snapshot(hwnd, "boss_1_ego_chosen")
    if not find(cv2.cvtColor(color, cv2.COLOR_BGR2GRAY), "share/battle/win_rate_assets.png"):
        sys.exit("點了空洞之後沒回到選招畫面，停止。畫面在 debug 資料夾。")
    drag_to_enemy_slot(hwnd, (portrait[0], portrait[1] - 125))  # 技能卡在頭像正上方
    park(hwnd)
    for _ in range(5):
        pause(0.4)
        if ego_ready(snapshot(hwnd, "boss_3_dragged")):
            start_turn(hwnd)
            return
    sys.exit("拖曳後沒確認到 EGO，請檢查後自己按 Enter。畫面在 debug 資料夾。")


BOSS_SLOTS = 4                 # 绝望骑士第 1 回合的行動槽數
EGO_SLOT_CARD = (908, 870)     # 技能格裡空洞卡的位置


# 鏡頭遠近因王而異：第 4 層約 1.0（槽距 56），第 5 層「玫瑰告示牌」約 1.55（槽距 86）
SLOT_SCALES = (0.9, 0.95, 1.0, 1.05, 1.1, 1.4, 1.45, 1.5, 1.55, 1.6)


def slot_badges(color):
    """每個行動槽上方有一個方框，下面是黃色速度數字；不管裡面是什麼圖示都一樣。
    回傳 [(x, y)]。第 4 層方框太小認不齊，只用在第 5 層。"""
    hsv = cv2.cvtColor(color, cv2.COLOR_BGR2HSV).astype(int)
    yellow = (hsv[..., 0] >= 18) & (hsv[..., 0] <= 35) & (hsv[..., 1] > 110) & (hsv[..., 2] > 200)
    edges = cv2.Canny(cv2.cvtColor(color, cv2.COLOR_BGR2GRAY), 60, 160)
    found = []
    for contour in cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)[0]:
        x, y, w, h = cv2.boundingRect(contour)
        if not (20 <= w <= 40 and 20 <= h <= 40 and 0.8 <= w / h <= 1.25
                and 150 < y < 650 and 560 < x < 1700):
            continue
        if cv2.contourArea(cv2.convexHull(contour)) < 0.7 * w * h:
            continue
        under = yellow[y + h + 3:y + h + int(1.5 * h) + 6, x:x + w]
        if under.size == 0 or not 0.06 < under.mean() < 0.6:
            continue
        center = (x + w // 2, y + h // 2)
        if all(abs(center[0] - a) > 20 or abs(center[1] - b) > 20 for a, b in found):
            found.append(center)
    return sorted(found)


seen_slots = {"count": 0}  # 拖曳前數到的王的槽數；拖曳中左邊常被擋住


def boss_row_slots(color):
    """第 5 層：王是方框最多的那一排（小怪只有一兩格）。回傳 (第 1 格位置, 槽距)。"""
    badges = slot_badges(color)
    rows = [[(x, y) for x, y in badges if abs(y - row_y) <= 15] for _, row_y in badges]
    row = sorted(max(rows, key=lambda r: (len(r), max(r)), default=[]))
    gaps = [b[0] - a[0] for a, b in zip(row, row[1:]) if b[0] - a[0] > 40]
    if not gaps:
        return None
    spacing = min(gaps)
    # 方框偶爾漏掉一格：往左右一格找黃色速度數字（實測有槽 0.1 以上、沒槽 0）
    hsv = cv2.cvtColor(color, cv2.COLOR_BGR2HSV).astype(int)
    yellow = (hsv[..., 0] >= 18) & (hsv[..., 0] <= 35) & (hsv[..., 1] > 110) & (hsv[..., 2] > 200)

    def has_digit(x, y):
        area = yellow[int(y + 0.24 * spacing):int(y + 0.64 * spacing),
                      max(int(x - 0.16 * spacing), 0):int(x + 0.16 * spacing)]
        return area.size > 0 and area.mean() > 0.06

    # 「2」筆畫細、又被紅線壓到時數字會不夠（12/25 少數一格），所以也認上方的頭／身體圖示
    gray = cv2.cvtColor(color, cv2.COLOR_BGR2GRAY)
    parts = [load_gray(TEMPLATE_DIR / f"{name}.png") for name in ("slot_head", "slot_body")]

    def has_part(x, y):
        area = gray[int(y) - 28:int(y) + 28, max(int(x) - 28, 0):int(x) + 28]
        return area.shape == (56, 56) and max(match(area, part)[0] for part in parts) >= 0.5  # 有 0.67 以上、沒有 0.29 以下

    for side in (-1, 1):
        for _ in range(3):
            x, y = row[0] if side < 0 else row[-1]
            if not (has_digit(x + side * spacing, y) or has_part(x + side * spacing, y)):
                break
            row = sorted(row + [(x + side * spacing, y)])
    count = max(seen_slots["count"], round((row[-1][0] - row[0][0]) / spacing) + 1)
    seen_slots["count"] = count
    right_x, row_y = row[-1]
    return (int(right_x - (count - 1) * spacing), int(row_y + 1.12 * spacing)), int(spacing)


def enemy_slots(color, strict=True):
    """回傳 (對面最左邊行動槽的位置, 槽間距)，找不到回傳 None。

    用槽上方的部位圖示定位，再往左右一格一格看圖示和下面的黃色速度數字。
    數到剛好 BOSS_SLOTS 格才算；strict=False 時不足也接受，用看得到的最左格。"""
    if current_floor() == 5:
        return boss_row_slots(color)
    gray = cv2.cvtColor(color, cv2.COLOR_BGR2GRAY)
    x0, y0, x1, y1 = 600, 180, 1650, 700
    best = None  # (分數, x, y, 比例, 圖示)
    # 拖曳中行動槽會亮起來，圖示明暗不同，兩種範本都比
    for name in ("slot_part", "slot_part_lit"):
        icon = load_gray(TEMPLATE_DIR / f"{name}.png")
        for scale in SLOT_SCALES:
            score, (x, y) = match(gray[y0:y1, x0:x1], cv2.resize(icon, None, fx=scale, fy=scale))
            if score >= 0.75 and (best is None or score > best[0]):
                best = (score, x + x0, y + y0, scale)
    if not best:
        return None
    _, sx, sy, scale = best
    spacing = 56 * scale
    icons = [cv2.resize(load_gray(TEMPLATE_DIR / f"{name}.png"), None, fx=scale * f, fy=scale * f)
             for name in ("slot_part", "slot_part_lit") for f in (0.95, 1, 1.05)]
    hsv = cv2.cvtColor(color, cv2.COLOR_BGR2HSV)
    yellow = (hsv[..., 0] >= 18) & (hsv[..., 0] <= 35) & (hsv[..., 1] > 110) & (hsv[..., 2] > 200)

    def occupied(x):
        """有槽：圖示 0.54 以上或被箭頭蓋住但有數字；沒槽：圖示 0.36 以下、沒數字（12/23 實測）。"""
        x, r = int(x), int(24 * scale)
        area = gray[int(sy) - r:int(sy) + r, max(x - r, 0):x + r]
        if any(area.shape[0] < i.shape[0] or area.shape[1] < i.shape[1] for i in icons):
            return False
        score = max(match(area, i)[0] for i in icons)
        digit = yellow[int(sy + 12 * scale):int(sy + 38 * scale), max(x - int(9 * scale), 0):x + int(9 * scale)].mean()
        return score >= 0.6 or (score >= 0.42 and digit > 0.03)

    left = right = 0
    while left > -BOSS_SLOTS and occupied(sx + (left - 1) * spacing):
        left -= 1
    while right < BOSS_SLOTS and occupied(sx + (right + 1) * spacing):
        right += 1
    count = right - left + 1
    if count != BOSS_SLOTS and (strict or count < 2):
        return None
    return (int(sx + left * spacing), int(sy + 65 * scale)), int(spacing)


def rose_red_slot(color, first, spacing):
    """第 5 層「玫瑰告示牌」第 2 回合：紅色技能在從左數第幾格（0 開始），沒有就回傳 None。

    12/25 截到的 5 場：指到紅色（上方骷髏＝頭）2143、2731 都贏，指到綠色（肋骨＝身體）
    1154~1550 都輸，使用者要試指紅色。只有這隻王有這個技能圖，其他王不受影響。"""
    gray = cv2.cvtColor(color, cv2.COLOR_BGR2GRAY)

    def outline(image):  # 行動槽會一直閃，亮度不可靠，只比輪廓
        image = cv2.GaussianBlur(image.astype(np.float32), (0, 0), 1)
        return cv2.magnitude(cv2.Sobel(image, cv2.CV_32F, 1, 0), cv2.Sobel(image, cv2.CV_32F, 0, 1))

    head = load_gray(TEMPLATE_DIR / "slot_head.png")
    reds = [outline(load_gray(TEMPLATE_DIR / f"rose_red_{n}.png")) for n in (1, 2, 3)]
    scores = []  # [(第幾格, 骷髏分數, 紅色技能分數)]
    for index in range(BOSS_SLOTS):
        x, y = int(first[0] + index * spacing), int(first[1])
        badge, skill = gray[max(y - 123, 0):y - 67, x - 28:x + 28], gray[max(y - 36, 0):y + 36, x - 36:x + 36]
        if badge.shape != (56, 56) or skill.shape != (72, 72):
            continue
        scores.append((index, match(badge, head)[0], max(match(outline(skill), red)[0] for red in reds)))
    # 至少一格確定是紅色技能才算這隻王；箭頭壓住的那格分數會低一點，所以取最左邊時放寬。
    # 實測骷髏 0.8 以上、肋骨 0.6 以下；紅色技能 0.74 以上（被箭頭壓住 0.55 以上）、有骷髏但不是紅色 0.3 以下
    if not any(head_score >= 0.7 and red >= 0.64 for _, head_score, red in scores):
        return None
    return next(index for index, head_score, red in scores if head_score >= 0.7 and red >= 0.45)


def on_enemy_slot(color):
    """游標壓在敵方行動槽上時，畫面上方中間會出現對決判定：
    「单方面攻击」，或可以拼點時的「绝对优势／优势／均势／劣势」。"""
    text = "".join(read(color[0:70, 700:1220]).txts or ())
    return any(word in text for word in ("单方面", "优势", "均势", "劣势"))


def same_slot(new, old, spacing):
    """重新定位只修鏡頭的小幅移動。差到半格以上代表是圖示被擋住算錯了，不採用。"""
    return old is None or abs(new[0] - old[0]) <= spacing * 0.6


def drag_to_enemy_slot(hwnd, card=None, rose=False):
    """按住空洞卡拖到對面第一個行動槽；rose=True 時優先拖到玫瑰告示牌的紅色技能。
    回傳的一律是第一格的位置。"""

    def move(start, end):
        for step in range(1, 16):
            control.move_to(hwnd, start[0] + (end[0] - start[0]) * step / 15,
                            start[1] + (end[1] - start[1]) * step / 15)
            time.sleep(0.015)
        return end

    card = card or EGO_SLOT_CARD
    control.require_ready(hwnd)
    if current_floor() == 5:
        seen_slots["count"] = 0
        boss_row_slots(snapshot(hwnd, "boss_1_slots"))
        print(f"  王有 {seen_slots['count']} 個行動槽")
    at = move(card, card)
    found, spacing, red = None, None, None
    pause(0.2)
    control.button_down(hwnd)
    try:
        pause(0.2)
        at = move(at, (card[0], card[1] - 200))
        for attempt in (1, 2):
            pause(0.5)
            shot = snapshot(hwnd, f"boss_2_drag_{attempt}")
            # 游標壓在行動槽上時，上方會出現「单方面攻击」，這時不要再動
            if attempt > 1 and on_enemy_slot(shot):
                break
            slots = enemy_slots(shot)
            for _ in range(6):  # 特效、箭頭會暫時蓋住，多看幾次
                if slots or found:
                    break
                pause(0.4)
                shot = snapshot(hwnd, f"boss_2_drag_{attempt}")
                slots = enemy_slots(shot)
            if not slots and not found:
                slots = enemy_slots(shot, strict=False)
            target = None
            if slots and same_slot(slots[0], found, slots[1]):
                target, spacing = slots
                found = target
            if not target and found:
                break  # 已經對準過就不要再動
            if not target:
                print("  拖曳中找不到行動槽")
                break  # 找不到就原地放開，由後面的檢查停下
            if rose and red is None:
                red = rose_red_slot(shot, target, spacing)
            if red:
                target = (target[0] + red * spacing, target[1])
                print(f"  紅色技能在第 {red + 1} 格，拖過去 {target}")
            else:
                print(f"  拖到第一個行動槽 {target}")
            at = move(at, target)
        pause(0.4)
    finally:
        control.button_up(hwnd)
    return found, spacing


def drag_card_to(hwnd, card, target):
    """把技能格的卡拖到指定位置。"""

    def move(start, end):
        for step in range(1, 16):
            control.move_to(hwnd, start[0] + (end[0] - start[0]) * step / 15,
                            start[1] + (end[1] - start[1]) * step / 15)
            time.sleep(0.015)
        return end

    control.require_ready(hwnd)
    at = move(card, card)
    pause(0.2)
    control.button_down(hwnd)
    try:
        pause(0.2)
        at = move(at, (card[0], card[1] - 200))
        pause(0.5)  # 等鏡頭拉近到定位
        if current_floor() == 5:
            slots = boss_row_slots(snapshot(hwnd, "boss_4_before"))
            if slots:
                (x, y), spacing = slots
                if same_slot((x + spacing, y), target, spacing):
                    target = (x + spacing, y)
                print(f"  拖曳中第 2 格在 {target}")
        move(at, target)
        pause(0.4)
    finally:
        snapshot(hwnd, "boss_4_slot2")  # 放開前留一張，方便檢查落點
        control.button_up(hwnd)


def run_boss_turn2(hwnd, portrait):
    """第 2 回合：空洞對第 1 個行動槽，第二欄隨便一招對第 2 個。
    兩個技能欄和理智框的位置都從頭像推算。"""
    px, py = portrait
    sanity_box = (px + 7, py + 27, px + 49, py + 59)
    cards = [(px + 2, py - 127), (px + 115, py - 127)]
    if check_corroded(hwnd, "battle_0_start", sanity_box):
        sys.exit("第 2 回合理智 -45，打法沒設定，請手動打。")
    card = open_ego_list(hwnd, portrait, sanity_box=sanity_box)
    if not card:
        sys.exit("打不開 EGO 清單（理智 -45），請手動打。")
    print(f"  點一下空洞（不超頻） {card}")
    click(hwnd, card)
    pause(0.8)
    click(hwnd, card)  # 再點一次確認
    pause(1.5)
    color = snapshot(hwnd, "boss_1_ego_chosen")
    if not find(cv2.cvtColor(color, cv2.COLOR_BGR2GRAY), "share/battle/win_rate_assets.png"):
        sys.exit("點了空洞之後沒回到選招畫面，停止。畫面在 debug 資料夾。")
    first, spacing = drag_to_enemy_slot(hwnd, cards[0], rose=current_floor() == 5)
    park(hwnd)
    pause(1.0)
    if not first:
        sys.exit("第一招沒找到行動槽，請手動拖。畫面在 debug 資料夾。")
    # 拖第二招時箭頭和說明會蓋住圖示，直接用第一招算出的位置往右一格
    second = (first[0] + spacing, first[1])
    print(f"  拖到第 2 個行動槽 {second}")
    drag_card_to(hwnd, cards[1], second)
    park(hwnd)
    pause(1.0)
    snapshot(hwnd, "boss_5_turn2_done")
    # 兩個技能欄都選好 START 才會亮起
    for _ in range(5):
        if start_lit(snapshot(hwnd, "boss_5_turn2_done")):
            start_turn(hwnd)
            return
        pause(0.4)
    sys.exit("兩招拉完但 START 沒亮，請手動確認。畫面在 debug 資料夾。")


def run_battle(hwnd, portrait):
    """1~3 層：超頻空洞、按 P（沒選到才手動選）、按 Enter。"""
    box = sanity_at(portrait)
    if check_corroded(hwnd, "battle_0_start", box):
        print("  理智 -45，直接按 P")
        finish_turn(hwnd)
        return
    color = grab(hwnd)[1]
    x0, y0, x1, y1 = box
    sanity = read_negative_sanity(color[y0:y1, x0:x1])
    print(f"  第 {read_price(color, TURN_BOX)} 回合，理智 {read_price(color, box) if sanity is None else sanity}")
    if overclock_card(color) and not start_lit(color):
        print("  空洞已經超頻放進技能格，直接選它")
    else:
        card = open_ego_list(hwnd, portrait, sanity_box=box)
        if not card:
            print("  理智 -45，直接按 P")
            finish_turn(hwnd)
            return
        if not ego_usable(grab(hwnd)[1], card):
            hollow_unusable(hwnd)
            return
        print(f"  長按空洞超頻 {card}")
        click(hwnd, card, HOLD_SECONDS)
        pause(0.8)
        snapshot(hwnd, "battle_2_overclocked")
        print(f"  點擊空洞確定使用 {card}")
        click(hwnd, card)
        pause(1.5)
        color = snapshot(hwnd, "battle_2_ego_chosen")
        if not find(cv2.cvtColor(color, cv2.COLOR_BGR2GRAY), "share/battle/win_rate_assets.png"):
            sys.exit("點了空洞之後沒回到選招畫面，停止。畫面在 debug 資料夾。")
    if start_lit(color) or not overclock_card(color):
        sys.exit("找不到超頻的空洞卡片，或已經有選招，請手動選。")
    press(hwnd, 0x50)  # P
    if not wait_ego(hwnd, "battle_3_after_p") and not second_p(hwnd):
        pick_ego_by_hand(hwnd)
    start_turn(hwnd)


battle_restarts = 0   # 這場戰鬥因為空洞不能用重試了幾次


def ego_usable(color, card):
    """EGO 卡片能不能用。資源不足時整張變暗（圖案亮度 40，正常 103）。"""
    x, _ = map(int, card)
    return color[300:480, x - 90:x + 90].max(axis=2).mean() > 70


def hollow_unusable(hwnd):
    """第 1~3 層空洞資源不足：先重試關卡賭爆擊；重試過還是這樣，就用一般技能打（使用者 12/25）。"""
    global battle_restarts
    snapshot(hwnd, "ego_unusable")
    most = settings.get("battle_restarts")
    if battle_restarts < most:
        battle_restarts += 1
        print(f"  空洞資源不足，重試關卡（第 {battle_restarts}/{most} 次）")
        restart_battle(hwnd)
        return
    print("  重試過還是不能用空洞，這回合用一般技能")
    for blank in ((250, 700), (960, 1055), (1500, 1000)):  # 點空白處關掉 EGO 清單
        if not ego_list_open(grab(hwnd)[0]):
            break
        tap(hwnd, blank)
        pause(0.5)
    if ego_list_open(grab(hwnd)[0]):
        sys.exit("EGO 清單關不掉，請手動關閉。畫面在 debug 資料夾。")
    finish_turn(hwnd, damage=True)


def p_chose_ego(hwnd):
    """第一次 P 有沒有選到 EGO。集中戰超頻動畫常蓋住「EGO」字樣，改看上方有沒有亮起一般技能。

    選到 EGO 時實測都是 0，所以只要有一點亮就當成沒選到：多按一次 P 也打得出 EGO。"""
    seen = 0
    for _ in range(8):  # 火焰動畫有時會蓋住卡片，多看幾次
        color = snapshot(hwnd, "battle_3_after_p")
        if ego_ready(color):
            return True
        if find(cv2.cvtColor(color, cv2.COLOR_BGR2GRAY), "share/battle/gear_left.png"):
            return False
        glow = other_skill_glow(color)
        if glow is not None and start_lit(color):
            if glow >= 0.01:
                return False
            seen += 1
            if seen == 2:  # 連續兩張都沒亮才算，動畫剛開始時可能還沒亮起來
                return True
        pause(0.25)
    return False


def press_damage(hwnd):
    """再按 P，直到「伤害」亮起來。已經亮著就不按，免得取消選招。"""
    for _ in range(3):
        if damage_lit(snapshot(hwnd, "battle_3_after_p2")):
            return True
        press(hwnd, 0x50)
        for _ in range(4):
            pause(0.35)
            if damage_lit(snapshot(hwnd, "battle_3_after_p2")):
                return True
    return False


def second_p(hwnd):
    """第 1~3 層：第一次 P 是「勝率」，沒選到 EGO 就一律再按一次變成「傷害」（使用者 12/26，不分集中戰）。"""
    if p_chose_ego(hwnd):
        return True
    print("  第一次 P 沒選到 EGO，再按一次 P（傷害）")
    press_damage(hwnd)
    for _ in range(5):
        color = snapshot(hwnd, "battle_3_after_p2")
        if ego_ready(color) or focused_ego_selected(cv2.cvtColor(color, cv2.COLOR_BGR2GRAY), color):
            return True
        pause(0.35)
    return False


def wait_ego(hwnd, name, tries=3):
    """等到看得出選的是 EGO。"""
    for _ in range(tries):
        pause(0.35)
        if ego_ready(snapshot(hwnd, name)):
            return True
    return False


def pick_ego_by_hand(hwnd):
    """按 P 沒確認到 EGO 時：非集中戰用拖的，集中戰用點的。"""
    for _ in range(8):  # 火焰動畫有時會蓋住卡片，多看幾次
        color = snapshot(hwnd, "battle_3_before_pick")
        slot = overclock_card(color)
        if slot:
            break
        pause(0.25)
    gray = cv2.cvtColor(color, cv2.COLOR_BGR2GRAY)
    if not slot:
        sys.exit("按 P 之後找不到超頻的空洞卡片，請手動選。")
    left = find(gray, "share/battle/gear_left.png")
    right = find(gray, "share/battle/gear_right.png") or (slot[0] + 120, slot[1] - 76)
    if left:
        print("  P 沒選到 EGO，從左齒輪拖過去")
        for _ in range(DRAG_TRIES):
            dragged = drag_to_ego(hwnd, left, right, slot)
            park(hwnd)
            if not dragged:
                print("  只取消了原本的選招，再拖一次")
                pause(0.6)
            elif wait_ego(hwnd, "battle_3_selected", 5):
                return
        sys.exit("拖曳後沒確認到 EGO，不按 Enter。請檢查後自己按。畫面在 debug 資料夾。")
    # 集中戰：超頻動畫常蓋住「EGO」字樣。不能點卡片（會拖出選目標的鎖鏈、弄掉已選的招）
    if start_lit(color) and not other_skill_lit(color):
        print("  集中戰：START 亮著、沒有亮起一般技能，視為 P 已選好 EGO")
        return
    sys.exit("按 P 之後沒選到 EGO，請手動選再按 Enter。畫面在 debug 資料夾。")


def start_turn(hwnd):
    print("  按 Enter 開始回合")
    press(hwnd, 0x0D)
    pause(2.0)


def damage_lit(color):
    """右側「伤害」按鈕亮著：比上面「胜率」那排紅很多。只比兩排的差別，畫面偏暗的電腦也認得出來。

    範本認到的是沒亮的那一排，只拿它的左右位置；兩排的高度固定。"""
    gray = cv2.cvtColor(color, cv2.COLOR_BGR2GRAY)
    found = find(gray, "share/battle/win_rate_assets.png")
    if not found:
        return False
    x = int(found[0])
    upper, lower = (color[y - 20:y + 20, x - 30:x + 60, 2].mean() for y in (819, 878))
    return bool(lower > 1.3 * upper)


def finish_turn(hwnd, damage=False):
    """按 P、START 亮了就按 Enter。理智 -45 時上下都是 EGO，按一次就會選到。

    damage：空洞不能用、只能用一般技能時，再按一次 P 變成「傷害」（使用者 12/26，不分集中戰）。"""
    press(hwnd, 0x50)  # P
    for _ in range(6):
        pause(0.35)
        color = snapshot(hwnd, "battle_3_after_p")
        if start_lit(color):
            break
    else:
        sys.exit("按 P 之後 START 沒亮，請手動選。畫面在 debug 資料夾。")
    if damage and not ego_ready(color):
        print("  沒選到 EGO，再按一次 P（傷害）")
        if not press_damage(hwnd):
            print("  沒看到「傷害」亮起，照目前的選招打")
        if not start_lit(snapshot(hwnd, "battle_3_after_p2")):
            sys.exit("再按一次 P 之後 START 沒亮，請手動選。畫面在 debug 資料夾。")
    start_turn(hwnd)


def pack_still_there(hwnd, name, x):
    """刷新後卡包會滑入，拖之前再認一次：同一個名稱要還在同一個位置。"""
    pause(1.5)
    _, packs, _ = theme_pack.read_screen(grab(hwnd)[1])
    return any(found == name and abs(at - x) <= 40 for found, at in packs)


def thumbnail(hwnd):
    return cv2.resize(grab(hwnd)[0], (192, 108), interpolation=cv2.INTER_AREA).astype(np.int16)


def settle(hwnd, before, timeout=2.0):
    """動作之後等畫面變化並穩定下來，最多等 timeout 秒。"""
    end = time.monotonic() + timeout
    previous, changed = before, False
    while time.monotonic() < end:
        pause(0.15)
        now = thumbnail(hwnd)
        changed = changed or np.abs(now - before).mean() > 4
        if changed and np.abs(now - previous).mean() < 2:
            return
        previous = now


def ego_list_open(screen):
    """EGO 清單開著：左下有「抗性信息」標籤。"""
    x0, y0, x1, y1 = EGO_LIST_MARK
    image = load_gray(TEMPLATE_DIR / "ego_list.png")
    return match(screen[y0 - 25:y1 + 25, x0 - 25:x1 + 25], image)[0] >= 0.85


def reward_warning(screen):
    """「仍有选择奖励的机会，要不选就继续吗？」提示框，回傳「取消」的位置。

    背後的獎勵卡畫面仍認得出來，必須先檢查它。永遠只按取消。"""
    x0, y0, x1, y1 = WARNING_MARK
    image = load_gray(TEMPLATE_DIR / "reward_warning.png")
    if match(screen[y0 - 25:y1 + 25, x0 - 25:x1 + 25], image)[0] < 0.85:
        return None
    return WARNING_CANCEL


def heal_screen(color):
    step = heal.next_step(color)
    return [step] if step else None


OBSERVE_REPLACE_CONFIRM = (1145, 740)


def observe_replace(screen, color):
    """观测的第二個確認框「××将被××替换」。長得像離開商店的確認框，要先認。
    只有換進來的是本層目標卡包才按。"""
    if not find(screen, "share/mirror/shop/leave_shop_confirm_assets.png"):
        return None
    text = "".join(read(color[360:460, 600:1320]).txts or ()).replace(" ", "")
    if "替换" not in text or "被" not in text:
        return None
    incoming = text.split("被", 1)[1]
    if any(keyword in incoming for keyword in theme_pack.WANTED.get(current_floor(), [])):
        return [("确认替換卡包（花星芒）", OBSERVE_REPLACE_CONFIRM)]
    print(f"  替換確認框裡不是目標卡包：{text}，請手動處理")
    return []


VICTORY = "打贏了"                    # 戰鬥結束閃 VICTORY，不點的話要等播報員講完（使用者 12/26）
VICTORY_AREA = (670, 430, 1280, 670)
VICTORY_SKIP = (960, 900)             # 空白處；點完會先載入，不會按到下一個畫面


def recognize(screen, color):
    # 治療畫面右下的「离开」長得像商店的，要先認標題
    if heal.is_heal_screen(screen):
        return "治療", heal_screen(color)
    cancel = reward_warning(screen)
    if cancel:
        return "放棄獎勵提示", [("按取消，回去選獎勵", cancel)]
    # 結算的彈窗長得像商店確認框，要先認
    result = ending.step(screen, color)
    if result:
        return result
    replace = observe_replace(screen, color)
    if replace is not None:
        return "觀測替換確認", replace
    if find_mark(screen, "observe_list", (540, 140, 860, 250)):
        return "觀測清單", [("往下捲找目標卡包", (1310, 600))]
    if ego_list_open(screen) and current_floor() not in (4, 5):
        return "戰鬥選招", [("EGO 清單開著，選空洞", PORTRAIT)]
    for title, anchor, handler in SCREENS:
        if find(screen, anchor, THRESHOLD.get(title, 0.9)):
            actions = handler(screen, color)
            # 別的畫面的「确认」鈕也長得像彈窗的；標題不對就繼續往下認
            if actions is None and handler is gift_obtained:
                continue
            return title, actions
    if find_bus(screen):  # 公車被左上角的樓層名稱蓋住
        return "地圖", map_screen(screen, color)
    if find_mark(screen, "victory", VICTORY_AREA, 0.7):
        return VICTORY, [("點兩下，跳過播報員", VICTORY_SKIP)]
    return None, None


SWAP_BACK = (98, 88)  # 人格清單左上角的返回箭頭


def wait_screen(hwnd, check, seconds):
    """等到 check(gray, color) 為真，回傳最後一張 (gray, color)；逾時回傳 None。"""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        shot = grab(hwnd)
        if check(*shot):
            return shot
        pause(0.2)
    return None


def on_team_page(gray, color):
    return opening.next_step(gray, color, ())[0] == "鏡牢隊伍"


def read_team(hwnd):
    """讀編隊頁 12 格的加成。連續兩次讀到一樣才算數；一直讀不穩就用最後一次的結果。"""
    last = None
    for _ in range(6):
        bonuses = team_swap.team_bonuses(grab(hwnd)[1])
        if bonuses == last and None not in bonuses:
            break
        last = bonuses
        pause(0.2)
    return bonuses


def swap_team(hwnd, limit=0):
    """編隊頁：浮士德以外、加成不是 +5 的隊員，換成同一位罪人第一張 +5 人格。回傳換了幾位。"""
    done, tried = 0, set()
    while True:
        shot = wait_screen(hwnd, on_team_page, 6)
        if not shot:
            snapshot(hwnd, "swap_stopped")
            sys.exit("等不到編隊頁，停止。請檢查 debug/swap_stopped.png。")
        bonuses = read_team(hwnd)
        todo = [s for s in team_swap.need_swap(bonuses) if s[0] not in tried]
        if not tried:
            shown = "、".join("讀不到" if b is None else f"+{b}" for b in bonuses)
            print(f"編隊加成：{shown}；要換的格：{[i + 1 for i, _ in todo] or '無'}")
        if not todo or (limit and done >= limit):
            return done
        slot, point = todo[0]
        tried.add(slot)
        print(f"換人：第 {slot + 1} 格是 {'讀不到' if bonuses[slot] is None else f'+{bonuses[slot]}'}，開啟人格清單")
        click(hwnd, point)
        pause(0.3)
        park(hwnd)
        shot = wait_screen(hwnd, lambda g, c: team_swap.on_swap_screen(g) and team_swap.has_bonus(c, 0), 5)
        if not shot:
            snapshot(hwnd, "swap_stopped")
            sys.exit("沒進到人格清單，停止。請檢查 debug/swap_stopped.png。")
        pause(0.6)  # 卡片進場動畫
        color = grab(hwnd)[1]
        found = team_swap.first_five(color)
        if not found:
            snapshot(hwnd, f"swap_no_five_{slot + 1}")
            print(f"  第 {slot + 1} 格這位罪人沒有 +5 人格，保持原樣")
        else:
            index, spot = found
            print(f"  選第 {index + 1} 張人格（+5）")
            click(hwnd, spot)
            pause(0.4)
            park(hwnd)
            pause(0.4)
            color = grab(hwnd)[1]
            if not team_swap.is_selected(color, index):
                snapshot(hwnd, f"swap_unselected_{slot + 1}")
                sys.exit("點了人格但沒看到已選中標記，停止。請檢查 debug/swap_unselected_*.png。")
            done += 1
        click(hwnd, SWAP_BACK)
        pause(0.3)
        park(hwnd)


def fuse_kind(hwnd, want, seconds=6):
    """等到合成相關畫面變成 want（字串或集合），回傳 (gray, color)。"""
    wants = {want} if isinstance(want, str) else set(want)
    shot = wait_screen(hwnd, lambda g, c: fuse.kind(g, c) in wants, seconds)
    if not shot:
        snapshot(hwnd, "synth_stopped")
        sys.exit(f"等不到合成畫面 {sorted(wants)}，停止。請檢查 debug/synth_stopped.png。")
    return shot


def fuse_press(hwnd, box, label, threshold=0.85):
    gray = grab(hwnd)[0]
    x0, y0, x1, y1 = box
    pos = find(gray[y0:y1, x0:x1], fuse.CONFIRM, threshold)
    if not pos:
        snapshot(hwnd, "synth_stopped")
        sys.exit(f"找不到「{label}」按鈕，停止。請檢查 debug/synth_stopped.png。")
    click(hwnd, (x0 + pos[0], y0 + pos[1]))
    pause(0.3)
    park(hwnd)


def stop_synth(hwnd, message):
    snapshot(hwnd, "synth_stopped")
    sys.exit(f"{message}，停止。請檢查 debug/synth_stopped.png。")


def choose_keyword(hwnd, keyword):
    # 剛打開合成畫面時，遊戲會自己跳出關鍵詞視窗（12/23 實測）；沒跳才點中間那格
    for _ in range(4):
        gray, color = fuse_kind(hwnd, ("main", "keyword"))
        if fuse.kind(gray, color) == "keyword":
            break
        slot = find(gray, "share/mirror/shop/fuse_to_select_keyword_assets.png", 0.9)
        if slot:
            tap(hwnd, slot)
        pause(0.4)
    else:
        stop_synth(hwnd, "打不開關鍵詞視窗")
    pause(0.5)
    icon = fuse.keyword_point(grab(hwnd)[0], keyword)
    if not icon:
        stop_synth(hwnd, f"關鍵詞視窗裡找不到「{keyword}」")
    print(f"  選關鍵詞：{keyword}")
    tap(hwnd, icon)
    pause(0.3)
    fuse_press(hwnd, (950, 800, 1420, 900), "關鍵詞确认")
    fuse_kind(hwnd, "main")
    pause(0.5)


GIFT_GAP = (1510, 540)  # 清單第 4、5 欄中間的空隙，游標停在這裡不會跳說明


def scroll_gifts(hwnd, notches):
    """捲飾品清單。遊戲一次只認一格，要捲幾格就送幾次（一次送 30 格不會動，12/25 因此漏數第一排）。"""
    control.require_ready(hwnd)
    control.move_to(hwnd, *GIFT_GAP)
    for _ in range(abs(notches)):
        pause(0.05)
        control.wheel(hwnd, 1 if notches > 0 else -1)
    pause(0.3)
    if fuse.tooltip(grab(hwnd)[1]):  # 游標碰到飾品跳出說明蓋住清單，才把游標移開
        park(hwnd)
        pause(0.4)


def scroll_to_top(hwnd, header=True):
    """捲回清單最上面，看到捲軸在頂端才算。滾輪捲不動就直接拖捲軸。"""
    last = None
    for _ in range(20):
        color = grab(hwnd)[1]
        if fuse.at_top(color, header):
            return
        if fuse.tooltip(color):
            tap(hwnd, (960, 160))  # 說明框蓋住清單，點標題關掉
        bar = fuse.thumb(color)
        if bar and bar == last:
            drag_bar_to_top(hwnd, bar)
        else:
            scroll_gifts(hwnd, 5)
        last = bar
    stop_synth(hwnd, "飾品清單捲不回最上面")


def drag_bar_to_top(hwnd, bar):
    x, y = 1687, sum(bar) // 2
    control.require_ready(hwnd)
    control.move_to(hwnd, x, y)
    pause(0.1)
    control.button_down(hwnd)
    try:
        for step in range(1, 11):
            control.move_to(hwnd, x, y + (330 - y) * step / 10)
            pause(0.03)
    finally:
        control.button_up(hwnd)
    pause(0.3)


def scan_gifts(hwnd):
    """把飾品清單從頭看到尾，回傳 fuse.GiftList。"""
    scroll_to_top(hwnd)
    gifts, last, stuck = fuse.GiftList(), None, 0
    for _ in range(40):
        color = snapshot(hwnd, "synth_list")
        gifts.y = gifts.add(color)
        if gifts.y is None:
            stop_synth(hwnd, "捲動後接不上原本的飾品清單")
        bar = fuse.thumb(color)
        if bar and bar[1] >= 710 or not bar and not last and fuse.at_top(color):
            return gifts
        if not bar:  # 捲軸被說明框蓋住，點標題關掉再看
            tap(hwnd, (960, 160))
        stuck = stuck + 1 if not bar or bar == last else 0
        if stuck >= 4:
            break
        last = bar or last
        if bar:
            scroll_gifts(hwnd, -2)
    stop_synth(hwnd, "飾品清單捲不到底")


def click_gift(hwnd, gifts, spot):
    """點清單裡的一件材料，確認左邊轉盤真的多了一件。"""
    before, tries = fuse.filled(grab(hwnd)[0]), 0
    for _ in range(40):
        color = grab(hwnd)[1]
        y = gifts.locate(color)
        if y is None:
            if not fuse.tooltip(color):
                stop_synth(hwnd, "對不上飾品清單的位置")
            y = gifts.y  # 說明框蓋住清單；清單沒有動過，用上次的位置
        gifts.y = y
        where = gifts.on_screen(spot, y)
        if not isinstance(where, tuple):
            scroll_gifts(hwnd, where)
            continue
        # 說明框會留在畫面上，但不影響點下一件（12/25 實機），不用理它
        click(hwnd, where)
        if tries:
            park(hwnd)
        if wait_screen(hwnd, lambda g, c: fuse.filled(g) == before + 1, 2):
            return
        tries += 1
        if tries >= 3:
            stop_synth(hwnd, f"點了 {tries} 次材料都沒有放進去")
        print("  材料沒有放進去，再點一次")
    stop_synth(hwnd, "捲不到要放的飾品")


def make_wish(hwnd):
    """勾「祈愿」（5 星芒）。點了會跳確認視窗；勾完要看到格子變了才算。"""
    for _ in range(10):
        gray = grab(hwnd)[0]
        if fuse.wished(gray):
            print("  「祈愿」已經勾著")
            return
        box = fuse.wish_box(gray)
        if box:
            break
        pause(0.3)
    else:
        stop_synth(hwnd, "看不出「祈愿」有沒有勾")
    tap(hwnd, box)
    pause(0.8)
    snapshot(hwnd, "synth_wish")
    area = (950, 620, 1420, 780)  # 确认按鈕比合成畫面的「合成」高，不會混淆
    gray = grab(hwnd)[0]
    if find(gray[area[1]:area[3], area[0]:area[2]], fuse.CONFIRM, 0.8):
        fuse_press(hwnd, area, "祈愿确认", 0.8)
    if not wait_screen(hwnd, lambda g, c: fuse.kind(g, c) == "main" and fuse.wished(g), 5):
        stop_synth(hwnd, "點了「祈愿」但沒看到勾選")
    print("  已勾「祈愿」（5 星芒）")


def press_fuse(hwnd):
    """按「合成」。最後一件材料的說明框可能蓋住按鈕，先點上方標題把它關掉；關不掉就直接點按鈕的位置。"""
    if fuse.tooltip(grab(hwnd)[1]):
        tap(hwnd, (960, 160))
        if fuse.tooltip(grab(hwnd)[1]):
            tap(hwnd, (1149, 877))
            return
    fuse_press(hwnd, (950, 830, 1420, 920), "合成")


def read_tier(hwnd):
    """讀「預期結果」的等級，偶爾單張讀不到，多看幾次。"""
    for _ in range(5):
        tier = fuse.predicted_tier(grab(hwnd)[1])
        if tier:
            return tier
        pause(0.3)
    return None


def open_synth(hwnd):
    """從商店打開合成畫面；轉盤上有之前放的材料就關掉重開。"""
    gray, color = fuse_kind(hwnd, ("shop", "main", "keyword"))
    if fuse.kind(gray, color) == "shop":
        print("打開合成畫面")
        tap(hwnd, find(gray, "share/mirror/shop/fuse_gift_assets.png", 0.88))
        fuse_kind(hwnd, ("main", "keyword"))
        pause(1)
    gray, color = grab(hwnd)
    if fuse.kind(gray, color) == "main" and fuse.filled(gray):
        print("  轉盤上有之前放的材料，關掉合成畫面重開")
        close_panel(hwnd)
        tap(hwnd, find(grab(hwnd)[0], "share/mirror/shop/fuse_gift_assets.png", 0.88))
        gray, color = fuse_kind(hwnd, ("main", "keyword"))
        pause(1)
        if fuse.kind(gray, color) == "main" and fuse.filled(gray):
            stop_synth(hwnd, "重開後材料還在轉盤上，請先手動拿掉")


def run_synth(hwnd, limit=1, whole=False):
    """商店合成，最多 limit 次。四件目標都有了回傳 None，否則回傳 fuse.count 的 (材料, 還缺幾件)。

    whole：材料不夠把缺的目標全部合出來時，一件都不合。"""
    open_synth(hwnd)
    current = fuse.ANY_KEYWORD
    choose_keyword(hwnd, current)  # 先選一個，清單才會亮起來
    for number in range(1, limit + 2):
        gifts = scan_gifts(hwnd)
        counted = fuse.count(gifts.gifts)
        owned.clear()
        owned.update(name for _, name, _ in gifts.gifts if name and name != "protected")
        action, message, chosen, keyword = fuse.decide(gifts.gifts)
        print(f"第 {number} 次：{message}")
        if action == "done":
            return None
        if action == "stop" or number > limit or whole and any(fuse.gap(*counted)[:2]):
            return counted
        if keyword != current:
            choose_keyword(hwnd, keyword)
            current = keyword
        for spot in chosen:
            click_gift(hwnd, gifts, spot)
        tier = read_tier(hwnd)
        if tier != fuse.EXPECT[action]:
            stop_synth(hwnd, f"預期結果讀到 {tier}，應該是 {fuse.EXPECT[action]}")
        if action == "iv" and settings.get("wish_every_fuse"):  # 合 3 級關鍵詞不重要，不花星芒（使用者 12/25）
            make_wish(hwnd)
        print(f"  預期結果 {tier}，按合成")
        press_fuse(hwnd)
        fuse_kind(hwnd, "confirm")
        pause(0.3)
        fuse_press(hwnd, (950, 830, 1420, 920), "確認合成")
        fuse_kind(hwnd, "result", 10)
        pause(0.5)
        print(f"  獲得：{fuse.result_name(grab(hwnd)[1]) or '（讀不到名稱）'}")
        fuse_press(hwnd, (700, 740, 1220, 860), "取得結果确认", 0.78)
        fuse_kind(hwnd, "main")
        pause(0.5)


def close_panel(hwnd):
    """按「关闭」離開合成或強化畫面，回到商店。"""
    if "关闭" not in read_line(grab(hwnd)[1], (620, 850, 860, 906)):
        stop_synth(hwnd, "找不到「关闭」")
    tap(hwnd, (740, 878))
    fuse_kind(hwnd, "shop")
    pause(0.5)


SHOP_FUNDS = (858, 178, 985, 232)  # 商店主畫面的經費


def run_sell(hwnd, goal):
    """賣飾品直到經費有 goal；能賣的賣完還不夠也會回來。四件目標、銳利的針與線、煙斗不賣。"""
    print(f"經費不夠，賣飾品湊到 {goal}")
    tap(hwnd, find(grab(hwnd)[0], sell.OPEN, 0.88))
    if not wait_screen(hwnd, lambda g, c: sell.is_open(c), 8):
        stop_synth(hwnd, "打不開賣飾品的畫面")
    pause(0.5)
    scroll_to_top(hwnd, header=False)
    previous, same = None, 0
    for _ in range(80):
        gray, color = grab(hwnd)
        funds = sell.funds(color)
        if funds is None:
            stop_synth(hwnd, "賣飾品畫面讀不到經費")
        if funds >= goal:
            break
        gifts = sell.sellable(color)
        if gifts:
            sell_one(hwnd, funds, *gifts[0])
            previous, same = None, 0
            continue
        view = gray[330:740, 950:1640]
        same = same + 1 if previous is not None and cv2.absdiff(view, previous).mean() < 1 else 0
        if same >= 2:
            break  # 捲到底了，沒有能賣的
        previous = view
        scroll_gifts(hwnd, -1)
    print(f"賣完，現有經費 {funds}")
    close_panel(hwnd)


def sell_one(hwnd, funds, tier, point):
    tap(hwnd, point)
    pause(0.5)
    gray, color = grab(hwnd)
    name = fuse.text(color, sell.PLATE)
    if sell.keep(name):  # 圖示和名稱都要確認不是要留的
        stop_synth(hwnd, f"選到的飾品名稱讀到「{name}」，不能確定可以賣")
    button = sell.button(gray)
    if not button:
        stop_synth(hwnd, "找不到「售卖」按鈕")
    print(f"  賣掉 {tier} 級「{name}」")
    snapshot(hwnd, "sell_selected")
    tap(hwnd, button)
    pause(0.8)
    snapshot(hwnd, "sell_popup")
    popup = sell.popup(grab(hwnd)[0])
    if popup:
        tap(hwnd, popup)
    shot = wait_screen(hwnd, lambda g, c: sell.is_open(c) and (sell.funds(c) or 0) > funds, 8)
    if not shot:
        stop_synth(hwnd, f"按了售卖「{name}」但經費沒有增加")
    pause(0.3)


CRAFT = "合成、強化"
crafted = False  # 這間店做過合成強化了，可以離開


def run_craft(hwnd):
    """第 4 層商店：四件目標合出來，明镜止水、美感強化到 ++，回到商店。

    材料不夠合四件時先不合，回商店補（stock_up）；所有手段用完還是不夠就放棄這一局（使用者 12/25）。"""
    global crafted, stock, stock_over, abandon, recounts
    short = run_synth(hwnd, 20, whole=True)
    if short:
        have, missing = short
        three, two, _ = fuse.gap(have, missing)
        print(f"  材料不夠合出四件目標，還差 {three} 件 3 級、{two} 件 2 級")
        if stock_over and short == expected:  # 放棄不能反悔：重數要跟「上次數的加上買的」一樣才算
            snapshot(hwnd, "abandon_list")
            print(f"  錢、材料都用完了還是湊不齊四件（{have}），打不贏，離開商店後放棄這一局（使用者 12/25）")
            if settings.get("on_short") == settings.STOP:
                sys.exit("錢和材料都用完了，還是湊不齊四件目標，停下等你")
            abandon = True
        elif stock_over:
            recounts += 1
            print(f"  跟推算的材料不一樣：推算 {expected}，現在數到 {short}，重新補")
            if recounts > 3:
                stop_synth(hwnd, "材料每次數的都不一樣")
        stock_over = False
        stock = None if abandon else [dict(have), missing]
        close_panel(hwnd)
        return
    close_panel(hwnd)
    need = 2 * enhance.PLUS_COST
    funds = read_price(grab(hwnd)[1], SHOP_FUNDS)
    if funds is not None and funds < need:  # 先賣到夠兩件，再一次強化完（使用者 12/25）
        run_sell(hwnd, need)
        funds = read_price(grab(hwnd)[1], SHOP_FUNDS)
    if funds is None:
        stop_synth(hwnd, "讀不到商店的經費")
    short = run_enhance(hwnd, len(fuse.synth.TARGETS), funds)
    close_panel(hwnd)
    if short:
        print(f"  能賣的都賣了，經費還是不夠強化 {short} 件")
        choice = settings.get("on_one_plus")
        if choice == settings.STOP:
            sys.exit(f"四件都合好了，但經費不夠強化 {short} 件，停下等你")
        if choice == settings.GIVE_UP:
            abandon = True
            return
        print("  照樣打王")
    crafted = True


def stop_enhance(hwnd, message):
    snapshot(hwnd, "enhance_stopped")
    sys.exit(f"{message}，停止。請檢查 debug/enhance_stopped.png。")


def enhance_kind(hwnd, *wants, seconds=6):
    shot = wait_screen(hwnd, lambda g, c: enhance.kind(g, c) in wants, seconds)
    if not shot:
        stop_enhance(hwnd, f"等不到強化畫面 {wants}")
    return shot


def tap(hwnd, point):
    click(hwnd, point)
    pause(0.3)
    park(hwnd)
    pause(0.4)


def run_enhance(hwnd, limit=1, funds=None):
    """商店強化：四件目標直接強化到 ++，最多 limit 件。

    給了 funds（現有經費）就先算夠不夠，回傳因為錢不夠而沒強化的件數。"""
    short = 0
    gray, color = enhance_kind(hwnd, "shop", "list")
    if enhance.kind(gray, color) == "shop":
        print("打開強化畫面")
        tap(hwnd, find(gray, enhance.OPEN, 0.88))
        enhance_kind(hwnd, "list")
        pause(0.6)
    scroll_to_top(hwnd, header=False)
    done = 0
    for name, *_ in fuse.synth.TARGETS:
        if name.startswith(("骄慢残片", "蚕食残片")):  # 這兩件不能強化（使用者 12/23）
            continue
        gray, color = enhance_kind(hwnd, "list")
        # 強化後清單可能重排，每件都重新找
        point, bright = next((p, b) for n, p, b in enhance.targets(gray) if n == name)
        if not point:  # 要親眼看到 ++ 才算完成，不能略過
            stop_enhance(hwnd, f"強化清單裡沒看到「{name}」")
        tap(hwnd, point)
        gray, color = grab(hwnd)
        plate = fuse.text(color, enhance.PLATE)
        if not enhance.same_gift(name, plate):
            stop_enhance(hwnd, f"要選「{name}」，畫面卻是「{plate}」")
        if plate.endswith("++"):
            print(f"{name}：已經是 ++")
            continue
        if funds is not None and funds < enhance.PLUS_COST:
            print(f"{name}：經費剩 {funds}，不夠 {enhance.PLUS_COST}")
            short += 1
            continue
        if not bright:
            stop_enhance(hwnd, f"「{name}」的圖示是暗的，不能強化")
        tap(hwnd, enhance.button(gray, enhance.ENHANCE))
        gray, color = enhance_kind(hwnd, "confirm")
        if not fuse.text(color, enhance.RESULT_PLATE).endswith("++"):
            plus = enhance.plus_button(gray)
            if not plus:
                stop_enhance(hwnd, "找不到「++」按鈕")
            tap(hwnd, plus)
            gray, color = enhance_kind(hwnd, "confirm")
        after = fuse.text(color, enhance.RESULT_PLATE)
        if not (enhance.same_gift(name, after) and after.endswith("++")):
            stop_enhance(hwnd, f"強化結果應是「{name}」++，讀到「{after}」")
        # 確認視窗的經費是「308 ▸ 8」，位置會隨數字長短移動，所以用商店讀到的經費
        cost, shown = enhance.cost_and_funds(color)
        funds = shown if funds is None else funds
        if cost is None or funds is None or funds < cost:
            stop_enhance(hwnd, f"{name}：花費讀到 {cost}、經費讀到 {funds}，不夠或讀不到")
        print(f"{name}：強化到 ++，花 {cost}（現有 {funds}）")
        tap(hwnd, enhance.button(gray, enhance.CONFIRM))
        pause(1)
        color = enhance_kind(hwnd, "list", seconds=10)[1]
        plate = fuse.text(color, enhance.PLATE)
        if not plate.endswith("++"):
            stop_enhance(hwnd, f"按了確認，但名稱讀到「{plate}」，沒看到 ++")
        done += 1
        if funds is not None:
            funds -= cost
        if done >= limit:
            print(f"已強化 {done} 件，停下。")
            return short
    print(f"能強化的都看過了，這次強化 {done} 件。")
    return short


def run_give_up(hwnd, asked=False):
    """地圖右上齒輪 → 放棄 → 确认。asked：使用者用 --give-up 指定放棄，不管有沒有路。

    之後的結算由主迴圈處理（ending），回到大廳再重新開局。
    """
    road = "share/mirror/road_in_mir/"

    def stop(message):
        snapshot(hwnd, "giveup_stopped")
        sys.exit(f"{message}，停止。請檢查 debug/giveup_stopped.png。")

    pause(1)
    screen, color = grab(hwnd)
    if not find_bus(screen):
        stop("要放棄時不在地圖上")
    if not asked:
        # 放棄不能復原：換一張畫面重新判斷，結論一樣才往下
        again = map_screen(screen, color)
        if not again or again[0][0] != GIVE_UP:
            print("  重新判斷後有路可走，不放棄")
            return
    snapshot(hwnd, "giveup_map")
    gear = find(screen[:130, 1780:], road + "setting_assets.png", 0.85)
    if not gear:
        stop("找不到右上角的設定齒輪")
    tap(hwnd, (gear[0] + 1780, gear[1]))
    shot = wait_screen(hwnd, lambda g, c: find(g, road + "forfeit_assets.png", 0.85), 5)
    if not shot:
        stop("設定選單裡找不到「放棄」")
    tap(hwnd, find(shot[0], road + "forfeit_assets.png", 0.85))
    if not wait_screen(hwnd, lambda g, c: find(g, road + "towindow&forfeit_confirm_assets.png", 0.85), 5):
        stop("按了「放棄」但沒看到確認視窗")
    pause(0.5)
    color = snapshot(hwnd, "giveup_confirm")
    button = ending.give_up_confirm(color)
    if not button:
        stop("確認視窗的文字不是「要终止迷宫探索吗」")
    print("  確認放棄這一局")
    ending.gave_up = True
    tap(hwnd, button)


def stop_retry(hwnd, message):
    snapshot(hwnd, "retry_stopped")
    sys.exit(f"{message}，停止。請檢查 debug/retry_stopped.png。")


def open_battle_menu(hwnd, label):
    """點戰鬥右上角的齒輪，回傳選單裡 label 按鈕的位置。EGO 清單開著時，第一下可能只關掉清單。"""
    for _ in range(3):
        gear = find(grab(hwnd)[0][:130, 1780:], "share/battle/setting_assets.png", 0.7)
        if not gear:
            stop_retry(hwnd, "找不到戰鬥右上角的設定齒輪")
        tap(hwnd, (gear[0] + 1780, gear[1]))
        if wait_screen(hwnd, lambda g, c: find(g, "share/battle/normal_give_up_assets.png", 0.9), 3):
            pause(0.3)
            button = ending.button(grab(hwnd)[1], label)
            return button or stop_retry(hwnd, "戰鬥選單裡找不到按鈕")
    stop_retry(hwnd, "戰鬥選單沒有打開")


def restart_battle(hwnd):
    """重試關卡，等回到第 1 回合選招。"""
    tap(hwnd, open_battle_menu(hwnd, "重试关卡"))
    # 按下後會先閃 DEFEAT、再載入；回到第 1 回合選招才算好
    if not wait_screen(hwnd, lambda g, c: find(g, "share/battle/gear_right.png")
                       and read_price(c, TURN_BOX) == 1, 60):
        stop_retry(hwnd, "重試後沒有回到第 1 回合")


def run_boss_failed(hwnd):
    """第 4、5 層兩回合沒打死：重試關卡；重試用完就放棄關卡，回地圖走放棄流程。"""
    global boss_retries, turn_misreads

    pause(1)
    # 再讀一次回合數，避免看錯就重來
    if read_price(grab(hwnd)[1], TURN_BOX) != 3:
        turn_misreads += 1
        print("  重新讀回合數不是 3，重新判斷")
        if turn_misreads >= 10:
            stop_retry(hwnd, "回合數一直讀不穩")
        return
    turn_misreads = 0
    snapshot(hwnd, "retry_turn3")
    most = settings.get("boss_retries")
    give_up = boss_retries >= most
    if not give_up:
        boss_retries += 1
        print(f"  重試關卡（第 {boss_retries}/{most} 次）")
        restart_battle(hwnd)
        return
    button = open_battle_menu(hwnd, "放弃关卡")
    print(f"  共打了 {most + 1} 輪都沒過，放棄這一局")
    tap(hwnd, button)
    if not wait_screen(hwnd, lambda g, c: find_bus(g), 60):
        stop_retry(hwnd, "放棄關卡後沒有回到地圖")
    run_give_up(hwnd, asked=True)


def new_run():
    """重新開局前把上一局留下的狀態歸零。"""
    global node_clicks, map_drags, buying, refreshes, leaving, boss_retries, crafted, stock, stock_over, abandon, recounts, one_plus
    node_clicks = map_drags = refreshes = boss_retries = 0
    buying = leaving = crafted = stock_over = abandon = one_plus = False
    stock, recounts = None, 0
    floor_map.forget()
    deselected.clear()
    ending.reset()


def same_step(a, b):
    """兩次辨識是不是同一步。按鈕會發光閃動，位置差幾像素算一樣。"""
    (title_a, acts_a), (title_b, acts_b) = a, b
    acts_a, acts_b = acts_a or [], acts_b or []
    return (title_a == title_b and [name for name, _ in acts_a] == [name for name, _ in acts_b]
            and all(abs(p[0] - q[0]) <= 6 and abs(p[1] - q[1]) <= 6
                    for (_, p), (_, q) in zip(acts_a, acts_b)))


def resume_run(hwnd, color):
    """「迷宫进度」視窗：有沒打完的局，按「继续」接著打。不是這個視窗回傳 False。"""
    items = ending.words(color)
    point = next((where for text, where in items if text == "继续"), None)
    if not point or not any("迷宫进度" in text for text, _ in items):
        return False
    floor = re.search(r"第(\d)层", "".join(text for text, _ in items))
    if floor:
        set_floor(int(floor[1]))
    print(f"有沒打完的局{f'（第 {floor[1]} 層）' if floor else ''}，按继续接著打")
    tap(hwnd, point)
    pause(3)
    return True


# 停在這些視窗時先退回去，從後面的畫面重新判斷。(畫面上要有的字, 要按的按鈕)
BACK_OUT = [("继续游戏", "继续游戏"), ("是否领取奖励", "取消"), ("不领取奖励", "取消"), ("终止迷宫探索", "取消"),
            ("是否合成", "取消"), ("进行强化", "取消"), ("售价售卖", "取消"), ("要离开商店吗", "取消"),
            ("提升合成概率", "取消"), ("请选择一个关键词", "取消"), ("购买E.G.O饰品", "取消"),
            ("合成E.G.O饰品", "关闭"), ("强化E.G.O饰品", "关闭"), ("售卖E.G.O饰品", "关闭")]


def back_out(hwnd):
    """按開始時，上次可能停在做到一半的視窗：退到腳本接得下去的畫面，並核對目前樓層。"""
    for _ in range(6):
        gray, color = grab(hwnd)
        if find_bus(gray):  # 地圖左上角寫著第幾層，比上次存的可靠
            floor = re.search(r"第(\d)层", read_line(color, (60, 130, 360, 190)))
            if floor and int(floor[1]) != current_floor():
                print(f"目前是第 {floor[1]} 層")
                set_floor(int(floor[1]))
        items = ending.words(color)
        for sign, name in BACK_OUT:
            point = next((where for text, where in reversed(items) if name in text), None)
            if point and any(sign in text for text, _ in items):
                print(f"停在「{sign}」的視窗，先按{name}退回去")
                tap(hwnd, point)
                pause(1)
                break
        else:
            if resume_run(hwnd, color):
                continue
            return


START_PAGES = ("大廳", "駕駛座", "鏡像迷宮")  # 可以開始新一輪的畫面


def run_opening(hwnd, live, once, edit_team=False, swap=False, swap_limit=0):
    """開局獨立執行，避免回到大廳後重複開局。"""
    completed = set()
    swapped = False
    progress, seen = time.monotonic(), None
    while True:
        gray, color = grab(hwnd)
        title, actions = opening.next_step(gray, color, completed)
        if title != seen:  # 換了畫面，等待時間重新算
            seen, progress = title, time.monotonic()
        # 載入中認不出畫面，跟主流程一樣多等
        late = time.monotonic() - progress >= (MAX_UNKNOWN if title is None else MAX_IDLE)
        if title is None and live and time.monotonic() - progress > 3 and resume_run(hwnd, color):
            return
        if edit_team and title == "鏡牢隊伍":
            print("已到編隊畫面，換好隊員後用 --opening --live 繼續。")
            return
        if swap and title == "鏡牢隊伍" and not swapped:
            if once or not live:
                print("要換人的格：", [i + 1 for i, _ in team_swap.need_swap(team_swap.team_bonuses(color))])
                return
            count = swap_team(hwnd, swap_limit)
            swapped = True
            print(f"換人完成：換了 {count} 位。")
            if swap_limit:
                print("已達 --swap-limit，停在編隊頁，請核對後不帶此參數再執行。")
                return
            progress = time.monotonic()
            continue
        if title == "第 1 層 NORMAL":
            if live and not once:
                set_floor(1)
            print("已到第 1 層 NORMAL 主題包，開局模式結束。")
            return
        if once or not live:
            print("開局畫面", title, actions)
            return
        if actions and actions[0][0] not in completed:
            label, point = actions[0]
            # 過場動畫可能短暫顯示上一頁，點擊前再辨識一次。
            pause(0.25)
            if not same_step(opening.next_step(*grab(hwnd), completed), (title, actions)):
                if late:
                    snapshot(hwnd, "opening_stopped")
                    sys.exit("開局畫面不穩定，停止。請檢查 debug/opening_stopped.png。")
                continue
            print(title, label, point)
            click(hwnd, point)
            pause(0.25)
            park(hwnd)
            completed.add(label)
            pause(1)
            progress = time.monotonic()
        elif late:
            snapshot(hwnd, "opening_stopped")
            sys.exit("開局未辨識到下一步，已停止。請檢查 debug/opening_stopped.png。")
        else:
            pause(0.3)


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--live", action="store_true", help="實際點擊")
    parser.add_argument("--once", action="store_true", help="只判斷一次")
    parser.add_argument("--opening", action="store_true", help="只開局到主題包，搭配 --live 才會操作")
    parser.add_argument("--edit-team", action="store_true", help="搭配 --opening，在編隊確認前停止")
    parser.add_argument("--synth", action="store_true", help="在商店或合成畫面做一次合成（目標四件、材料不夠先合 3 級）")
    parser.add_argument("--synth-limit", type=int, default=1, help="搭配 --synth，最多合成幾次（預設 1）")
    parser.add_argument("--enhance", action="store_true", help="在商店或強化畫面把四件目標強化到 ++")
    parser.add_argument("--enhance-limit", type=int, default=1, help="搭配 --enhance，最多強化幾件（預設 1）")
    parser.add_argument("--swap-team", action="store_true", help="搭配 --opening，把加成不是 +5 的隊員換成 +5 人格（浮士德不動）")
    parser.add_argument("--swap-limit", type=int, default=0, help="搭配 --swap-team，最多換幾位後就停在編隊頁（第一次建議 1）")
    parser.add_argument("--give-up", action="store_true", help="在地圖上直接放棄這一局並重新開局，需搭配 --live")
    parser.add_argument("--loop", action="store_true",
                        help="一輪接一輪：回到大廳就開局換人再打，直到按 F8 或停下，需搭配 --live")
    args = parser.parse_args()
    if args.loop and (not args.live or args.once or args.opening or args.synth or args.enhance):
        parser.error("--loop 只能搭配 --live")
    if args.give_up and (not args.live or args.once or args.opening or args.synth or args.enhance):
        parser.error("--give-up 只能搭配 --live")
    if args.edit_team and not args.opening:
        parser.error("--edit-team 需搭配 --opening")
    if (args.swap_team or args.swap_limit) and not args.opening:
        parser.error("--swap-team 需搭配 --opening")
    if args.swap_limit and not args.swap_team:
        parser.error("--swap-limit 需搭配 --swap-team")

    hwnd = win.find_window()
    win.resize_client(hwnd, win.WIDTH, win.HEIGHT)
    time.sleep(0.5)
    if args.live:
        stop_requested()  # 清掉啟動前按過的 F8
        win.user32.SetForegroundWindow(hwnd)
        # Windows 常不讓背景程式搶焦點，搶不到就等使用者自己點遊戲視窗
        print("請讓遊戲視窗在最前面（30 秒內）。按 F8 停止。")
        deadline = time.monotonic() + 30
        while win.user32.GetForegroundWindow() != hwnd:
            if time.monotonic() > deadline:
                sys.exit("等不到遊戲視窗，停止。")
            pause(0.2)
        pause(1)

    if args.enhance:
        if args.live:
            return run_enhance(hwnd, args.enhance_limit)
        gray, color = grab(hwnd)
        screen_kind = enhance.kind(gray, color)
        print("畫面：", screen_kind)
        if screen_kind == "list":
            for name, point, bright in enhance.targets(gray):
                print(f"  {name}：{'可強化' if bright else '暗的' if point else '沒看到'} {point or ''}")
        return
    if args.synth:
        if args.live:
            return run_synth(hwnd, args.synth_limit)
        gray, color = grab(hwnd)
        print("畫面：", fuse.kind(gray, color))
        if fuse.kind(gray, color) == "main":
            print(fuse.decide(fuse.visible_gifts(color))[:2], fuse.predicted_tier(color), "（只看目前這一頁）")
        return
    if args.opening:
        return run_opening(hwnd, args.live, args.once, args.edit_team, args.swap_team, args.swap_limit)
    if args.give_up:
        run_give_up(hwnd, asked=True)
    rounds = {"完成": 0, "放棄": 0}
    if args.loop:
        back_out(hwnd)
        status.send("floor", current_floor())
    if args.loop and settings.get("keep_awake"):
        # 掛機時不讓螢幕關閉或電腦睡眠，程式結束就恢復
        win.ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x1 | 0x2)
    last, repeat, idle_since, idle_title = None, 0, None, None
    while True:
        screen, color = grab(hwnd)
        title, actions = recognize(screen, color)
        if (ending.finished or args.loop) and title is None and opening.next_step(screen, color)[0] in START_PAGES:
            if ending.finished:
                rounds["放棄" if ending.gave_up else "完成"] += 1
                print(f"回到大廳。目前完成 {rounds['完成']} 輪、放棄 {rounds['放棄']} 輪。")
                status.send("rounds", rounds)
                ran, most = sum(rounds.values()), settings.get("round_limit")
                if status.stop_after_round:
                    raise status.Finished("這輪跑完了")
                if args.loop and not settings.get("auto_next"):
                    raise status.Finished("這輪跑完了")
                if args.loop and most and ran >= most:
                    raise status.Finished(f"跑完 {ran} 輪")
            if not args.live or not (args.loop or ending.gave_up):
                print("這一輪結束，已回到大廳。")
                return
            print(f"── 第 {sum(rounds.values()) + 1} 輪 {time.strftime('%H:%M')} ──")
            status.send("round", sum(rounds.values()) + 1)
            new_run()
            run_opening(hwnd, True, False, swap=settings.get("swap_team"))
            last, repeat, idle_since, idle_title = None, 0, None, None
            continue
        if title and title.startswith(("戰鬥勝利", "戰鬥失敗", "探索完成", "探索結束", "領")):
            status.send("floor", 6)
        state = (title, tuple(label for label, _ in actions or ()))
        if title != idle_title:  # 換了畫面，等待時間重新算
            idle_title, idle_since = title, None
        idle_since = None if actions else idle_since or time.monotonic()
        idle = 0 if actions else time.monotonic() - idle_since
        if (args.live and actions) or state != last:
            print(f"畫面：{title or '無法辨識'}")
            for label, point in actions or ():
                print(f"  {'點擊' if args.live else '打算點'}：{label} {point}")
        if args.live and title == VICTORY:
            for _ in range(2):
                click(hwnd, VICTORY_SKIP)
                pause(0.3)
            pause(1.5)  # 還在的話下一圈再點，不算「畫面一直沒變」
            last = state
            continue
        if args.live and actions:
            repeat = repeat + 1 if state == last else 1
            if repeat > (10 if title == "事件" else MAX_REPEAT):
                sys.exit("畫面一直沒變，停止。")
            if title == "觀測清單":
                run_observe(hwnd)
                last = None
                continue
            if actions[0][0] == CRAFT:
                run_craft(hwnd)
                last = None
                continue
            if actions[0][0] == GIVE_UP:
                if not abandon and settings.get("on_danger") == settings.STOP:
                    sys.exit("每條路都避不掉危險節點，停下等你")
                run_give_up(hwnd, asked=abandon)
                last = None
                continue
            if title == "戰鬥選招":
                if actions[0][0].startswith("EGO 已選好"):
                    press(hwnd, 0x0D)
                    pause(3.0)
                elif actions[0][0] == BOSS_FAILED:
                    run_boss_failed(hwnd)
                elif actions[0][0].startswith("頭目第 2 回合"):
                    run_boss_turn2(hwnd, actions[0][1])
                elif actions[0][0].startswith("頭目戰"):
                    run_normal_ego(hwnd, actions[0][1])
                else:
                    run_battle(hwnd, actions[0][1])
                last = None
                continue
            global map_drags, node_clicks, boss_retries, refreshes, battle_restarts
            if title == "地圖":
                boss_retries = battle_restarts = 0  # 每場戰鬥各自計數
                node_clicks += actions[0][0] != "拉地圖"
                if node_clicks > MAX_NODE_CLICKS:
                    snapshot(hwnd, "stopped")
                    sys.exit("節點點了好幾次都沒打開，停止。")
            elif title:
                map_drags = node_clicks = 0
            if actions[0][0].startswith("刷新（"):
                snapshot(hwnd, f"shop_refresh_{current_floor()}_{refreshes + 1}")  # 查有沒有漏買
            before = thumbnail(hwnd)
            for label, point in actions:
                if label == "拉地圖":
                    map_drags += 1
                    drag_map(hwnd, point)
                elif label.startswith("拖動"):
                    if not pack_still_there(hwnd, label.split(" ", 1)[1], point[0]):
                        print("  卡包位置還在變，重新判斷")
                        break
                    drag_down(hwnd, point)
                else:
                    for _ in range(SKIP_CLICKS if label == "跳過劇情" else 1):
                        click(hwnd, point)
                        pause(0.2)
                if label.startswith("刷新"):
                    refreshes += 1
                if label != actions[-1][0]:
                    pause(0.35)
            park(hwnd)
            settle(hwnd, before)
        # 戰鬥動畫可能很長，跟認不出畫面一樣多等
        elif args.live and idle >= (MAX_UNKNOWN if title in (None, "戰鬥選招") else MAX_IDLE):
            snapshot(hwnd, "stopped")
            sys.exit(f"{title or '這個畫面'}：還沒有可執行的動作，停止。")
        last = state
        if args.once:
            break
        if not actions:
            pause(0.3)


if __name__ == "__main__":
    main()
