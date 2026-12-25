"""圖形介面。按開始會在背景另外跑一份自己（--worker）執行腳本，腳本當掉時視窗還在。

外框、按鈕都用程式畫，沒有用圖檔；顏色取自遊戲截圖。
"""
import json
import os
import re
import subprocess
import sys
import threading
import time

from PySide6.QtCore import QLockFile, QObject, QPoint, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (QColor, QFont, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QPolygonF,
                           QTextBlockFormat, QTextCursor)
from PySide6.QtWidgets import (QAbstractButton, QApplication, QHBoxLayout, QLabel, QMessageBox, QStackedWidget,
                               QSystemTrayIcon, QTextEdit, QVBoxLayout, QWidget)

import settings
import status
from paths import DATA, FROZEN

VERSION = "v1.2"
WIDTH, HEIGHT = 1140, 780
BACK, PANEL, WELL = "#0d0f13", "#1e150c", "#120c07"
CREAM, DIM = "#eacca8", "#b39a7d"
GOLD, AMBER, ORANGE = "#e2ae1a", "#f0a100", "#fd8300"
PLATE = "#432613"
RED, RED_DARK = "#a43422", "#5a1512"
STEEL = "#8d8272"
FONTS = ["Noto Sans TC", "Noto Sans SC", "Microsoft JhengHei UI", "Microsoft YaHei UI"]  # 遊戲名稱是簡體字

# 分頁 -> [(鍵, 名稱, 說明, 種類, 選項)]，預設值在 settings.DEFAULTS
# 種類：switch 開關、number 數字（選項是 最小, 最大, 每格, 單位, 0 的顯示）、choice 選一個
GIVE_UP, STOP, FIGHT = settings.GIVE_UP, settings.STOP, settings.FIGHT
SETTINGS = {
    "一般": [
        ("auto_next", "自動開下一輪", "打完或放棄都會接著開", "switch", None),
        ("round_limit", "跑幾輪後停", "放棄的也算一輪", "number", (0, 99, 1, " 輪", "不限")),
        ("swap_team", "自動換成 +5 隊員", "浮士德不換", "switch", None),
        ("keep_awake", "執行時不讓電腦睡眠", "", "switch", None),
        ("notify", "停下時通知我", "有音效", "switch", None),
    ],
    "商店": [
        ("wish_every_fuse", "合 4 級時用祈愿", "每次 5 星芒", "switch", None),
        ("refresh_max_early", "第 1～3 層刷新上限", "超過就離開商店", "number", (0, 150, 15, "", "只刷免費")),
        ("stock_keep_money", "第 4 層刷新後至少留", "強化兩件要 600", "number", (0, 1500, 50, "", "不留")),
        ("on_short", "湊不齊四件時", "錢和材料都用完才算", "choice", (GIVE_UP, STOP)),
        ("on_one_plus", "不夠強化兩件時", "四件都合好，但錢不夠", "choice", (FIGHT, GIVE_UP, STOP)),
    ],
    "戰鬥": [
        ("battle_restarts", "空洞不能用時重打", "第 1～3 層", "number", (0, 5, 1, " 次", "不重打")),
        ("boss_retries", "王沒打死時重打", "第 4、5 層，用完就放棄", "number", (0, 10, 1, " 次", "不重打")),
        ("on_danger", "避不掉危險節點時", "", "choice", (GIVE_UP, STOP)),
        ("auto_claim", "跑滿自動領獎", "每輪 5 個模組", "switch", None),
    ],
}
LOG_FILE = DATA / "紀錄.txt"
LOG_LINES, LOG_BYTES = 2000, 1_000_000


def font(size, weight=QFont.Bold):
    made = QFont(FONTS)
    made.setPixelSize(size)
    made.setWeight(weight)
    return made


def chamfer(rect, cut):
    """四角切掉的長方形。"""
    l, t, r, b = rect.left(), rect.top(), rect.right(), rect.bottom()
    return QPolygonF([QPointF(l + cut, t), QPointF(r - cut, t), QPointF(r, t + cut), QPointF(r, b - cut),
                      QPointF(r - cut, b), QPointF(l + cut, b), QPointF(l, b - cut), QPointF(l, t + cut)])


def fade(rect, top, bottom):
    shade = QLinearGradient(rect.topLeft(), rect.bottomLeft())
    shade.setColorAt(0, QColor(top))
    shade.setColorAt(1, QColor(bottom))
    return shade


