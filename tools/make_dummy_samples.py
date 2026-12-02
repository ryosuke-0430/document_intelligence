#!/usr/bin/env python3
"""計測コードの動作確認用に、機密を含まないダミー文書を作る。

作るもの(出力先フォルダ直下の型フォルダ):
  T2/D01_規程.pdf        見出し階層・本文・表(結合セル)を含むデジタルPDF(文字情報あり)
  T2/D02_規程_スキャン.png  D01 の1ページ目を画像化したもの(スキャン相当。OCRが必要)
  T3/D03_項目定義.docx    結合セルを含む表のあるWord
  T2/D04_要件.docx        見出し・箇条書き・本文のWord

必要: pip install reportlab python-docx pypdfium2
使い方: python tools/make_dummy_samples.py <出力フォルダ>
※ 実際の文書の代わりにはならない。コードが動くかの確認用。
"""
import sys
from pathlib import Path

from docx import Document
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

FONT = "HeiseiKakuGo-W5"
pdfmetrics.registerFont(UnicodeCIDFont(FONT))


def make_pdf(path: Path):
    h1 = ParagraphStyle("h1", fontName=FONT, fontSize=18, leading=26, spaceAfter=8)
    h2 = ParagraphStyle("h2", fontName=FONT, fontSize=14, leading=20, spaceBefore=10, spaceAfter=4)
    body = ParagraphStyle("body", fontName=FONT, fontSize=10.5, leading=17)
    story = [
        Paragraph("情報セキュリティ管理規程(ダミー)", h1),
        Paragraph("第1章 総則", h2),
        Paragraph("第1条 この規程は、当社の情報資産を適切に管理することを目的とする。詳細は第3章を参照すること。", body),
        Paragraph("第2条 本規程における用語の定義は、次の表のとおりとする。", body),
        Spacer(1, 4 * mm),
    ]
    data = [
        ["区分", "用語", "定義"],
        ["情報資産", "機密情報", "漏えいにより損害が生じる情報"],
        ["", "個人情報", "特定の個人を識別できる情報"],
        ["管理者", "情報管理責任者", "部門の情報資産を管理する者"],
    ]
    t = Table(data, colWidths=[30 * mm, 40 * mm, 90 * mm])
    t.setStyle(TableStyle([
        ("FONT", (0, 0), (-1, -1), FONT, 10),
        ("GRID", (0, 0), (-1, -1), 0.6, colors.black),
        ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
        ("SPAN", (0, 1), (0, 2)),  # 結合セル
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    story += [t, PageBreak(),
              Paragraph("第2章 組織", h2),
              Paragraph("第5条 情報管理責任者は、年1回、情報資産の棚卸しを実施する。結果は第1条の目的に照らして評価する。", body),
              Paragraph("第3章 運用", h2),
              Paragraph("第8条 情報の持ち出しは、事前に承認を得なければならない。", body)]
    SimpleDocTemplate(str(path), pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm).build(story)


def make_scan_image(pdf_path: Path, png_path: Path):
    import pypdfium2 as pdfium
    page = pdfium.PdfDocument(str(pdf_path))[0]
    page.render(scale=200 / 72).to_pil().convert("L").save(png_path)


def make_docx_table(path: Path):
    d = Document()
    d.add_heading("項目定義書(ダミー)", level=1)
    d.add_paragraph("顧客テーブルの項目定義を示す。")
    t = d.add_table(rows=4, cols=4)
    t.style = "Table Grid"
    hdr = ["項目名", "型", "必須", "備考"]
    for i, h in enumerate(hdr):
        t.cell(0, i).text = h
    rows = [["顧客ID", "文字列", "○", "主キー"], ["氏名", "文字列", "○", ""], ["登録日", "日付", "", "YYYY-MM-DD"]]
    for r, row in enumerate(rows, start=1):
        for c, v in enumerate(row):
            t.cell(r, c).text = v
    t.cell(2, 3).merge(t.cell(3, 3)).text = "結合セルのメモ"  # 結合セル
    d.save(path)


def make_docx_req(path: Path):
    d = Document()
    d.add_heading("要件定義書(ダミー)", level=1)
    d.add_heading("1. 目的", level=2)
    d.add_paragraph("文書を、AIが使える形に変換する前処理を提供する。")
    d.add_heading("2. 機能要件", level=2)
    for s in ["REQ-001 文書の取り込み", "REQ-002 構造の抽出(詳細は 3.1 を参照)", "REQ-003 出力形式の選択"]:
        d.add_paragraph(s, style="List Bullet")
    d.add_heading("3. 非機能要件", level=2)
    d.add_heading("3.1 性能", level=3)
    d.add_paragraph("1ファイルあたりの処理は、5分以内に完了すること。")
    d.save(path)


def main():
    if len(sys.argv) < 2:
        sys.exit("使い方: python tools/make_dummy_samples.py <出力フォルダ>")
    root = Path(sys.argv[1])
    (root / "T2").mkdir(parents=True, exist_ok=True)
    (root / "T3").mkdir(parents=True, exist_ok=True)
    pdf = root / "T2" / "D01_規程.pdf"
    make_pdf(pdf)
    make_scan_image(pdf, root / "T2" / "D02_規程_スキャン.png")
    make_docx_req(root / "T2" / "D04_要件.docx")
    make_docx_table(root / "T3" / "D03_項目定義.docx")
    for p in sorted(root.rglob("*")):
        if p.is_file():
            print(" ", p.relative_to(root), f"{p.stat().st_size // 1024}KB")


if __name__ == "__main__":
    main()
