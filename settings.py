"""使用者可以開關的選項，集中在 settings.json；之後做 GUI 也是改這一份。

沒有 settings.json 或缺少某一項時，用下面的預設值。
"""
import json
from pathlib import Path

FILE = Path(__file__).with_name("settings.json")
DEFAULTS = {
    "wish_every_fuse": True,  # 每次合成 4 級都勾「祈愿」（每次 5 星芒，提高抽中關鍵詞的機率）；合 3、2 級不勾
    "refresh_max_early": 45,  # 第 1~3 層商店，刷新價格到多少以內還刷（使用者 12/25）
    "stock_keep_money": 600,  # 第 4 層材料不夠合四件時，刷新後還剩這麼多經費就繼續刷（使用者 12/25）
}


def get(name):
    if FILE.exists():
        return json.loads(FILE.read_text(encoding="utf-8")).get(name, DEFAULTS[name])
    return DEFAULTS[name]
