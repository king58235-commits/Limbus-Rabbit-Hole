"""範本載入與比對。"""
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).parent
IMAGES = ROOT / "assets" / "images" / "default"
SCALE = 0.75  # AALC 範本以 1440p 為基準，遊戲視窗固定 1080p


def load_gray(path):
    # cv2.imread 在 Windows 讀不了非 ASCII 路徑，改用 imdecode
    return cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_GRAYSCALE)


def load_template(path, scale=SCALE):
    """AALC 的範本多半是 2560x1440 黑底，只有目標區域有內容：裁出內容後縮放。"""
    image = load_gray(path)
    ys, xs = np.nonzero(image)
    if len(xs) == 0:
        return None
    image = image[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    return cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)


@lru_cache(maxsize=None)
def template(name):
    """name 例如 'share/mirror/get_reward_card/gain_ego.png'。"""
    image = load_template(IMAGES / name)
    if image is None:
        raise ValueError(f"範本是空的：{name}")
    return image


def match(screen, image):
    """回傳 (相似度, 中心座標)。"""
    result = cv2.matchTemplate(screen, image, cv2.TM_CCOEFF_NORMED)
    _, score, _, (x, y) = cv2.minMaxLoc(result)
    height, width = image.shape
    return score, (x + width // 2, y + height // 2)


def find(screen, name, threshold=0.9):
    """找到回傳中心座標，否則 None。"""
    score, center = match(screen, template(name))
    return center if score >= threshold else None


def find_all(screen, name, threshold=0.9):
    """回傳所有比中的中心座標（相近的只留一個），由上到下、由左到右。"""
    image = template(name)
    result = cv2.matchTemplate(screen, image, cv2.TM_CCOEFF_NORMED)
    height, width = image.shape
    points = []
    for y, x in zip(*np.nonzero(result >= threshold)):
        center = (int(x) + width // 2, int(y) + height // 2)
        if all(abs(center[0] - px) > width or abs(center[1] - py) > height for px, py in points):
            points.append(center)
    return sorted(points, key=lambda point: (point[1], point[0]))
