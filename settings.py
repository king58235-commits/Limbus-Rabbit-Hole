"""使用者可以調的選項，存在 settings.json。GUI 改這一份，腳本每次用到時重讀。

沒有 settings.json 或缺少某一項時，用下面的預設值。
"""
import json

from paths import DATA, FROZEN

FILE = DATA / "settings.json"
STOP, GIVE_UP, FIGHT = "停下等我", "放棄重開", "照樣打王"
DEFAULTS = {
    "auto_next": True,          # 打完或放棄後自動開下一輪
    "round_limit": 0,           # 跑幾輪後停，0 是不限
    "swap_team": True,          # 開局把沒滿 +5 的隊員換掉
    "keep_awake": True,         # 執行時不讓電腦睡眠
    "notify": True,             # 停下時跳通知（GUI 用）
    "wish_every_fuse": True,    # 合 4 級時勾「祈愿」（每次 5 星芒）；合 3、2 級不勾
    "refresh_max_early": 45,    # 第 1~3 層商店，刷新價格到多少以內還刷（使用者 12/25）
    "stock_keep_money": 600,    # 第 4 層材料不夠合四件時，刷新後還剩這麼多經費就繼續刷（使用者 12/25）
    "on_short": GIVE_UP,        # 湊不齊四件時
    "on_one_plus": FIGHT,       # 四件合齊但只夠強化一件時（使用者 12/25 同意照打）
    "battle_restarts": 1,       # 第 1~3 層空洞不能用時，每場重打幾次
    "boss_retries": 3,          # 第 4、5 層王兩回合沒打死，重打幾次
    "on_danger": GIVE_UP,       # 避不掉危險節點時
    "auto_claim": True,         # 跑滿自動領獎（每輪 5 模組）
    "save_debug": not FROZEN,   # 每一步都存除錯截圖；開發用，EXE 版關掉
}


def load():
    try:
        return json.loads(FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def get(name):
    return load().get(name, DEFAULTS[name])


def save(changes):
    """只寫入有變的項目，其他保留。"""
    data = {**load(), **changes}
    spare = FILE.with_suffix(".tmp")  # 先寫暫存再換名，寫到一半當掉也不會弄壞原本的
    spare.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    spare.replace(FILE)