def plate(p, rect, cut, fill, edge, width=2.5):
    """金屬牌：外圈暗、邊框亮、內圈再一道細線。"""
    p.setPen(QPen(QColor("#050403"), width + 2.5))
    p.setBrush(fill)
    p.drawPolygon(chamfer(rect, cut))
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(QColor(edge), width))
    p.drawPolygon(chamfer(rect, cut))
    inner = QColor(edge)
    inner.setAlpha(70)
    p.setPen(QPen(inner, 1))
    p.drawPolygon(chamfer(rect.adjusted(5, 5, -5, -5), max(cut - 3, 2)))


def label(text, size=18, color=CREAM, weight=QFont.Bold, wrap=False):
    widget = QLabel(text)
    widget.setFont(font(size, weight))
    widget.setStyleSheet(f"color: {color}; background: transparent;")
    widget.setWordWrap(wrap)
    return widget


class Plate(QAbstractButton):
    """切角按鈕。look：nav 選單、gold 主要、red 停止、dark 一般與分頁。"""
    LOOKS = {"nav": (PLATE, "#2f190c", "#a98146", CREAM), "gold": ("#f6bd2f", "#c17f10", "#ffe08a", "#241304"),
             "red": (RED, "#6d1d13", "#e08a62", "#ffe9d6"), "dark": ("#2a1c11", "#150d07", "#8a5d34", CREAM)}

    def __init__(self, text, look="dark", size=(150, 46), text_size=19, checkable=False):
        super().__init__()
        self.look, self.text_size = look, text_size
        self.setText(text)
        self.setCheckable(checkable)
        self.setFixedSize(*size)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        top, bottom, edge, ink = self.LOOKS[self.look]
        rect = QRectF(self.rect()).adjusted(3, 3, -3, -3)
        if self.isChecked():
            top, bottom, edge, ink = "#7a4a14", "#4a2a0b", AMBER, "#ffdf8c"
        elif self.isDown():
            top, bottom = bottom, bottom
        elif self.underMouse() or self.hasFocus():
            top, edge = QColor(top).lighter(125).name(), QColor(edge).lighter(125).name()
        plate(p, rect, 10, fade(rect, top, bottom), edge)
        p.setFont(font(self.text_size, QFont.Black))
        p.setPen(QColor(ink))
        p.drawText(rect, Qt.AlignCenter, self.text())


class Switch(QAbstractButton):
    changed = Signal(object)

    def __init__(self, on):
        super().__init__()
        self.setCheckable(True)
        self.setChecked(on)
        self.toggled.connect(lambda on: self.changed.emit(on))
        self.setFixedSize(104, 42)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        on, rect = self.isChecked(), QRectF(self.rect()).adjusted(3, 3, -3, -3)
        edge = AMBER if on else "#6b563f"
        plate(p, rect, 9, QColor("#3a2408" if on else WELL), QColor(edge).lighter(120 if self.underMouse() else 100))
        knob = QRectF(rect.right() - 45 if on else rect.left() + 6, rect.top() + 6, 39, rect.height() - 12)
        p.setPen(Qt.NoPen)
        p.setBrush(fade(knob, "#f6bd2f", "#c17f10") if on else QColor("#5d4c3a"))
        p.drawPolygon(chamfer(knob, 6))
        p.setFont(font(18, QFont.Black))
        p.setPen(QColor("#ffdf8c" if on else DIM))
        side = QRectF(rect.left(), rect.top(), rect.width() - 42, rect.height())
        p.drawText(side if on else side.translated(42, 0), Qt.AlignCenter, "開" if on else "關")


class Stepper(QWidget):
    changed = Signal(object)

    def __init__(self, value, options):
        super().__init__()
        self.low, self.high, self.gap, self.unit, self.zero = options
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        self.shown = label("", 20, "#ffdf8c", QFont.Black)
        self.shown.setAlignment(Qt.AlignCenter)
        self.shown.setFixedWidth(104)
        for text, delta in (("−", -1), ("", 0), ("+", 1)):
            if not delta:
                row.addWidget(self.shown)
                continue
            step = Plate(text, "dark", (46, 42), 22)
            step.setAutoRepeat(True)
            step.setAccessibleName("減少" if delta < 0 else "增加")
            step.clicked.connect(lambda _=False, d=delta: self.set(self.value + d * self.gap))
            row.addWidget(step)
        self.set(value)

    def set(self, value):
        self.value = max(self.low, min(self.high, value))
        self.changed.emit(self.value)
        self.shown.setText(self.zero if self.value == 0 else f"{self.value}{self.unit}")


class Choice(QWidget):
    changed = Signal(object)

    def __init__(self, value, options):
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(2)
        self.items = {}
        for text in options:
            item = Plate(text, "dark", (110, 42), 17, checkable=True)
            item.clicked.connect(lambda _=False, t=text: self.set(t))
            self.items[text] = item
            row.addWidget(item)
        self.set(value)

    def set(self, value):
        self.value = value
        for text, item in self.items.items():
            item.setChecked(text == value)
        self.changed.emit(value)


