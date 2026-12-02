#!/usr/bin/env python3
"""Content Understanding 計測ハーネス。

samples/ 配下のファイルを、指定したアナライザで順に解析し、
生の結果(JSON / Markdown)と、計測値(時間・件数・usage)の一覧(summary.csv)を保存する。

- 実サービスへの呼び出しは begin_analyze_binary を使う(README の例。実行は実測時に初めて確認される)。
- 認証: 環境変数 CONTENTUNDERSTANDING_KEY があればAPIキー、なければ Entra ID(DefaultAzureCredential)。
- エンドポイント: 環境変数 CONTENTUNDERSTANDING_ENDPOINT。**値はコード・出力・記録に残さない**。
- --mock を付けると、サービスに接続せずに、保存・集計の流れだけを確認できる。

使い方の詳細は 12_実測手順.md を参照。
"""
import argparse
import csv
import datetime as dt
import json
import os
import sys
import time
from pathlib import Path

# 解析対象にする拡張子(service-limits の入力形式に合わせる)
EXTS = {
    ".pdf", ".tif", ".tiff", ".jpg", ".jpeg", ".png", ".bmp", ".heif", ".heic",
    ".docx", ".xlsx", ".pptx", ".doc", ".xls", ".ppt", ".docm", ".xlsm", ".pptm",
    ".odt", ".ods", ".odp", ".epub", ".txt", ".html", ".md", ".rtf", ".xml",
    ".json", ".csv", ".tsv", ".eml", ".msg",
}

CSV_FIELDS = [
    "sample_id", "type", "file", "size_kb", "analyzer", "api_version", "status",
    "elapsed_sec", "pages", "tables", "figures", "paragraphs", "fields",
    "markdown_chars", "usage_json", "note", "error", "raw_path", "md_path",
]

# begin_analyze_binary の呼び出し方の候補(ソース上は string_encoding が必須の可能性があり、
# サンプルは渡していないため、通るものが見つかるまで順に試す)
CALL_VARIANTS = [
    {},
    {"string_encoding": "codePoint"},
    {"string_encoding": "codePoint", "content_type": "application/octet-stream"},
]
_working_variant = None


def resolve_analyzer(name: str) -> str:
    """'layout' → 'prebuilt-layout'、'receipt.hotel' → 'prebuilt-receipt.hotel'。
    'prebuilt-' で始まるものはそのまま。カスタムアナライザは '@' を付けて指定する(例: @my-analyzer)。"""
    name = name.strip()
    if name.startswith("@"):
        return name[1:]
    return name if name.startswith("prebuilt-") else f"prebuilt-{name}"


def find_key(obj, key):
    """入れ子の辞書・リストから、最初に見つかった key の値を返す(SDKの構造が未確認のため防御的に探す)。"""
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            r = find_key(v, key)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = find_key(v, key)
            if r is not None:
                return r
    return None


def count_all(obj, key):
    """入れ子の中の key(リストまたは辞書)の要素数を合計する。"""
    total = 0
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == key and isinstance(v, (list, dict)):
                total += len(v)
            else:
                total += count_all(v, key)
    elif isinstance(obj, list):
        for v in obj:
            total += count_all(v, key)
    return total


def extract_metrics(d: dict) -> dict:
    contents = d.get("contents") or (d.get("result") or {}).get("contents") or []
    md = "\n\n".join(c.get("markdown", "") for c in contents if isinstance(c, dict))
    usage = find_key(d, "usage")
    return {
        "markdown": md,
        "pages": count_all(contents, "pages"),
        "tables": count_all(contents, "tables"),
        "figures": count_all(contents, "figures"),
        "paragraphs": count_all(contents, "paragraphs"),
        "fields": count_all(contents, "fields"),
        "usage_json": json.dumps(usage, ensure_ascii=False) if usage else "",
    }


def mock_analyze(path: Path, analyzer: str) -> dict:
    time.sleep(0.2)
    return {
        "analyzerId": analyzer,
        "contents": [{
            "kind": "document",
            "markdown": f"# (mock) {path.name}\n\n本文のダミー。\n\n| a | b |\n|---|---|\n| 1 | 2 |\n",
            "pages": [{"pageNumber": 1}, {"pageNumber": 2}],
            "tables": [{}],
            "fields": {},
        }],
        "usage": {"documentPagesStandard": 2, "contextualizationTokens": 2000},
    }


