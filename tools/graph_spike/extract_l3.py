#!/usr/bin/env python3
"""スパイク L3: build_graph.py の出力に、LLM(Azure OpenAI)で「義務・要件の中身」を足す。

- 対象ブロック: Clause / Requirement / Paragraph(本文のみを送る。文書全体は送らない)
- LLM が返す根拠の引用(quote)が、元ブロックの本文に**そのまま含まれるか**を機械で検証する。
  含まれなければ status=rejected(作り話の除外)。含まれれば status=unverified(人の確認待ち)。
- 追加するノード: Obligation(主体・行為・条件・例外)
- 追加するエッジ: HAS_OBLIGATION(Clause→Obligation)、ACTOR(Obligation→既存のTerm。名前一致のときのみ)
  すべて extraction_method="llm"。

接続: measure/.env の AZURE_OPENAI_ENDPOINT / AZURE_OPENAI_DEPLOYMENT_NAME / AZURE_OPENAI_API_KEY
      (API_KEY が空なら az login の認証)。キーは表示・保存しない。
使い方:
  python tools/graph_spike/extract_l3.py <X.graph.json> [--mock] [--env measure/.env] [--out 出力フォルダ]
※ 送るのはブロックの本文のみ。実文書で使う前に、送信してよい文書か確認すること。
"""
import argparse
import json
import os
import sys
from pathlib import Path

SYSTEM = (
    "あなたは規程・契約書・要件定義書の条文から、義務や要件を抜き出す抽出器です。"
    "本文に書かれていることだけを使い、推測で補わないでください。"
    "抜き出す対象: 〜しなければならない/〜してはならない/〜できる/〜すること/〜する(実施事項)/性能・制約などの要求。"
    "抜き出さないもの: (1) 他の条・章・表を参照するだけの文(例: 詳細は第3章を参照すること)、"
    "(2) 目的・定義(「〜をいう」「〜とは」で語の意味を定める文)・説明・見出しだけの文、(3) 評価や判断の基準を述べるだけで行為を求めない文。"
    "地位の承継・みなし規定(「〜とみなす」「〜の地位を承継する」)のように、誰かに行為を求めない文も抜き出しません。"
    "condition には「いつ・どんな場合に」だけを入れ、「〜により」「〜ところにより」のような方法・根拠の語句は入れず null にします。"
    "ただし、参照を含む文でも、その中に行為の義務があるならその義務は抜き出します。"
    "主体(actor)は本文に明記された語だけを使い、書かれていなければ null にします。"
    "必ず JSON のみで答えます。形式: "
    '{"obligations":[{"actor":"主体(本文の語のまま。なければ null)",'
    '"action":"すべきこと・してはならないこと(短く)",'
    '"modality":"must|must_not|may",'
    '"condition":"適用条件(なければ null)",'
    '"exception":"例外・ただし書き(なければ null)",'
    '"quote":"根拠にした本文の一部を、一字一句そのまま引用"}]}'
    "。該当が無ければ obligations は空配列。"
)


def use_os_trust_store():
    """社内ネットワークのTLS中継(自己署名の証明書チェーン)対策。
    OS(Windows)の証明書ストアを使う。検証を無効にはしない。truststore が無ければ何もしない。"""
    try:
        import truststore
        truststore.inject_into_ssl()
    except ImportError:
        pass


def load_env(path: Path):
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def make_client():
    from openai import AzureOpenAI
    endpoint = os.environ.get("AZURE_OPENAI_ENDPOINT", "")
    deployment = os.environ.get("AZURE_OPENAI_DEPLOYMENT_NAME", "")
    if not endpoint or not deployment:
        sys.exit("AZURE_OPENAI_ENDPOINT / AZURE_OPENAI_DEPLOYMENT_NAME が未設定です。")
    key = os.environ.get("AZURE_OPENAI_API_KEY", "").strip()
    api_version = os.environ.get("AZURE_OPENAI_API_VERSION", "2024-10-21")
    if key:
        client = AzureOpenAI(azure_endpoint=endpoint, api_key=key, api_version=api_version)
    else:
        from azure.identity import DefaultAzureCredential, get_bearer_token_provider
        tp = get_bearer_token_provider(DefaultAzureCredential(), "https://cognitiveservices.azure.com/.default")
        client = AzureOpenAI(azure_endpoint=endpoint, azure_ad_token_provider=tp, api_version=api_version)
    return client, deployment