class Route(QWidget):
    """五層路線：走過的實心、正在打的亮起，像遊戲的「迷宮進度」。"""
    STOPS = ("1 層", "2 層", "3 層", "4 層", "5 層", "領獎")

    def __init__(self):
        super().__init__()
        self.setFixedHeight(104)
        self.at = -1

    def go(self, at):
        self.at = at
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        left, right, y = 44, self.width() - 44, 36
        gap = (right - left) / (len(self.STOPS) - 1)
        for i in range(len(self.STOPS) - 1):
            p.setPen(QPen(QColor(GOLD if i < self.at else "#4a3826"), 4))
            p.drawLine(QPointF(left + gap * i, y), QPointF(left + gap * (i + 1), y))
        for i, name in enumerate(self.STOPS):
            x, done, now = left + gap * i, i < self.at, i == self.at
            p.save()
            p.translate(x, y)
            p.rotate(45)
            for size, edge, fill in ((18, "#050403", "#050403"), (16, AMBER if done or now else "#7a6248", WELL),
                                     (10, None, GOLD if done else ORANGE if now else "#2b1f13")):
                p.setPen(QPen(QColor(edge), 2.5) if edge else Qt.NoPen)
                p.setBrush(QColor(fill))
                p.drawRect(QRectF(-size, -size, size * 2, size * 2))
            p.restore()
            p.setFont(font(19, QFont.Black if now else QFont.Bold))
            p.setPen(QColor("#ffdf8c" if now else CREAM if done else DIM))
            p.drawText(QRectF(x - 50, y + 32, 100, 30), Qt.AlignCenter, name)


class Stats(QWidget):
    NAMES = ("完成", "放棄", "這輪時間", "目前經費")

    def __init__(self):
        super().__init__()
        self.setFixedHeight(92)
        self.values = ("",) * 4

    def show_values(self, values):
        self.values = values
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        width = (self.width() - 3 * 12) / 4
        for i, (name, value) in enumerate(zip(self.NAMES, self.values)):
            rect = QRectF(i * (width + 12), 0, width, self.height()).adjusted(3, 3, -3, -3)
            plate(p, rect, 10, QColor(WELL), "#7b5a38", 2)
            p.setFont(font(17))
            p.setPen(QColor(DIM))
            p.drawText(rect.adjusted(0, 9, 0, 0), Qt.AlignHCenter | Qt.AlignTop, name)
            p.setFont(font(28, QFont.Black))
            p.setPen(QColor(CREAM))
            p.drawText(rect.adjusted(0, 28, 0, 0), Qt.AlignCenter, value)


class LogBox(QTextEdit):
    def __init__(self, lines, scroll=True):
        super().__init__(readOnly=True)
        self.setFont(font(17))
        self.document().setMaximumBlockCount(lines)
        self.scroll = scroll
        if not scroll:
            self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setStyleSheet(f"""
            QTextEdit {{ background: {WELL}; color: {CREAM}; border: 2px solid #7b5a38; padding: 10px 14px;
                         selection-background-color: #6b4512; }}
            QScrollBar:vertical {{ background: {WELL}; width: 14px; }}
            QScrollBar::handle:vertical {{ background: #8a5d34; min-height: 40px; }}
            QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
            QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}""")
        self.reset()

    def reset(self):
        self.empty = True
        self.setPlainText("還沒有紀錄")

    def add(self, text):
        """加一行。停在最下面才跟著捲，往上看舊的時不會被拉走。"""
        bar = self.verticalScrollBar()
        follow = not self.scroll or bar.value() >= bar.maximum() - 4
        if self.empty:
            self.clear()
        cursor, spacing = QTextCursor(self.document()), QTextBlockFormat()
        cursor.movePosition(QTextCursor.End)
        spacing.setBottomMargin(5)
        if not self.empty:
            cursor.insertBlock()
        cursor.setBlockFormat(spacing)
        cursor.insertText(text)
        self.empty = False
        if follow:
            bar.setValue(bar.maximum())

    def wheelEvent(self, event):
        if self.scroll:
            super().wheelEvent(event)


def tidy(line, title):
    """腳本印的一行 → (給人看的文字或 None, 目前畫面)。"""
    text = re.sub(r"(，|。)?(請檢查 debug/\S+|畫面在 debug 資料夾。?)", "", line).strip()
    text = re.sub(r"\s*\(-?\d+, -?\d+\)$", "", text)  # 座標只有除錯時有用
    text = re.sub(r"(，停止|，停下等你)。?$", "", text)     # 標題已經寫「已停止」
    if text.startswith("畫面："):
        return None, text[3:]
    if text.startswith("點擊："):
        return f"{title}：{text[3:]}", title
    if not text or text.startswith("請讓遊戲視窗在最前面"):
        return None, title
    return text, title


