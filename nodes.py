"""用 AALC 的模型 (assets/model/best.onnx) 認地圖節點。前處理方式參考 AALC。"""
from functools import lru_cache

import cv2
import numpy as np

from vision import ROOT

MODEL = ROOT / "assets" / "model" / "best.onnx"
INPUT_WIDTH, INPUT_HEIGHT = 960, 544
CONFIDENCE = 0.4
CLASSES = ["battle", "boss_battle", "event", "focused_encounter",
           "risky_encounter", "shop", "abnormality_focused_encounter"]


@lru_cache(maxsize=1)
def session():
    import onnxruntime
    # 用位元組載入，避免非 ASCII 路徑的問題
    return onnxruntime.InferenceSession(MODEL.read_bytes(), providers=["CPUExecutionProvider"])


def detect(color):
    """回傳 [(種類, (x, y), 信心)]。color 是 BGR 畫面。"""
    height, width = color.shape[:2]
    scale = min(INPUT_WIDTH / width, INPUT_HEIGHT / height)
    resized = cv2.resize(color, (round(width * scale), round(height * scale)))
    pad_x = (INPUT_WIDTH - resized.shape[1]) // 2
    pad_y = (INPUT_HEIGHT - resized.shape[0]) // 2
    canvas = np.full((INPUT_HEIGHT, INPUT_WIDTH, 3), 114, np.uint8)
    canvas[pad_y:pad_y + resized.shape[0], pad_x:pad_x + resized.shape[1]] = resized
    blob = cv2.dnn.blobFromImage(canvas, scalefactor=1 / 255, swapRB=True)
    output = session().run(None, {session().get_inputs()[0].name: blob})[0][0].T

    boxes, scores, kinds = [], [], []
    for row in output:
        kind = int(np.argmax(row[4:]))
        if row[4 + kind] >= CONFIDENCE:
            boxes.append([float(row[0] - row[2] / 2), float(row[1] - row[3] / 2),
                          float(row[2]), float(row[3])])
            scores.append(float(row[4 + kind]))
            kinds.append(kind)
    if not boxes:
        return []
    found = []
    for index in np.asarray(cv2.dnn.NMSBoxes(boxes, scores, CONFIDENCE, 0.4)).reshape(-1):
        x, y, w, h = boxes[index]
        center = (int((x + w / 2 - pad_x) / scale), int((y + h / 2 - pad_y) / scale))
        found.append((CLASSES[kinds[index]], center, scores[index]))
    return found
