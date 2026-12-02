#!/usr/bin/env python3
"""OSS(Docling / NDLOCR-Lite)の計測ハーネス。

samples/ 配下のファイルを、常駐プロセスのつもりで(モデルは1回だけ読み込み)順に処理し、
結果(Markdown / テキスト / JSON)と計測値(時間・件数・メモリ)の一覧(summary.csv)を保存する。
サーバやWebアプリに載せたときの性能の目安をとるのが目的。

  Docling      ライブラリを直接呼ぶ(公式のAPI)。DOCX・PPTX・XLSX・PDF・画像。日本語OCRは RapidOCR(iso:ja)
  NDLOCR-Lite  公式のPython APIがないため、リポジトリ内の関数(_run_ocr_on_image_array など。非公開名)を
               直接呼ぶ。**版を固定すること**。PDF・画像のみ。

オフライン(社内端末)で使う場合:
  Docling      事前に `docling-tools models download` でモデルを取得し、--artifacts-path で指定する
               (RapidOCR のモデルは、初回実行時に別経路で取得される。持ち込み手順は 12・14 を参照)
  NDLOCR-Lite  リポジトリを取得して、--ndl-src にその src フォルダを指定する(モデルは同梱。ダウンロード不要)
               pypdfium2 は 4.30.0 に固定する(最新版はAPIが違い、PDFが処理できない)

使い方:
  python measure/run_oss.py --samples measure/samples --engines docling --out measure/results_oss
  python measure/run_oss.py --samples measure/samples --engines ndlocr --ndl-src <ndlocr-lite>/src
"""
import argparse
import csv
import datetime as dt
import json
import os
import sys
import time
import types
from pathlib import Path