class Runner(QObject):
    """背景的腳本。訊號都會回到主執行緒。"""
    line = Signal(str)
    event = Signal(str, object)
    ended = Signal()

    def __init__(self):
        super().__init__()
        self.process = None
        self.command = [sys.executable, *([] if FROZEN else ["-X", "utf8", __file__]), "--worker"]

    def running(self):
        return self.process is not None

    def start(self):
        self.process = subprocess.Popen(self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT, cwd=DATA, creationflags=subprocess.CREATE_NO_WINDOW)
        threading.Thread(target=self._read, args=(self.process,), daemon=True).start()

    def _read(self, process):
        for raw in process.stdout:
            text = raw.decode("utf-8", "replace").rstrip()
            if text.startswith(status.MARK):
                self.event.emit(*json.loads(text[1:]))
            elif text:
                self.line.emit(text)
        process.wait()
        self.process = None
        self.ended.emit()

    def tell(self, word):
        try:
            self.process.stdin.write(f"{word}\n".encode())
            self.process.stdin.flush()
        except (AttributeError, OSError):
            pass

    def kill(self, process):
        """強制結束 process；已經結束或換了一個新的就不動。"""
        if process and process is self.process:
            process.kill()
            import control
            control.button_up(None)  # 正在拖曳時被砍掉，滑鼠左鍵會卡著


def focus_game():
    """把遊戲叫到最前面。找不到遊戲回傳 False。"""
    import window_capture as win
    hwnd = win.user32.FindWindowW(None, win.TITLE)
    if not hwnd:
        return False
    if win.user32.IsIconic(hwnd):
        win.user32.ShowWindow(hwnd, 9)
    win.user32.SetForegroundWindow(hwnd)
    return True


