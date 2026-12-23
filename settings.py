"""使用者可以開關的選項，集中在 settings.json；之後做 GUI 也是改這一份。

沒有 settings.json 或缺少某一項時，用下面的預設值。
"""
import json
from pathlib import Path

FILE = Path(__file__).with_name("settings.json")
DEFAULTS = {
    "wish_every_fuse": True,  # 每次合成都勾「祈愿」（每次 5 星芒，提高抽中關鍵詞的機率）
}


def get(name):
    if FILE.exists():
        return json.loads(FILE.read_text(encoding="utf-8")).get(name, DEFAULTS[name])
    return DEFAULTS[name]