DOCLING_EXTS = {".pdf", ".docx", ".pptx", ".xlsx", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".html", ".md", ".csv"}
NDL_EXTS = {".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}
FIELDS = ["sample_id", "type", "file", "engine", "status", "elapsed_sec", "pages", "tables", "texts", "chars",
          "rss_mb", "error", "out_path"]

try:
    import psutil
    _proc = psutil.Process()
except Exception:  # psutil が無くても動く(メモリは空欄)
    _proc = None


def rss_mb():
    return round(_proc.memory_info().rss / 1024 / 1024) if _proc else ""


class DoclingEngine:
    name, exts = "docling", DOCLING_EXTS

    def __init__(self, ocr_lang: str, artifacts_path: str | None):
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import PdfPipelineOptions, RapidOcrOptions
        from docling.document_converter import DocumentConverter, PdfFormatOption

        opts = PdfPipelineOptions()
        opts.do_ocr = True
        opts.do_table_structure = True
        opts.ocr_options = RapidOcrOptions(lang=[ocr_lang])
        if artifacts_path:
            opts.artifacts_path = artifacts_path
        self.conv = DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=opts),
                                                      InputFormat.IMAGE: PdfFormatOption(pipeline_options=opts)})

    def run(self, path: Path, stem: Path) -> dict:
        doc = self.conv.convert(str(path)).document
        md = doc.export_to_markdown()
        out = Path(str(stem) + ".md")
        out.write_text(md, encoding="utf-8")
        Path(str(stem) + ".json").write_text(json.dumps(doc.export_to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return dict(pages=len(doc.pages), tables=len(doc.tables), texts=len(doc.texts), chars=len(md), out_path=str(out))


class NdlEngine:
    name, exts = "ndlocr", NDL_EXTS

    def __init__(self, src: str, dpi: float):
        src_p = Path(src).resolve()
        if not (src_p / "ocr.py").is_file():
            sys.exit(f"--ndl-src が正しくありません(ocr.py がありません): {src_p}")
        os.chdir(src_p)  # NDLOCR-Lite は相対パスでモデルを探す
        sys.path.insert(0, str(src_p))
        import ocr as nd
        self.nd, self.dpi, self.src = nd, dpi, src_p
        m = src_p / "model"
        a = types.SimpleNamespace(
            det_weights=str(m / "deim-s-1024x1024-261124.onnx"), det_classes=str(src_p / "config" / "ndl.yaml"),
            det_score_threshold=0.2, det_conf_threshold=0.25, det_iou_threshold=0.2, det_overlap_threshold=0.9,
            rec_weights=str(m / "parseq-ndl-24x768-100-tiny-153epoch-261124.onnx"),
            rec_weights30=str(m / "parseq-ndl-24x256-30-tiny-499epoch-261124.onnx"),
            rec_weights50=str(m / "parseq-ndl-24x384-50-tiny-278epoch-261124.onnx"),
            rec_classes=str(src_p / "config" / "NDLmoji.yaml"), device="cpu", enable_tcy=False)
        self.det = nd.get_detector(a)
        self.r100 = nd.get_recognizer(args=a)
        self.r30 = nd.get_recognizer(args=a, weights_path=a.rec_weights30)
        self.r50 = nd.get_recognizer(args=a, weights_path=a.rec_weights50)

    def run(self, path: Path, stem: Path) -> dict:
        import numpy as np
        from PIL import Image

        if path.suffix.lower() == ".pdf":
            import pypdfium2 as pdfium
            pdf = pdfium.PdfDocument(str(path))
            imgs = [np.array(pdf[i].render(scale=self.dpi / 72).to_pil().convert("RGB")) for i in range(len(pdf))]
        else:
            imgs = [np.array(Image.open(path).convert("RGB"))]
        texts, pages, nlines = [], [], 0
        for i, img in enumerate(imgs, 1):
            r = self.nd._run_ocr_on_image_array(self.det, self.r30, self.r50, self.r100,
                                                f"{path.name}#{i}", img, str(stem.parent), False)
            texts.append(r["text"])
            nlines += r["line_count"]
            pages.append({"page": i, "line_count": r["line_count"], "lines": r["json_lines"], "xml": r["page_xml"]})
        txt = "\n".join(texts)
        out = Path(str(stem) + ".txt")
        out.write_text(txt, encoding="utf-8")
        Path(str(stem) + ".json").write_text(json.dumps(pages, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        return dict(pages=len(imgs), tables="", texts=nlines, chars=len(txt), out_path=str(out))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--samples", default="measure/samples")
    ap.add_argument("--engines", default="docling", help="docling,ndlocr(カンマ区切り)")
    ap.add_argument("--out", default="measure/results_oss")
    ap.add_argument("--only", default="", help="このテキストを含むファイル名だけを対象にする")
    ap.add_argument("--ndl-src", default="", help="NDLOCR-Lite の src フォルダ(ocr.py がある場所)")
    ap.add_argument("--ndl-dpi", type=float, default=150.0, help="PDFを画像化するときのdpi")
    ap.add_argument("--ocr-lang", default="iso:ja", help="Docling の日本語OCR設定(RapidOCR)")
    ap.add_argument("--artifacts-path", default="", help="Docling のモデルを事前取得した場所(オフライン用)")
    args = ap.parse_args()

    samples = Path(args.samples).resolve()
    out_root = Path(args.out).resolve()  # chdir の前に絶対パス化
    if not samples.is_dir():
        sys.exit(f"サンプルのフォルダがありません: {samples}")
    run_dir = out_root / dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    run_dir.mkdir(parents=True)
    files = [p for p in sorted(samples.rglob("*")) if p.is_file() and args.only in p.name
             and not p.name.lower().startswith("readme")]  # README は説明文でありサンプルではない

    engines = []
    t0 = time.time()
    for name in [e.strip() for e in args.engines.split(",") if e.strip()]:
        if name == "docling":
            engines.append(DoclingEngine(args.ocr_lang, args.artifacts_path or None))
        elif name == "ndlocr":
            if not args.ndl_src:
                sys.exit("ndlocr には --ndl-src が必要です。")
            engines.append(NdlEngine(args.ndl_src, args.ndl_dpi))
        else:
            sys.exit(f"未対応のエンジン: {name}")
    print(f"モデル読み込み: {time.time() - t0:.1f}s  RSS={rss_mb()}MB  保存先: {run_dir}")

    (run_dir / "meta.json").write_text(json.dumps({
        "started_at": dt.datetime.now().isoformat(timespec="seconds"), "engines": [e.name for e in engines],
        "python": sys.version.split()[0], "files": len(files)}, ensure_ascii=False, indent=2), encoding="utf-8")

    with (run_dir / "summary.csv").open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        w.writeheader()
        for eng in engines:
            (run_dir / eng.name).mkdir()
            for p in files:
                if p.suffix.lower() not in eng.exts:
                    continue
                rel = p.relative_to(samples)
                row = {"sample_id": rel.stem, "type": rel.parts[0] if len(rel.parts) > 1 else "-",
                       "file": p.name, "engine": eng.name}
                t = time.time()
                try:
                    row.update(eng.run(p, run_dir / eng.name / rel.stem))
                    row["status"] = "ok"
                except Exception as e:  # 1件の失敗で止めない
                    row.update(status="error", error=f"{type(e).__name__}: {str(e)[:300]}")
                row["elapsed_sec"] = round(time.time() - t, 2)
                row["rss_mb"] = rss_mb()
                w.writerow(row)
                fh.flush()
                print(f"  [{row['status']:5}] {eng.name:8} {rel}  {row['elapsed_sec']}s  pages={row.get('pages', '')}")
    print(f"\n完了: {run_dir / 'summary.csv'}")


if __name__ == "__main__":
    main()
