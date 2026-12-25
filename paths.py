"""檔案位置。打包成 EXE 後，圖檔在解開的資料夾裡，設定和紀錄要放在 EXE 旁邊。"""
import sys
from pathlib import Path

FROZEN = getattr(sys, "frozen", False)
ROOT = Path(sys._MEIPASS) if FROZEN else Path(__file__).parent  # 範本、模型
DATA = Path(sys.executable).parent if FROZEN else ROOT          # 設定、樓層、地圖、紀錄