class RunPage(QWidget):
    stopped = Signal(str, str)  # (種類, 原因)

    def __init__(self, history):
        super().__init__()
        page = QVBoxLayout(self)
        page.setContentsMargins(0, 0, 0, 0)
        page.setSpacing(12)
        self.state, self.doing = label("", 38, weight=QFont.Black), label("", 18, DIM, wrap=True)
        words = QVBoxLayout()
        words.setSpacing(0)
        words.addWidget(self.state)
        words.addWidget(self.doing)
        self.start = Plate("開始", "gold", (184, 64), 28)
        self.after = Plate("跑完這輪就停", "dark", (172, 58), 19, checkable=True)
        self.stop = Plate("立刻停止 F8", "red", (172, 58), 20)
        self.photo = Plate("看當時截圖", "dark", (150, 58), 19)
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addLayout(words, 1)
        for widget in (self.photo, self.after, self.stop, self.start):
            head.addWidget(widget, 0, Qt.AlignVCenter)
        page.addLayout(head)
        self.route, self.stats, self.recent, self.history = Route(), Stats(), LogBox(3, scroll=False), history
        self.recent.setFixedHeight(126)
        page.addWidget(self.route)
        page.addStretch(1)
        page.addWidget(self.stats)
        page.addStretch(1)
        page.addWidget(self.recent)

        self.runner = Runner()
        self.runner.line.connect(self.add_line)
        self.runner.event.connect(self.on_event)
        self.runner.ended.connect(self.on_ended)
        self.start.clicked.connect(self.begin)
        self.stop.clicked.connect(self.halt)
        self.after.clicked.connect(self.finish_round)
        self.photo.clicked.connect(lambda: os.startfile(self.shot))
        self.clock = QTimer(self, interval=1000)
        self.clock.timeout.connect(self.tick)
        self.rounds, self.money, self.since, self.title, self.shot, self.ending = {}, None, None, "", None, None
        self.log = None
        self.show_state("idle", "按開始就跑")

    def show_state(self, state, doing):
        running = state in ("running", "paused")
        title, color = {"idle": ("待命中", CREAM), "running": ("執行中", AMBER), "paused": ("暫停中", "#ffdf8c"),
                        "done": ("跑完了", GOLD), "stopped": ("已停止", "#ff7d5c")}[state]
        self.state.setText(title)
        self.state.setStyleSheet(f"color: {color}; background: transparent;")
        self.doing.setText(doing)
        self.start.setVisible(not running)
        self.stop.setVisible(running)
        self.after.setVisible(running)
        self.photo.setVisible(not running and bool(self.shot))
        self.tick()

    def tick(self):
        spent = "—" if self.since is None else f"{int(time.time() - self.since) // 60} 分"
        self.stats.show_values((str(self.rounds.get("完成", 0)), str(self.rounds.get("放棄", 0)), spent,
                                "—" if self.money is None else str(self.money)))

    def begin(self):
        if self.runner.running():
            return
        if not focus_game():
            self.show_state("stopped", "找不到遊戲，請先打開 Limbus Company")
            return
        self.rounds, self.money, self.since, self.shot, self.ending = {}, None, time.time(), None, None
        self.recent.reset()
        self.history.reset()
        self.log = open(LOG_FILE, "w", encoding="utf-8")
        self.after.setChecked(False)
        self.stop.setEnabled(True)
        self.route.go(-1)
        self.runner.start()
        self.clock.start()
        self.show_state("running", "啟動中")

    def halt(self):
        self.stop.setEnabled(False)
        self.doing.setText("正在停下")
        self.runner.tell("stop")
        process = self.runner.process
        QTimer.singleShot(8000, lambda: self.runner.kill(process))  # 正常一秒內會停；卡住才強制結束

    def finish_round(self):
        self.runner.tell(f"after {'on' if self.after.isChecked() else 'off'}")
        focus_game()

    def add_line(self, line):
        text, self.title = tidy(line, self.title)
        if not text:
            return
        self.doing.setText(text)
        self.write(text if text.startswith("──") else f"{time.strftime('%H:%M:%S')}  {text}")

    def write(self, text):
        self.recent.add(text)
        self.history.add(text)
        if self.log:
            if self.log.tell() > LOG_BYTES:  # 太大就只留後半
                self.log.close()
                kept = LOG_FILE.read_text(encoding="utf-8")[-LOG_BYTES // 6:]
                self.log = open(LOG_FILE, "w", encoding="utf-8")
                self.log.write(kept[kept.find("\n") + 1:])
            self.log.write(text + "\n")
            self.log.flush()

    def on_event(self, kind, value):
        if kind == "floor":
            self.route.go(-1 if value is None else value - 1)
        elif kind == "money" and value is not None:
            self.money = value
        elif kind == "rounds":
            self.rounds = value
        elif kind == "round":
            self.since = time.time()
        elif kind == "paused":
            self.show_state("paused" if value else "running", "點一下遊戲就會繼續" if value else "繼續")
        elif kind == "stopped":
            self.ending = value
        self.tick()

    def on_ended(self):
        end = self.ending or {"kind": "error", "reason": "腳本突然關閉", "shot": None}
        if not self.stop.isEnabled():  # 按了停止鈕，不管怎麼結束都算手動停止
            end = {"kind": "user", "reason": "手動停止", "shot": None}
        reason, _ = tidy(end["reason"], "")
        self.clock.stop()
        self.shot = end["shot"]
        self.write(f"{time.strftime('%H:%M:%S')}  停止：{reason}")
        self.log.close()
        self.log = None
        if self.shot:
            text = LOG_FILE.read_text(encoding="utf-8").splitlines()[-200:]
            with open(re.sub(r"png$", "txt", self.shot), "w", encoding="utf-8") as file:
                file.write("\n".join(text))
        self.show_state("done" if end["kind"] == "done" else "stopped", reason or "")
        self.stopped.emit(end["kind"], reason or "")


class SettingsPage(QWidget):
    def __init__(self, rows):
        super().__init__()
        page = QVBoxLayout(self)
        page.setContentsMargins(0, 0, 0, 0)
        page.setSpacing(0)
        self.fields = {}
        for index, row in enumerate(rows):
            page.addWidget(self._row(*row))
            if index < len(rows) - 1:
                line = QWidget()
                line.setFixedHeight(2)
                line.setStyleSheet("background: #3a2817;")
                page.addWidget(line)
        page.addStretch(1)
        foot = QHBoxLayout()
        foot.addWidget(label("改了就會自動存", 17, DIM), 1)
        reset = Plate("恢復預設", "dark", (134, 44), 18)
        reset.clicked.connect(self.reset)
        foot.addWidget(reset)
        page.addLayout(foot)

    def _row(self, key, name, note, kind, options):
        frame = QWidget()
        frame.setFixedHeight(82)
        line = QHBoxLayout(frame)
        line.setContentsMargins(4, 0, 0, 0)
        words = QVBoxLayout()
        words.setSpacing(0)
        words.addStretch(1)
        words.addWidget(label(name, 22, weight=QFont.Black))
        if note:
            words.addWidget(label(note, 16, DIM))
        words.addStretch(1)
        line.addLayout(words, 1)
        value = settings.get(key)
        field = {"switch": lambda: Switch(value), "number": lambda: Stepper(value, options),
                 "choice": lambda: Choice(value, options)}[kind]()
        field.setAccessibleName(name)
        field.changed.connect(lambda new, k=key: settings.save({k: new}))
        self.fields[key] = field
        line.addWidget(field, 0, Qt.AlignVCenter)
        return frame

    def reset(self):
        for key, field in self.fields.items():
            (field.setChecked if isinstance(field, Switch) else field.set)(settings.DEFAULTS[key])


class AboutPage(QWidget):
    def __init__(self):
        super().__init__()
        page = QVBoxLayout(self)
        page.setSpacing(14)
        page.addWidget(label(f"兔子洞 {VERSION}", 30, AMBER, QFont.Black))
        for text in ("浮士德單人刷鏡牢的自動化工具，個人使用。", "遊戲需為簡體中文、視窗 1920x1080。",
                     "辨識圖與節點模型取自 AhabAssistantLimbusCompany，依 AGPL-3.0 公開原始碼。",
                     "遊戲素材的權利屬於 Project Moon。"):
            page.addWidget(label(text, 19, wrap=True))
        page.addStretch(1)


class Corner(QAbstractButton):
    """右上角的縮小、關閉。"""
    def __init__(self, kind):
        super().__init__()
        self.kind = kind
        self.setFixedSize(58, 58)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover)
        self.setAccessibleName({"min": "縮小", "close": "關閉"}[kind])

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect()).adjusted(4, 4, -4, -4)
        hot = self.underMouse() or self.hasFocus()
        plate(p, rect, 15, fade(rect, "#3b2a1a", "#170f09"), AMBER if hot else "#a98146")
        p.setPen(QPen(QColor("#ffdf8c" if hot else GOLD), 5, Qt.SolidLine, Qt.FlatCap))
        c = rect.center()
        if self.kind == "min":
            p.drawLine(QPointF(c.x() - 11, c.y()), QPointF(c.x() + 11, c.y()))
        else:
            for s in (1, -1):
                p.drawLine(QPointF(c.x() - 10, c.y() - 10 * s), QPointF(c.x() + 10, c.y() + 10 * s))


