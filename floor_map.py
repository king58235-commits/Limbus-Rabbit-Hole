"""整層地圖的記憶：進樓層時看一次就記下每一格和道路，之後照存好的路線走。

地圖是固定格子：每欄相隔 384、每排相隔 320，共三排。起點、商店、王都在中排，
起點到商店之間有 4 欄可以選路。格子用 (欄, 排) 表示，欄 0 是第一次看到時公車的位置，排 0/1/2 是上/中/下。
同一格、同一條路看過幾次就投幾票，不會被單次認錯影響。
"""
import json
from pathlib import Path

FILE = Path(__file__).with_name("map.json")
COLUMN, ROW = 384, 320
MIDDLE = 1
CENTERED = ("shop", "boss_battle")  # 一定在中排的格子


def cells(bus, found):
    """模型認到的格子，換成相對公車的 {(欄, 排): 種類}。公車腳下那格不算。"""
    out = {}
    for kind, (x, y), _ in found:
        column, row = round((x - bus[0]) / COLUMN), round((y - bus[1] - 37) / ROW)
        if (abs(x - bus[0] - column * COLUMN) < 60 and abs(y - bus[1] - 37 - row * ROW) < 60
                and abs(row) <= 2 and (column, row) != (0, 0)):
            out[column, row] = kind
    return out


def sure_row(bus, seen):
    """能確定公車在第幾排才回傳，否則 None。"""
    for (_, row), kind in seen.items():
        if kind in CENTERED and row in (-1, 0, 1):
            return MIDDLE - row
    rows = {row for _, row in seen} | {0}
    if max(rows) - min(rows) == 2:
        return -min(rows)
    # 左邊看得到的範圍都沒有格子，就是起點
    if bus[0] > COLUMN + 100 and seen and not any(column < 0 for column, _ in seen):
        return MIDDLE
    return None


class FloorMap:
    def __init__(self, floor, row, sure):
        self.floor, self.bus, self.sure = floor, (0, row), sure
        self.next = None
        self.looks = 0    # 公車擺到位、三排都看得到時看過幾次
        self.dangers = 0  # 連續幾次判定避不掉危險節點
        self.doubts = 0   # 連續幾次跟眼前的畫面不一樣
        self.nodes = {}   # (欄, 排): {種類: 票數}
        self.roads = {}   # (欄, 排, 下一欄的排): [看到幾次, 看了幾次]

    # ---- 存檔 ----
    def save(self):
        FILE.write_text(json.dumps({
            "floor": self.floor, "bus": self.bus, "next": self.next, "sure": self.sure, "looks": self.looks,
            "doubts": self.doubts, "dangers": self.dangers,
            "nodes": [[*key, votes] for key, votes in self.nodes.items()],
            "roads": [[*key, *votes] for key, votes in self.roads.items()]}), encoding="utf8")

    @classmethod
    def load(cls, floor):
        try:
            data = json.loads(FILE.read_text(encoding="utf8"))
            if data["floor"] != floor:
                return None
            self = cls(floor, 0, data["sure"])
            self.bus, self.looks, self.doubts = tuple(data["bus"]), data["looks"], data["doubts"]
            self.dangers = data["dangers"]
            self.next = tuple(data["next"]) if data["next"] else None
            self.nodes = {(c, r): votes for c, r, votes in data["nodes"]}
            self.roads = {(c, r, to): [hit, total] for c, r, to, hit, total in data["roads"]}
            return self
        except (OSError, ValueError, KeyError, TypeError):
            return None

    # ---- 對位 ----
    def kind(self, cell):
        votes = {k: n for k, n in self.nodes.get(cell, {}).items() if k}
        return max(votes, key=votes.get) if votes else None

    def _agree(self, at, seen):
        same = differ = 0
        for (column, row), kind in seen.items():
            known = self.kind((at[0] + column, at[1] + row))
            if known:
                same += known == kind
                differ += known != kind
        return same, differ

    def locate(self, seen):
        """公車現在在記憶中的哪一格；對不上回傳 False。"""
        expected = [cell for cell in (self.next, self.bus) if cell]
        everywhere = [cell for cell in self.nodes if cell not in expected]
        for places, need in ((expected, 1), (everywhere, 3)):
            scored = [(same - 2 * differ, -i, cell) for i, cell in enumerate(places)
                      for same, differ in [self._agree(cell, seen)] if same >= need and differ * 4 <= same]
            if scored:
                self.bus = max(scored)[2]
                return True
        return False

    # ---- 記錄 ----
    def add_node(self, column, row, kind):
        votes = self.nodes.setdefault((column, row), {})
        votes[kind or ""] = votes.get(kind or "", 0) + 1

    def add_road(self, column, row, to, lit):
        votes = self.roads.setdefault((column, row, to), [0, 0])
        votes[0] += bool(lit)
        votes[1] += 1

    def ways(self, cell):
        """從這一格可以走到的下一格。"""
        return [(cell[0] + 1, to) for to in range(3)
                if (votes := self.roads.get((*cell, to))) and votes[0] * 2 >= votes[1] and votes[0]]

    # ---- 路線 ----
    def best(self, cell, dangerous, score):
        """從這格往後最好的走法：(危險節點數, 斷路, 各格分數的負值, 路線)，越小越好。

        斷路是「還沒到最後一欄就看不到路」，代表圖沒看完整，排在確定安全的路後面。"""
        last = max((column for column, _ in self.nodes), default=0)
        memo = {}

        def go(at):
            if at not in memo:
                options = []
                for step in self.ways(at):
                    kind = self.kind(step)
                    danger, broken, scores, path = go(step)
                    options.append((danger + (kind in dangerous), broken, (-score.get(kind, 1),) + scores,
                                    (step,) + path))
                memo[at] = min(options) if options else (0, int(at[0] < last), (), ())
            return memo[at]
        return go(cell)


def forget():
    FILE.unlink(missing_ok=True)
