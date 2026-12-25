"""腳本和 GUI 之間的傳話。GUI 啟動腳本時才會送，平常在終端機跑不受影響。"""
import json

MARK = "\x1f"  # 狀態行的開頭，用來跟一般紀錄分開
enabled = False
stop_now = False         # GUI 按了立刻停止
stop_after_round = False  # GUI 按了跑完這輪就停


class Finished(SystemExit):
    """照設定正常結束，不是出錯。"""


class UserStop(SystemExit):
    """使用者按 F8 或停止鈕。"""


def send(kind, value):
    if enabled:
        print(MARK + json.dumps([kind, value], ensure_ascii=False), flush=True)