class Window(QWidget):
    BANNER = QRectF(0, 20, WIDTH, 84)
    FRAME = QRectF(236, 176, WIDTH - 236 - 22, HEIGHT - 176 - 34)

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.Window)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setWindowTitle("兔子洞")
        self.setWindowIcon(QIcon(emblem(256)))
        self.setFixedSize(QSize(WIDTH, HEIGHT))
        self.back, self.grip = None, None

        for kind, x in (("min", WIDTH - 148), ("close", WIDTH - 82)):
            corner = Corner(kind)
            corner.setParent(self)
            corner.move(x, 33)
            corner.clicked.connect(self.showMinimized if kind == "min" else self.close)

        self.history = LogBox(LOG_LINES)
        self.run = RunPage(self.history)
        self.run.stopped.connect(self.on_stopped)
        self.tray = QSystemTrayIcon(self.windowIcon(), self)
        self.sections = {"執行": {"狀態": self.run, "紀錄": self.history},
                         "設定": {name: SettingsPage(rows) for name, rows in SETTINGS.items()},
                         "關於": {"說明": AboutPage()}}
        self.pages = QStackedWidget(self)
        frame = self.FRAME
        self.pages.setGeometry(int(frame.x() + 46), int(frame.y() + 40), int(frame.width() - 92),
                               int(frame.height() - 80))
        self.nav, self.tabs = {}, []
        for index, (name, pages) in enumerate(self.sections.items()):
            item = Plate(name, "nav", (184, 62), 25, checkable=True)
            item.setParent(self)
            item.move(26, 178 + index * 78)
            item.clicked.connect(lambda _=False, n=name: self.open(n))
            self.nav[name] = item
            for page in pages.values():
                self.pages.addWidget(page)
        self.open("執行")
        spot = settings.load().get("_window")
        if spot and any(screen.availableGeometry().contains(QPoint(spot[0] + 200, spot[1] + 60))
                        for screen in QApplication.screens()):
            self.move(*spot)

    def on_stopped(self, kind, reason):
        if kind == "user" or not settings.get("notify"):
            return
        import winsound
        winsound.MessageBeep(winsound.MB_ICONASTERISK if kind == "done" else winsound.MB_ICONHAND)
        self.tray.show()
        self.tray.showMessage("兔子洞：" + ("跑完了" if kind == "done" else "停下了"), reason, self.windowIcon(), 15000)

    def closeEvent(self, event):
        runner = self.run.runner
        if runner.running():
            answer = QMessageBox.question(self, "兔子洞", "腳本還在跑，要停下並關閉嗎？")
            if answer != QMessageBox.Yes:
                event.ignore()
                return
            process = runner.process
            runner.tell("stop")
            try:
                process.wait(8)
            except (subprocess.TimeoutExpired, AttributeError):
                runner.kill(process)
        settings.save({"_window": [self.x(), self.y()]})
        self.tray.hide()
        event.accept()

    def open(self, section, tab=None):
        for name, item in self.nav.items():
            item.setChecked(name == section)
        for item in self.tabs:
            item.hide()
            item.deleteLater()
        self.tabs = []
        pages = self.sections[section]
        tab = tab or next(iter(pages))
        for index, name in enumerate(pages):
            item = Plate(name, "dark", (138, 48), 21, checkable=True)
            item.setParent(self)
            item.move(int(self.FRAME.x() + 84 + index * 146), int(self.FRAME.y() - 40))
            item.setChecked(name == tab)
            item.clicked.connect(lambda _=False, s=section, t=name: self.open(s, t))
            item.show()
            self.tabs.append(item)
        self.pages.setCurrentWidget(pages[tab])
        self.back = None
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and event.position().y() < self.BANNER.bottom():
            self.windowHandle().startSystemMove()

    def paintEvent(self, _):
        if not self.back:
            scale = self.devicePixelRatioF()
            self.back = QPixmap(self.size() * scale)
            self.back.setDevicePixelRatio(scale)
            self.back.fill(Qt.transparent)
            self.draw_back(QPainter(self.back))
        QPainter(self).drawPixmap(0, 0, self.back)

    def draw_back(self, p):
        p.setRenderHint(QPainter.Antialiasing)
        shape = QPainterPath()
        shape.addRoundedRect(QRectF(0, 0, WIDTH, HEIGHT), 16, 16)
        p.setClipPath(shape)
        p.fillRect(self.rect(), QColor(BACK))
        p.setPen(QPen(QColor(255, 255, 255, 7), 1))
        for x in range(-HEIGHT, WIDTH, 9):
            p.drawLine(x, HEIGHT, x + HEIGHT, 0)
        self.draw_banner(p)
        self.draw_chains(p)
        self.draw_frame(p)
        p.setPen(QPen(QColor("#4a3826"), 2))
        p.setBrush(Qt.NoBrush)
        p.setClipping(False)
        p.drawRoundedRect(QRectF(1, 1, WIDTH - 2, HEIGHT - 2), 16, 16)
        p.end()

    def draw_banner(self, p):
        b = self.BANNER
        red = QLinearGradient(b.topLeft(), b.topRight())
        for at, color in ((0, "#7d1b17"), (0.45, "#94251c"), (1, RED_DARK)):
            red.setColorAt(at, QColor(color))
        p.fillRect(b, red)
        p.fillRect(b, fade(b, "#00000000", "#66000000"))
        for y, h in ((b.top(), 4), (b.bottom() - 4, 4)):
            p.fillRect(QRectF(0, y, WIDTH, h), QColor(ORANGE))
            p.fillRect(QRectF(0, y - 2 if y == b.top() else y + h, WIDTH, 2), QColor("#3a1206"))
        p.drawPixmap(QRectF(28, 8, 104, 104), emblem(208), QRectF(0, 0, 208, 208))
        words = QPainterPath()
        words.addText(QPointF(152, 80), font(50, QFont.Black), "兔子洞")
        p.setPen(QPen(QColor("#2a0b05"), 7, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        p.drawPath(words)
        p.setPen(Qt.NoPen)
        p.setBrush(fade(words.boundingRect(), "#ffe08a", "#d08a10"))
        p.drawPath(words)
        p.setFont(font(21, QFont.Bold))
        p.setPen(QColor("#f3cfa6"))
        p.drawText(QPointF(322, 78), f"鏡牢自動化  {VERSION}")

    def draw_chains(self, p):
        p.setBrush(Qt.NoBrush)
        for x in (44, 192):
            for y in range(134, HEIGHT - 140, 13):
                p.setPen(QPen(QColor("#050403"), 5))
                p.drawEllipse(QPointF(x, y), 3.5, 6)
                p.setPen(QPen(QColor("#8a6a3c"), 2.2))
                p.drawEllipse(QPointF(x, y), 3.5, 6)
        bar = QRectF(24, 134, 188, 13)
        plate(p, bar, 4, fade(bar, "#f3c23c", "#9a6a12"), "#ffe08a", 1.5)

    def draw_frame(self, p):
        f = self.FRAME
        tabs = 146 * len(self.tabs)
        shape = QPolygonF([QPointF(*q) for q in (
            (f.left(), f.top() + 34), (f.left() + 34, f.top()), (f.left() + 52, f.top()),
            (f.left() + 52, f.top() - 38), (f.left() + 70, f.top() - 54), (f.left() + 94 + tabs, f.top() - 54),
            (f.left() + 112 + tabs, f.top() - 38), (f.left() + 112 + tabs, f.top()), (f.right() - 34, f.top()),
            (f.right(), f.top() + 34), (f.right(), f.bottom() - 34), (f.right() - 34, f.bottom()),
            (f.left() + 34, f.bottom()), (f.left(), f.bottom() - 34))])
        p.setPen(QPen(QColor("#050403"), 7))
        p.setBrush(fade(f.adjusted(0, -54, 0, 0), "#8a5226", "#5a3116"))
        p.drawPolygon(shape)
        path = QPainterPath()
        path.addPolygon(shape)
        p.save()
        p.setClipPath(path, Qt.IntersectClip)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(30, 14, 4, 120))
        for row, y in enumerate(range(int(f.top()) - 52, int(f.bottom()), 9)):
            for x in range(int(f.left()) + (row % 2) * 5, int(f.right()), 10):
                p.drawEllipse(QPointF(x, y), 1.7, 1.7)
        p.restore()
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor("#c98a4b"), 2.5))
        p.drawPolygon(shape)
        for inset, color, width in ((18, "#050403", 9), (18, STEEL, 5), (25, "#2a2018", 5), (30, "#6d6354", 2)):
            p.setPen(QPen(QColor(color), width))
            p.setBrush(QColor(PANEL) if inset == 18 else Qt.NoBrush)
            p.drawRoundedRect(f.adjusted(inset, inset, -inset, -inset), 18, 18)
        inside = f.adjusted(33, 33, -33, -33)
        p.setPen(QPen(QColor(0, 0, 0, 45), 1))
        for y in range(int(inside.top()), int(inside.bottom()), 4):
            p.drawLine(QPointF(inside.left(), y), QPointF(inside.right(), y))
        c, y = f.center().x(), f.bottom()
        gold = QPolygonF([QPointF(*q) for q in ((c - 104, y - 12), (c + 104, y - 12), (c + 104, y + 6), (c + 62, y + 6),
                                                (c + 46, y + 22), (c - 46, y + 22), (c - 62, y + 6), (c - 104, y + 6))])
        p.setPen(QPen(QColor("#050403"), 4))
        p.setBrush(fade(gold.boundingRect(), "#f3c23c", "#8f5f0e"))
        p.drawPolygon(gold)
        p.setPen(QPen(QColor("#ffe08a"), 1.5))
        p.setBrush(Qt.NoBrush)
        p.drawPolygon(gold)


