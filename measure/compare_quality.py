#!/usr/bin/env python3
"""文字認識の精度を、正解(デジタルPDFのテキスト層)と比べる。

指標(NFKC正規化のうえ、空白・Markdown記号・表罫線を除いて比較):
  順序込みの類似度  レーベンシュタイン類似度(読み順・表のセル順の違いにも影響される)
  文字の再現率      正解の文字のうち、出力に含まれていた割合(順序によらない)
  文字の適合率      出力の文字のうち、正解にあった割合(順序によらない)

使い方:
  python measure/compare_quality.py --gt-pdf bench/clean/digital.pdf \\
      --hyp "Docling=out/docling/scan.md" --hyp "NDLOCR=out/ndlocr/scan.txt"
必要: pip install rapidfuzz pypdfium2==4.30.0
注意: 正解は、ダミー文書のテキスト層(完全な正解)。実文書では、正解を別途用意する。
"""
import argparse
import re
import unicodedata
from collections import Counter
from pathlib import Path

import pypdfium2 as pdfium
from rapidfuzz.distance import Levenshtein


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s)
    return re.sub(r"[\s|#*\-_:`>]+", "", s)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--gt-pdf", required=True, help="正解にするデジタルPDF(テキスト層あり)")
    ap.add_argument("--hyp", action="append", default=[], help='"名前=結果ファイル"(複数指定可。UTF-8のテキスト/Markdown)')
    args = ap.parse_args()

    pdf = pdfium.PdfDocument(args.gt_pdf)
    gt = norm("".join(pdf[i].get_textpage().get_text_range() for i in range(len(pdf))))
    print(f"正解: {len(gt)}文字({len(pdf)}ページ)\n")
    print("| 方式 | 文字数 | 順序込みの類似度 | 文字の再現率 | 文字の適合率 |")
    print("|---|---:|---:|---:|---:|")
    cg = Counter(gt)
    for item in args.hyp:
        name, _, path = item.partition("=")
        p = Path(path)
        if not p.is_file():
            print(f"| {name} | (結果なし) | | | |")
            continue
        hyp = norm(p.read_text(encoding="utf-8"))
        inter = sum((cg & Counter(hyp)).values())
        sim = Levenshtein.normalized_similarity(gt, hyp)
        print(f"| {name} | {len(hyp)} | {sim:.3f} | {inter / len(gt):.3f} | {inter / max(len(hyp), 1):.3f} |")


if __name__ == "__main__":
    main()
