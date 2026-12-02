#!/usr/bin/env python3
"""summary.csv から、09_実測記録シート.md に貼る Markdown 表を出力する。

使い方:  python measure/to_md.py results/<日時>/summary.csv

出力するもの:
  1. 2.5 CUの利用量と待ち時間(自動で埋まる列のみ)
  2. 2. 結果表の下書き(L0〜L3 と所見の欄は空。人が埋める)
  3. 失敗一覧(status=error)
"""
import csv
import json
import sys
from pathlib import Path

USAGE_KEYS = [
    "documentPagesMinimal", "documentPagesBasic", "documentPagesStandard",
    "contextualizationTokens",
]


def usage_cell(u: dict, key: str) -> str:
    return str(u.get(key, "")) if isinstance(u, dict) else ""


def model_tokens(u: dict) -> str:
    """tokens の中身(モデルごと)を、そのまま短い文字列にする。構造が未確認のため素通し。"""
    if not isinstance(u, dict) or "tokens" not in u:
        return ""
    return json.dumps(u["tokens"], ensure_ascii=False)


def main():
    if len(sys.argv) < 2:
        sys.exit("使い方: python measure/to_md.py results/<日時>/summary.csv")
    rows = list(csv.DictReader(Path(sys.argv[1]).open(encoding="utf-8-sig")))

    print("### 2.5 CUの利用量と待ち時間(自動出力)\n")
    print("| サンプル | 候補 | ページ数 | 同期/非同期 | 待ち時間 | documentPagesMinimal | documentPagesBasic | "
          "documentPagesStandard | contextualizationTokens | モデルのトークン | 概算コスト | 備考 |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        u = json.loads(r["usage_json"]) if r["usage_json"] else {}
        note = "" if r["status"] == "ok" else f"ERROR: {r['error']}"
        print(f"| {r['sample_id']} | {r['analyzer'].replace('prebuilt-', '')} | {r['pages']} | 非同期 | "
              f"{r['elapsed_sec']}s | {usage_cell(u, USAGE_KEYS[0])} | {usage_cell(u, USAGE_KEYS[1])} | "
              f"{usage_cell(u, USAGE_KEYS[2])} | {usage_cell(u, USAGE_KEYS[3])} | {model_tokens(u)} |  | {note} |")

    print("\n### 2. 結果表の下書き(L0〜L3 と所見は人が埋める)\n")
    print("| サンプル | 候補 | 設定(モデル・版) | 文字 | 構造 | 表 | 図 | メタ | 参照 | 空間 | 追跡 | 処理時間 | コスト概算 | 失敗の種類 | 所見 |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        auto = f"表{r['tables']}・図{r['figures']}・段落{r['paragraphs']}・{r['markdown_chars']}字"
        print(f"| {r['sample_id']} | {r['analyzer'].replace('prebuilt-', '')} | {r['api_version']} |  |  |  |  |  |  |  |  | "
              f"{r['elapsed_sec']}s |  |  | 自動: {auto} |")

    errs = [r for r in rows if r["status"] != "ok"]
    print(f"\n### 失敗一覧({len(errs)} 件)\n")
    if errs:
        print("| # | サンプル | 候補 | 内容 |")
        print("|---|---|---|---|")
        for i, r in enumerate(errs, 1):
            print(f"| {i} | {r['sample_id']} | {r['analyzer']} | {r['error']} |")
    else:
        print("なし")


if __name__ == "__main__":
    # PowerShell のリダイレクト(>)は文字コードが崩れることがあるため、UTF-8 で summary.md に直接書き出す
    import contextlib
    import io

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        main()
    text = buf.getvalue()
    out = Path(sys.argv[1]).with_name("summary.md")
    out.write_text(text, encoding="utf-8")
    print(text)
    print(f"保存: {out}")
