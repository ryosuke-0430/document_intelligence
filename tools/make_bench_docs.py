#!/usr/bin/env python3
"""性能・精度の比較用に、10ページの日本語ベンチ文書を作る(機密を含まないダミー)。

出力(<出力先>/):
  clean/digital.pdf     デジタルPDF(テキスト層あり。**精度の正解**に使う)
  clean/scan.pdf        上の各ページを150dpiで画像化したPDF(スキャン相当・きれい)
  clean/pages/pNN.png   同、ページ画像
  degraded/digital.pdf  clean のコピー(正解用)
  degraded/scan.pdf     傾き・ぼけ・低解像度・ノイズ・JPEG劣化を加えたスキャン
  degraded/pages/pNN.png 同、ページ画像

必要: pip install reportlab pypdfium2==4.30.0 pillow numpy
使い方: python tools/make_bench_docs.py <出力先フォルダ>
"""
import shutil
import sys
from io import BytesIO
from pathlib import Path

import numpy as np
import pypdfium2 as pdfium
from PIL import Image, ImageFilter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

FONT = "HeiseiKakuGo-W5"
PARA = ("本規程は、当社が保有する情報資産の機密性、完全性及び可用性を維持するための基本的な事項を定める。"
        "情報資産の取扱いに当たっては、関係法令及び社内規程を遵守し、必要な管理策を講じなければならない。"
        "情報管理責任者は、定期的に運用状況を点検し、その結果を経営層へ報告するものとする。") * 2


def make_digital(path: Path, pages: int = 10):
    pdfmetrics.registerFont(UnicodeCIDFont(FONT))
    h = ParagraphStyle("h", fontName=FONT, fontSize=15, leading=22, spaceAfter=6)
    b = ParagraphStyle("b", fontName=FONT, fontSize=10.5, leading=17)
    story = []
    for p in range(1, pages + 1):
        story.append(Paragraph(f"第{p}章 情報資産の管理(ダミー)", h))
        for i in range(3):
            story += [Paragraph(f"第{p}{i + 1}条 " + PARA, b), Spacer(1, 3 * mm)]
        data = [["項目", "内容", "担当", "頻度"]] + [
            [f"項目{p}-{r}", f"管理策{r}の概要を示す", f"部門{r}", "年1回"] for r in range(1, 6)]
        t = Table(data, colWidths=[28 * mm, 70 * mm, 30 * mm, 25 * mm])
        t.setStyle(TableStyle([("FONT", (0, 0), (-1, -1), FONT, 9.5), ("GRID", (0, 0), (-1, -1), 0.5, colors.black),
                               ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey)]))
        story += [t, PageBreak()]
    SimpleDocTemplate(str(path), pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm).build(story[:-1])


def degrade(im: Image.Image, rng) -> Image.Image:
    """傾き±1.5°、約100dpi相当への縮小、ぼけ、ノイズ、コントラスト低下、JPEG品質35。"""
    im = im.convert("L")
    w, h = im.size
    im = im.rotate(rng.uniform(-1.5, 1.5), expand=False, fillcolor=255, resample=Image.BICUBIC)
    im = im.resize((int(w * 0.67), int(h * 0.67)), Image.BILINEAR)
    im = im.filter(ImageFilter.GaussianBlur(0.9))
    a = np.asarray(im, dtype=np.float32) + rng.normal(0, 10, (im.size[1], im.size[0]))
    a = np.clip(a * 0.92 + 8, 0, 255).astype(np.uint8)
    buf = BytesIO()
    Image.fromarray(a).save(buf, "JPEG", quality=35)
    return Image.open(BytesIO(buf.getvalue())).convert("RGB")


def save_set(dirpath: Path, imgs, dpi):
    (dirpath / "pages").mkdir(parents=True, exist_ok=True)
    for i, im in enumerate(imgs, 1):
        im.save(dirpath / "pages" / f"p{i:02d}.png")
    imgs[0].save(dirpath / "scan.pdf", save_all=True, append_images=imgs[1:], resolution=dpi)


def main():
    if len(sys.argv) < 2:
        sys.exit("使い方: python tools/make_bench_docs.py <出力先フォルダ>")
    out = Path(sys.argv[1])
    (out / "clean").mkdir(parents=True, exist_ok=True)
    (out / "degraded").mkdir(parents=True, exist_ok=True)
    digital = out / "clean" / "digital.pdf"
    make_digital(digital)
    doc = pdfium.PdfDocument(str(digital))
    clean = [doc[i].render(scale=150 / 72).to_pil().convert("RGB") for i in range(len(doc))]
    save_set(out / "clean", clean, 150)
    shutil.copy(digital, out / "degraded" / "digital.pdf")
    rng = np.random.default_rng(0)
    save_set(out / "degraded", [degrade(im, rng) for im in clean], 100)
    print(f"作成: {out}  (clean / degraded、各{len(clean)}ページ)")


if __name__ == "__main__":
    main()