def emblem(size):
    """兔子標誌，也拿來當視窗和 EXE 的圖示。"""
    image = QPixmap(size, size)
    image.fill(Qt.transparent)
    p = QPainter(image)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(size / 104, size / 104)
    rect = QRectF(3, 3, 98, 98)
    plate(p, rect, 28, fade(rect, "#4a3117", "#1b1007"), GOLD, 4)
    p.setPen(QPen(QColor(GOLD), 5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.setBrush(QColor("#241505"))
    c = rect.center()
    for side in (-1, 1):  # 兔耳
        ear = QPainterPath(QPointF(c.x() + side * 5, c.y() + 4))
        ear.cubicTo(QPointF(c.x() + side * 2, c.y() - 22), QPointF(c.x() + side * 13, c.y() - 42),
                    QPointF(c.x() + side * 19, c.y() - 33))
        ear.cubicTo(QPointF(c.x() + side * 25, c.y() - 24), QPointF(c.x() + side * 23, c.y() - 6),
                    QPointF(c.x() + side * 17, c.y() + 6))
        p.drawPath(ear)
    p.drawEllipse(QPointF(c.x(), c.y() + 17), 23, 17)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(GOLD))
    for side in (-1, 1):
        p.drawEllipse(QPointF(c.x() + side * 9, c.y() + 14), 3.2, 3.8)
    p.end()
    return image


def main():
    if "--worker" in sys.argv or "--check" in sys.argv:
        import worker
        worker.check(sys.argv[2:]) if "--check" in sys.argv else worker.main()
        return
    app = QApplication(sys.argv)
    lock = QLockFile(str(DATA / "running.lock"))
    if not lock.tryLock(100):
        QMessageBox.information(None, "兔子洞", "兔子洞已經開著了。")
        return
    window = Window()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
