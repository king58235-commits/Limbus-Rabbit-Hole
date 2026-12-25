"""打包成資料夾版 EXE：python -X utf8 build.py，結果在 dist/兔子洞/ 和 dist/兔子洞-版本.zip。"""
import shutil
import sys
from pathlib import Path

import PyInstaller.__main__

ROOT = Path(__file__).parent
NAME = "兔子洞"
# 用不到又很大的檔案：影片解碼、軟體 OpenGL、Qt 翻譯
UNUSED = ("opencv_videoio_ffmpeg*.dll", "opengl32sw.dll", "PySide6/translations")
KEEP = ("settings.json", "floor.txt", "map.json", "紀錄.txt")  # 重新打包時保留自己的設定和紀錄，壓縮檔裡不放
EXCLUDE = ("PySide6.QtNetwork", "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtPdf", "PySide6.QtSvg", "tkinter",
           "matplotlib", "pytest", "PyInstaller")


def make_icon(path):
    from PySide6.QtWidgets import QApplication
    import gui
    app = QApplication.instance() or QApplication(["build", "-platform", "offscreen"])
    if not gui.emblem(256).save(str(path), "ICO"):
        sys.exit("圖示存檔失敗")
    return app


def main():
    import gui
    work, out = ROOT / "build", ROOT / "dist"
    work.mkdir(exist_ok=True)
    icon = work / "icon.ico"
    make_icon(icon)
    folder = out / NAME
    mine = {name: (folder / name).read_bytes() for name in KEEP if (folder / name).exists()}
    stops, spare = folder / "停止紀錄", work / "停止紀錄"
    if stops.exists():
        shutil.rmtree(spare, ignore_errors=True)
        shutil.move(stops, spare)
    PyInstaller.__main__.run([
        str(ROOT / "gui.py"), "--noconfirm", "--onedir", "--windowed", "--name", NAME, "--icon", str(icon),
        "--distpath", str(out), "--workpath", str(work), "--specpath", str(work), "--paths", str(ROOT),
        "--add-data", f"{ROOT / 'assets'};assets", "--add-data", f"{ROOT / 'templates'};templates",
        "--collect-data", "rapidocr", "--hidden-import", "worker", "--hidden-import", "bot",
        *(part for name in EXCLUDE for part in ("--exclude-module", name))])
    for pattern in UNUSED:
        for path in (folder / "_internal").rglob(pattern):
            shutil.rmtree(path) if path.is_dir() else path.unlink()
    for name in ("LICENSE", "README.md"):
        shutil.copy(ROOT / name, folder)
    size = sum(path.stat().st_size for path in folder.rglob("*") if path.is_file())
    print(f"完成：{folder}，{size / 1e6:.0f} MB（{NAME} {gui.VERSION}）")
    if "--zip" in sys.argv:
        print("壓縮：", shutil.make_archive(str(out / f"{NAME}-{gui.VERSION}"), "zip", out, NAME))
    for name, data in mine.items():
        (folder / name).write_bytes(data)
    if spare.exists():
        shutil.move(spare, stops)


if __name__ == "__main__":
    main()