def make_client(api_version: str):
    from azure.ai.contentunderstanding import ContentUnderstandingClient  # 遅延import(--mock では不要)

    endpoint = os.environ.get("CONTENTUNDERSTANDING_ENDPOINT")
    if not endpoint:
        sys.exit("環境変数 CONTENTUNDERSTANDING_ENDPOINT が未設定です。")
    key = os.environ.get("CONTENTUNDERSTANDING_KEY", "").strip()
    if key:
        from azure.core.credentials import AzureKeyCredential
        cred = AzureKeyCredential(key)
        print("認証: APIキー(テスト用)")
    else:
        from azure.identity import DefaultAzureCredential
        cred = DefaultAzureCredential()
        print("認証: Entra ID (DefaultAzureCredential)")
    return ContentUnderstandingClient(endpoint=endpoint, credential=cred, api_version=api_version)


def real_analyze(client, path: Path, analyzer: str, poll_interval: float = 2, delete_after: bool = False):
    """戻り値: (SDKの結果の辞書, 最終応答の生JSON or None, メモ)。

    - poller.result() は AnalysisResult だけを返し、usage を含まない。そのため cls で最終応答の生JSONも捕まえる。
    - SDKの既定ポーリング間隔は30秒で、待ち時間の計測が粗くなる。ここでは poll_interval(秒)で上書きする。
    """
    global _working_variant
    data = path.read_bytes()
    captured = {}

    def _cls(pipeline_response, deserialized, response_headers):
        try:
            captured["raw"] = pipeline_response.http_response.json()
        except Exception:
            pass
        return deserialized

    notes = []
    variants = [_working_variant] if _working_variant is not None else CALL_VARIANTS
    poller, last_err = None, None
    for extra in variants:
        try:
            poller = client.begin_analyze_binary(
                analyzer_id=analyzer, binary_input=data, polling_interval=poll_interval, cls=_cls, **extra
            )
            if _working_variant is None:
                _working_variant = extra
                print(f"  (begin_analyze_binary は追加引数 {extra or 'なし'} で呼べました)")
            break
        except TypeError as e:  # 引数が合わない場合のみ次の候補へ
            last_err = e
    if poller is None:
        raise last_err
    result = poller.result()
    d = result.as_dict()
    raw = captured.get("raw")
    if raw is None:
        notes.append("生JSON取得できず(usageなし)")
    elif "usage" not in raw:
        notes.append("最終応答にusageなし")
    if delete_after:
        try:
            client.delete_result(operation_id=poller.operation_id)
            notes.append("結果を削除")
        except Exception as e:
            notes.append(f"削除失敗: {type(e).__name__}")
    return d, raw, "; ".join(notes)


def do_check():
    """SDKの版と、呼び出しの引数(シグネチャ)を表示する。接続は不要。実測の最初に実行する。"""
    import inspect
    from importlib.metadata import version
    from azure.ai.contentunderstanding import ContentUnderstandingClient as C

    print("azure-ai-contentunderstanding:", version("azure-ai-contentunderstanding"))
    for name in ("begin_analyze_binary", "begin_analyze", "delete_result"):
        fn = getattr(C, name, None)
        print(f"- {name}{inspect.signature(fn) if fn else ' : 存在しない'}")


