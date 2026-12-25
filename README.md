# Limbus Rabbit Hole

Limbus Company 鏡像迷宮自動化（浮士德單人「兔子洞」打法），個人使用，仍在開發中。
接手開發請讀 [交接.md](交接.md) 與 [腳本規格.md](腳本規格.md)。

## 使用

1. 到 [Releases](https://github.com/king58235-commits/Limbus-Rabbit-Hole/releases) 下載壓縮檔，解壓後執行 `兔子洞.exe`，不用另外裝 Python
2. 打開遊戲（簡體中文，視窗會自動調成 1920x1080），按「開始」
3. 按 F8 或「立刻停止」隨時停下

需要浮士德「黑獸-卯魁首」和 EGO「空洞」。會真的操作滑鼠鍵盤，執行時遊戲要在最前面。
使用自動化工具有帳號風險，請自行斟酌。

從原始碼執行：`python -X utf8 gui.py`；打包：`python -X utf8 build.py --zip`

## 來源與授權

`assets/` 的辨識圖與節點模型取自
[AhabAssistantLimbusCompany](https://github.com/KIYI671/AhabAssistantLimbusCompany)
（commit e7ac8f51，AGPL-3.0），部分做法也參考該專案。本專案同樣以 AGPL-3.0 釋出。
遊戲畫面素材的權利屬於 Project Moon。
