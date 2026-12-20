"""拿 AALC 的範本比對 capture.png，列出最相似的結果。只讀圖片，不操作遊戲。"""
from vision import IMAGES, ROOT, load_gray, load_template, match


def main():
    screen = load_gray(ROOT / "capture.png")
    paths = [p for lang in ("share", "zh_cn") for p in (IMAGES / lang).rglob("*.png")]
    for scale in (0.70, 0.75, 0.80, 1.0):
        hits = []
        for path in paths:
            template = load_template(path, scale)
            if template is None or min(template.shape) < 20:
                continue
            if template.shape[0] > screen.shape[0] or template.shape[1] > screen.shape[1]:
                continue
            score, center = match(screen, template)
            if score >= 0.8:
                hits.append((score, path.relative_to(IMAGES).as_posix(), center))
        print(f"--- 縮放 {scale}：{len(hits)} 個 >= 0.8")
        for score, name, center in sorted(hits, reverse=True)[:12]:
            print(f"{score:.3f}  {center}  {name}")


if __name__ == "__main__":
    main()