def collect_samples(root: Path):
    files = [p for p in sorted(root.rglob("*")) if p.is_file() and p.suffix.lower() in EXTS
             and not p.name.lower().startswith("readme")]  # README は説明文でありサンプルではない
    for p in files:
        rel = p.relative_to(root)
        # samples/T2/xxx.pdf → type = T2。直下に置いた場合は "-"
        typ = rel.parts[0] if len(rel.parts) > 1 else "-"
        yield p, rel.stem, typ


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--samples", default="samples", help="サンプルのフォルダ(直下のサブフォルダ名を型として記録する)")
    ap.add_argument("--analyzers", default="layout,documentSearch", help="カンマ区切り。例: layout,documentSearch,invoice")
    ap.add_argument("--api-version", default="2025-11-01", help="既定はGA。プレビュー機能を試すときだけ変える")
    ap.add_argument("--out", default="results", help="結果の保存先")
    ap.add_argument("--only", default="", help="このテキストを含むファイル名だけを対象にする")
    ap.add_argument("--mock", action="store_true", help="サービスに接続せず、保存・集計の流れだけを確認する")
    ap.add_argument("--check", action="store_true", help="SDKの版と引数(シグネチャ)を表示して終了する(接続不要)")
    ap.add_argument("--poll-interval", type=float, default=2, help="結果を確認する間隔(秒)。SDKの既定は30秒")
    ap.add_argument("--delete-after", action="store_true", help="保存後にサービス側の結果を削除する")
    args = ap.parse_args()

    if args.check:
        do_check()
        return

    root = Path(args.samples)
    if not root.is_dir():
        sys.exit(f"サンプルのフォルダがありません: {root}")
    analyzers = [resolve_analyzer(a) for a in args.analyzers.split(",") if a.strip()]
    samples = [s for s in collect_samples(root) if args.only in s[0].name]
    if not samples:
        sys.exit("対象ファイルがありません。")

    run_dir = Path(args.out) / dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    (run_dir / "raw").mkdir(parents=True)
    (run_dir / "md").mkdir()

    try:
        from importlib.metadata import version
        sdk = version("azure-ai-contentunderstanding")
    except Exception:
        sdk = "(未インストール)"
    meta = {
        "started_at": dt.datetime.now().isoformat(timespec="seconds"),
        "api_version": args.api_version,
        "analyzers": analyzers,
        "sdk_version": sdk,
        "python": sys.version.split()[0],
        "mock": args.mock,
        "files": len(samples),
    }
    (run_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    client = None if args.mock else make_client(args.api_version)
    print(f"保存先: {run_dir}  /  対象: {len(samples)} ファイル × {len(analyzers)} アナライザ"
          f"{'  [MOCK]' if args.mock else ''}")

    csv_path = run_dir / "summary.csv"
    with csv_path.open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=CSV_FIELDS)
        w.writeheader()
        for path, sid, typ in samples:
            for az in analyzers:
                row = {
                    "sample_id": sid, "type": typ, "file": path.name,
                    "size_kb": round(path.stat().st_size / 1024, 1),
                    "analyzer": az, "api_version": args.api_version,
                }
                tag = f"{sid}__{az}"
                t0 = time.perf_counter()
                try:
                    if args.mock:
                        d, raw, note = mock_analyze(path, az), None, ""
                    else:
                        d, raw, note = real_analyze(client, path, az, args.poll_interval, args.delete_after)
                    row["elapsed_sec"] = round(time.perf_counter() - t0, 2)
                    primary = raw if raw else d  # 生JSONがあれば優先(usage を含む可能性があるため)
                    m = extract_metrics(primary)
                    raw_p = run_dir / "raw" / f"{tag}.json"
                    md_p = run_dir / "md" / f"{tag}.md"
                    raw_p.write_text(json.dumps(primary, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
                    if raw:  # SDKの辞書も残しておく(構造の確認用)
                        (run_dir / "raw" / f"{tag}.sdk.json").write_text(
                            json.dumps(d, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
                    row["note"] = note
                    md_p.write_text(m["markdown"], encoding="utf-8")
                    row.update({
                        "status": "ok", "pages": m["pages"], "tables": m["tables"],
                        "figures": m["figures"], "paragraphs": m["paragraphs"], "fields": m["fields"],
                        "markdown_chars": len(m["markdown"]), "usage_json": m["usage_json"],
                        "raw_path": str(raw_p), "md_path": str(md_p),
                    })
                except Exception as e:  # 1件の失敗で全体を止めない
                    row["elapsed_sec"] = round(time.perf_counter() - t0, 2)
                    row.update({"status": "error", "error": f"{type(e).__name__}: {str(e)[:300]}"})
                w.writerow(row)
                fh.flush()
                print(f"  [{row['status']:5}] {tag}  {row['elapsed_sec']}s")

    print(f"\n完了: {csv_path}")
    print("次: python measure/to_md.py", csv_path, " → 09 に貼る表を出力")


if __name__ == "__main__":
    main()