def call_llm(client, deployment, text: str) -> dict:
    r = client.chat.completions.create(
        model=deployment, temperature=0,
        response_format={"type": "json_object"},
        messages=[{"role": "system", "content": SYSTEM}, {"role": "user", "content": text}],
    )
    return json.loads(r.choices[0].message.content)


def mock_llm(text: str) -> dict:
    """接続なしの動作確認用。本文の先頭を引用する固定の応答 + 作り話の引用を1件混ぜる。"""
    if "しなければならない" in text or "実施する" in text:
        return {"obligations": [
            {"actor": "情報管理責任者" if "情報管理責任者" in text else None, "action": "(mock)", "modality": "must",
             "condition": None, "exception": None, "quote": text[:12]},
            {"actor": None, "action": "(mock 作り話)", "modality": "must", "condition": None,
             "exception": None, "quote": "本文に存在しない引用"},
        ]}
    return {"obligations": []}


def run(graph: dict, extract):
    nodes, edges = graph["nodes"], graph["edges"]
    terms = {n["name"]: n["id"] for n in nodes if n["type"] == "Term"}
    stats = {"calls": 0, "unverified": 0, "rejected": 0}
    for n in [n for n in nodes if n["type"] in ("Clause", "Requirement", "Paragraph")]:
        text = n["text"]
        try:
            res = extract(text)
        except Exception as e:  # 1ブロックの失敗で全体を止めない
            n.setdefault("flags", []).append(f"l3_error:{type(e).__name__}")
            stats["errors"] = stats.get("errors", 0) + 1
            if stats["errors"] == 1:  # 失敗を黙らせない(全件失敗に気づけるようにする)
                print(f"  ! 抽出に失敗: {type(e).__name__}: {str(e)[:120]}", file=sys.stderr)
            continue
        stats["calls"] += 1
        for i, ob in enumerate(res.get("obligations", []), 1):
            quote = (ob.get("quote") or "").strip()
            ok = bool(quote) and quote in text
            status = "unverified" if ok else "rejected"
            stats[status] += 1
            oid = f"{n['id']}#ob{i}"
            nodes.append({"id": oid, "type": "Obligation", "actor": ob.get("actor"), "action": ob.get("action"),
                          "modality": ob.get("modality"), "condition": ob.get("condition"),
                          "exception": ob.get("exception"), "quote": quote,
                          "provenance": n.get("provenance")})
            edges.append({"source": n["id"], "target": oid, "type": "HAS_OBLIGATION", "extraction_method": "llm",
                          "verification_status": status, "evidence": {"block_id": n["id"], "quote": quote}})
            actor = ob.get("actor")
            if ok and actor in terms:  # 用語表にある語と一致するときだけ結ぶ(名寄せは簡易)
                edges.append({"source": oid, "target": terms[actor], "type": "ACTOR", "extraction_method": "llm",
                              "verification_status": "unverified", "evidence": {"block_id": n["id"], "quote": quote}})
    graph["l3"] = {"stats": stats, "note": "unverified=人の確認待ち / rejected=引用が本文に無く除外対象"}
    return stats


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("graph", type=Path)
    ap.add_argument("--mock", action="store_true")
    ap.add_argument("--env", type=Path, default=Path("measure/.env"))
    ap.add_argument("--out", type=Path, default=Path("tools/graph_spike/out"))
    a = ap.parse_args()
    graph = json.loads(a.graph.read_text(encoding="utf-8"))
    if a.mock:
        extract = mock_llm
    else:
        load_env(a.env)
        use_os_trust_store()
        client, dep = make_client()
        extract = lambda t: call_llm(client, dep, t)
    stats = run(graph, extract)
    a.out.mkdir(parents=True, exist_ok=True)
    out = a.out / a.graph.name.replace(".graph.json", ".l3.graph.json")
    out.write_text(json.dumps(graph, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{a.graph.name}: {stats}  → {out}")
    for e in graph["edges"]:
        if e["type"] in ("HAS_OBLIGATION", "ACTOR"):
            ob = next(n for n in graph["nodes"] if n["id"] in (e["target"], e["source"]) and n["type"] == "Obligation")
            print(f"  [{e['verification_status']:10}] {e['type']:14} {ob.get('actor')} / {ob.get('action')} / 「{(ob.get('quote') or '')[:20]}」")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
