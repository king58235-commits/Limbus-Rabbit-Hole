"""第 4、5 層商店：用「治療罪人」把浮士德理智回到 45。"""
from ocr import read, read_price
from vision import ROOT, load_gray, match

TITLE_MARK = (255, 55, 432, 100)       # 治療畫面左上的「治療罪人」
SANITY_BOX = (268, 993, 306, 1028)     # 底部第 2 格（浮士德）的理智值
MONEY_BOX = (1660, 150, 1800, 200)
HEAL_BUTTON = (297, 710)               # 商店裡的「治療罪人」
OPTION_ONE = (1520, 315)               # 1 名罪人大量恢復
EXTRA_HEAL = (1530, 520)               # 結果畫面的「額外恢復」
FAUST = (262, 975)
BOTTOM_BUTTON = (1698, 971)            # 選擇／離開
COST = 100


def sanity_full(color):
    """理智 45：藍底的 45（負數是紫底或紅底）。"""
    x0, y0, x1, y1 = SANITY_BOX
    crop = color[y0:y1, x0:x1].reshape(-1, 3).astype(int)
    blue, red = crop[:, 0].mean(), crop[:, 2].mean()
    return blue > red + 25 and read_price(color, SANITY_BOX) == 45


def is_heal_screen(gray):
    x0, y0, x1, y1 = TITLE_MARK
    image = load_gray(ROOT / "templates" / "heal_title.png")
    return match(gray[y0 - 20:y1 + 20, x0 - 20:x1 + 20], image)[0] >= 0.85


def next_step(color):
    """回傳 (說明, 座標)；看不懂的畫面回傳 None。"""
    result = read(color)
    text = " ".join(result.txts or ())
    if "疲倦" in text:  # 選人
        if "选择" in [t.strip() for t in (result.txts or ())]:
            return "按「選擇」治療浮士德", BOTTOM_BUTTON
        return "選浮士德", FAUST
    if "恢复了" in text:  # 結果
        if sanity_full(color):
            return "理智已滿，離開治療", BOTTOM_BUTTON
        return "理智還不到 45，額外恢復", EXTRA_HEAL
    if "大量恢复" in text:  # 選治療方式
        if sanity_full(color):
            return "理智已滿，返回", BOTTOM_BUTTON
        money = read_price(color, MONEY_BOX)
        if money is None or money < COST:
            print(f"  經費 {money}，不夠治療")
            return None
        return "選 1 名罪人大量恢復", OPTION_ONE
    return None
