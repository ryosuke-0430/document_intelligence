#!/usr/bin/env python3
"""RAG前処理の評価: 同じ文書を、分け方(チャンク戦略)だけ変えて埋め込み検索し、検索精度を比べる。

戦略:
  fixed        Markdown を400字(重なり80字)で機械的に分ける
  heading      Markdown の見出し(#)で分ける(CU標準の分け方)。1200字を超えたら分割
  graph_plain  グラフの条・項単位。本文のみ
  graph_crumb  + 階層の見出し(文書名 > 章 > 節 > 条)
  graph_full   + 用語の定義文 + 参照先の条の冒頭
質問: 対象文書の各条から、LLM(Azure OpenAI)が「条文の言い回しを使わない」質問を作る(キャッシュ。人が見直せる)。
  単一条の質問と、参照先の条とあわせて答える質問(複数条)の2種類。
正解: 質問のもとの条(複数条の質問は2条)の、本文(Markdown)上の範囲。チャンクが範囲と30字以上重なれば命中。
指標: 単一条 Recall@1/3/5、MRR。複数条は、上位5件に両方の条が入った割合。
妨害文書: 対象以外の文書のチャンクも同じ戦略で混ぜる(検索の難しさを上げる)。
使い方: python tools/eval/rag_eval.py --target <graph.json> --distract <graph.json>... --env measure/.env
"""
import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "graph_spike"))
import build_graph as bg  # noqa: E402
import extract_l3 as l3  # noqa: E402
import make_chunks as mk  # noqa: E402

RAW = list(Path("measure/results").glob("*/raw"))
EMB_MODEL = "text-embedding-3-large"


def raw_json(doc_id):
    for d in sorted(RAW, reverse=True):
        p = d / f"{doc_id}.json"
        if p.exists():
            return p
    md = Path("measure/samples_local/eval5/md") / f"{doc_id}.md"
    if md.exists():
        return md  # e-Govの法令JSONから作った疑似Markdown(妨害文書用)
    raise SystemExit(f"CUの生JSONが見つかりません: {doc_id}")


# ---------- チャンク戦略 ----------
def fixed_chunks(doc_id, md, size=400, overlap=80):
    out, i = [], 0
    while i < len(md):
        out.append({"doc_id": doc_id, "text": md[i:i + size], "embed_text": md[i:i + size],
                    "span": {"start": i, "end": min(i + size, len(md))}})
        i += size - overlap
    return out


def heading_chunks(doc_id, md, max_chars=1200):
    bounds = [m.start() for m in re.finditer(r"(?m)^#{1,6} ", md)] or [0]
    if bounds[0] != 0:
        bounds = [0] + bounds
    bounds.append(len(md))
    out = []
    for a, b in zip(bounds, bounds[1:]):
        seg = md[a:b]
        for k in range(0, len(seg), max_chars):
            out.append({"doc_id": doc_id, "text": seg[k:k + max_chars], "embed_text": seg[k:k + max_chars],
                        "span": {"start": a + k, "end": a + min(k + max_chars, len(seg))}})
    return [c for c in out if c["text"].strip()]


def graph_chunks(graph, title, level):
    res = mk.build(graph, title, with_terms=(level == "full"), with_refs=(level == "full"))
    node2chunk = {}
    for c in res["chunks"]:
        for nid in c["node_ids"]:
            node2chunk.setdefault(nid, c["id"])
    refs = {}
    for e in graph["edges"]:
        if e["type"] == "REFERS_TO" and e.get("verification_status") == "resolved" and e["target"]:
            refs.setdefault(node2chunk.get(e["source"]), set()).add(node2chunk.get(e["target"]))
    out = []
    for c in res["chunks"]:
        et = c["text"] if level == "plain" else c["embed_text"]
        out.append({"doc_id": graph["doc_id"], "cid": c["id"], "text": c["text"], "embed_text": et, "span": c["span"],
                    "refs": sorted(x for x in refs.get(c["id"], set()) if x and x != c["id"])})
    return [c for c in out if c["span"]]


# ---------- 埋め込み ----------
class Embedder:
    def __init__(self, client, cache_path):
        self.client, self.path = client, cache_path
        self.cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}

    def get(self, texts):
        keys = [hashlib.sha1(t.encode("utf-8")).hexdigest() for t in texts]
        todo = list({k: t for k, t in zip(keys, texts) if k not in self.cache}.items())
        for i in range(0, len(todo), 64):
            batch = todo[i:i + 64]
            r = self.client.embeddings.create(model=EMB_MODEL, input=[t[:8000] for _, t in batch])
            for (k, _), d in zip(batch, r.data):
                self.cache[k] = d.embedding
        if todo:
            self.path.write_text(json.dumps(self.cache), encoding="utf-8")
        return np.array([self.cache[k] for k in keys], dtype=np.float32)


# ---------- 質問の生成 ----------
Q_SYSTEM = (
    "あなたは法令・規程を読む一般の利用者です。与えられた条文を読み、その条文を根拠に答えられる質問を2つ作ります。"
    "条文の言い回しや語句をそのまま使わず、日常の言葉で言い換えてください。条番号は含めないでください。"
    '必ず JSON のみ。形式: {"questions":["質問1","質問2"]}'
)
Q_SYSTEM_MULTI = (
    "あなたは法令・規程を読む一般の利用者です。与えられた2つの条文の両方を読まないと答えられない質問を1つ作ります。"
    "条文の言い回しをそのまま使わず、日常の言葉で言い換えてください。条番号は含めないでください。"
    '必ず JSON のみ。形式: {"questions":["質問"]}'
)


def make_questions(client, dep, target, path):
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    nodes = {n["id"]: n for n in target["nodes"]}
    children, parent = {}, {}
    for e in target["edges"]:
        if e["type"] == "CONTAINS":
            children.setdefault(e["source"], []).append(e["target"])
            parent[e["target"]] = e["source"]
    for k in children:
        children[k].sort(key=lambda i: nodes[i].get("order", 0))

    def members(cid):
        out, stack = [], [cid]
        while stack:
            x = stack.pop(0)
            out.append(x)
            stack = children.get(x, []) + stack
        return out

    def text_of(cid):
        return "\n".join(nodes[i]["text"] for i in members(cid))

    def span(cid):
        sps = [nodes[i]["provenance"]["span"] for i in members(cid) if nodes[i]["provenance"]["span"]["start"] is not None]
        return {"start": min(s["start"] for s in sps), "end": max(s["end"] for s in sps)}

    def clause_of(nid):
        x = nid
        while x:
            if nodes[x]["type"] == "Clause":
                return nodes[x]
            x = parent.get(x)
        return None

    def ask(system, text):
        r = client.chat.completions.create(model=dep, temperature=0.3, response_format={"type": "json_object"},
                                           messages=[{"role": "system", "content": system}, {"role": "user", "content": text}])
        return json.loads(r.choices[0].message.content)["questions"]

    qs = []
    for c in sorted((n for n in target["nodes"] if n["type"] == "Clause"), key=lambda n: n["order"]):
        for q in ask(Q_SYSTEM, text_of(c["id"])):
            qs.append({"q": q, "kind": "single", "clauses": [c["number"]], "spans": [span(c["id"])]})
    seen = set()
    for e in target["edges"]:
        if e["type"] == "REFERS_TO" and e["verification_status"] == "resolved" and e["target"]:
            s = clause_of(e["source"])
            t = nodes[e["target"]]
            if s and t["type"] == "Clause" and s["id"] != t["id"] and (s["id"], t["id"]) not in seen:
                seen.add((s["id"], t["id"]))
                text = f"【条文A】\n{text_of(s['id'])}\n\n【条文B】\n{text_of(t['id'])}"
                for q in ask(Q_SYSTEM_MULTI, text):
                    qs.append({"q": q, "kind": "multi", "clauses": [s["number"], t["number"]],
                               "spans": [span(s["id"]), span(t["id"])]})
    path.write_text(json.dumps(qs, ensure_ascii=False, indent=2), encoding="utf-8")
    return qs


Q_SYSTEM_PARA = (
    "あなたは法令を読む一般の利用者です。条の見出し(主題)は知っているが、細部は知らない人として、"
    "与えられた『項』の内容だけを根拠に答えられる短い質問を1つ作ります。"
    "条文の言い回しはそのまま使わず日常の言葉にし、「その」「前の項の場合」のような指示語や省略があってよい。条番号は含めないでください。"
    '必ず JSON のみ。形式: {"questions":["質問"]}'
)


Q_SYSTEM_HIDDEN = (
    "あなたは法令を読む一般の利用者です。【条文A】の話題について質問しますが、答えの中身は【条文B】にある、という質問を1つ作ります。"
    "質問には条文Aの主題・語句は使ってよいが、条文Bにしか出ない語句(具体的な要件・数字・用語)は使わないでください。"
    "条文の言い回しはそのまま使わず日常の言葉にしてください。条番号は含めないでください。"
    '必ず JSON のみ。形式: {"questions":["質問"]}'
)


def make_hard_questions(client, dep, target, path, hidden=False):
    """(a) 項を狙った質問(指示語・省略を含む) (b) 離れた条を参照する複数条の質問(条番号の差が2以上)。"""
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    nodes = {n["id"]: n for n in target["nodes"]}
    children, parent = {}, {}
    for e in target["edges"]:
        if e["type"] == "CONTAINS":
            children.setdefault(e["source"], []).append(e["target"])
            parent[e["target"]] = e["source"]
    for k in children:
        children[k].sort(key=lambda i: nodes[i].get("order", 0))

    def members(cid):
        out, stack = [], [cid]
        while stack:
            x = stack.pop(0)
            out.append(x)
            stack = children.get(x, []) + stack
        return out

    def text_of(cid):
        return "\n".join(nodes[i]["text"] for i in members(cid))

    def span(cid):
        sps = [nodes[i]["provenance"]["span"] for i in members(cid) if nodes[i]["provenance"]["span"]["start"] is not None]
        return {"start": min(s["start"] for s in sps), "end": max(s["end"] for s in sps)}

    def clause_of(nid):
        x = nid
        while x:
            if nodes[x]["type"] == "Clause":
                return nodes[x]
            x = parent.get(x)
        return None

    def ask(system, text):
        r = client.chat.completions.create(model=dep, temperature=0.3, response_format={"type": "json_object"},
                                           messages=[{"role": "system", "content": system}, {"role": "user", "content": text}])
        return json.loads(r.choices[0].message.content)["questions"]

    qs = []
    for c in sorted((n for n in target["nodes"] if n["type"] == "Clause" and not hidden), key=lambda n: n["order"]):
        paras = [x for x in children.get(c["id"], []) if nodes[x]["type"] == "Para"]
        for pid in paras[:2]:
            t = f"条の見出し: {c.get('caption') or ''}\n項の本文:\n{text_of(pid)}"
            for q in ask(Q_SYSTEM_PARA, t):
                qs.append({"q": q, "kind": "para", "clauses": [c["number"]], "spans": [span(pid)]})
    seen = set()
    for e in target["edges"]:
        if e["type"] == "REFERS_TO" and e["verification_status"] == "resolved" and e["target"]:
            s_, t_ = clause_of(e["source"]), nodes[e["target"]]
            if not s_ or t_["type"] != "Clause" or s_["id"] == t_["id"] or (s_["id"], t_["id"]) in seen:
                continue
            if abs(int(s_["number"].split("_")[0]) - int(t_["number"].split("_")[0])) < 2:
                continue
            seen.add((s_["id"], t_["id"]))
            text = f"【条文A】\n{text_of(s_['id'])}\n\n【条文B】\n{text_of(t_['id'])}"
            if hidden:
                # 条文Aの話題で聞くが、答えの中身は条文B(Aが参照する条)にある質問。正解はBのみ
                for q in ask(Q_SYSTEM_HIDDEN, text):
                    qs.append({"q": q, "kind": "hidden", "clauses": [t_["number"]], "from": s_["number"], "spans": [span(t_["id"])]})
                continue
            for q in ask(Q_SYSTEM_MULTI, text):
                qs.append({"q": q, "kind": "distant", "clauses": [s_["number"], t_["number"]],
                           "spans": [span(s_["id"]), span(t_["id"])]})
    path.write_text(json.dumps(qs, ensure_ascii=False, indent=2), encoding="utf-8")
    return qs


# ---------- 評価 ----------
def hit(chunk, span, doc_id, min_overlap=30):
    if chunk["doc_id"] != doc_id or not chunk.get("span"):
        return False
    return min(chunk["span"]["end"], span["end"]) - max(chunk["span"]["start"], span["start"]) >= min_overlap


def expand(order, corpus, by_cid, k=5, base=3):
    """上位 base 件 + それらが参照する条のチャンク(最大 k-base 件、参照元の順位が高い順)。足りなければ順位の続きで埋める。"""
    top = [corpus[i] for i in order[:base]]
    out = list(top)
    ids = {id(c) for c in out}
    for c in top:
        for rid in c.get("refs", []):
            r = by_cid.get((c["doc_id"], rid))
            if r is not None and id(r) not in ids and len(out) < k:
                out.append(r)
                ids.add(id(r))
    for i in order[base:]:
        if len(out) >= k:
            break
        if id(corpus[i]) not in ids:
            out.append(corpus[i])
            ids.add(id(corpus[i]))
    return out


def evaluate(emb, corpus, qs, target_id, qvecs, k=5, use_expand=False):
    cvecs = emb.get([c["embed_text"] for c in corpus])
    cvecs /= np.linalg.norm(cvecs, axis=1, keepdims=True) + 1e-9
    by_cid = {(c["doc_id"], c["cid"]): c for c in corpus if "cid" in c}
    res = {}
    for q, v in zip(qs, qvecs):
        order = np.argsort(-(cvecs @ v))
        top = expand(order, corpus, by_cid, k) if use_expand else [corpus[i] for i in order[:k]]
        if len(q["spans"]) == 1:
            rank = next((r for r, c in enumerate(top, 1) if hit(c, q["spans"][0], target_id)), None)
            s = res.setdefault(q["kind"], {"r1": 0, "r3": 0, "r5": 0, "mrr": 0.0, "n": 0})
            s["n"] += 1
            s["r1"] += rank == 1
            s["r3"] += bool(rank and rank <= 3)
            s["r5"] += bool(rank)
            s["mrr"] += 1 / rank if rank else 0
        else:
            got = [any(hit(c, sp, target_id) for c in top) for sp in q["spans"]]
            m = res.setdefault(q["kind"], {"both5": 0, "any5": 0, "n": 0})
            m["n"] += 1
            m["both5"] += all(got)
            m["any5"] += any(got)
    return res, len(corpus)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", type=Path, required=True)
    ap.add_argument("--distract", type=Path, nargs="*", default=[])
    ap.add_argument("--env", type=Path, default=Path("measure/.env"))
    ap.add_argument("--out", type=Path, default=Path("tools/graph_spike/out_eval"))
    ap.add_argument("--title", default="電子署名法")
    a = ap.parse_args()
    l3.load_env(a.env)
    l3.use_os_trust_store()
    from openai import AzureOpenAI
    client = AzureOpenAI(azure_endpoint=os.environ["AZURE_OPENAI_ENDPOINT"], api_key=os.environ["AZURE_OPENAI_API_KEY"],
                         api_version=os.environ.get("AZURE_OPENAI_API_VERSION", "2024-10-21"))
    dep = os.environ["AZURE_OPENAI_DEPLOYMENT_NAME"]
    target = json.loads(a.target.read_text(encoding="utf-8"))
    qs = make_questions(client, dep, target, a.out / "rag_questions.json")
    qs = qs + make_hard_questions(client, dep, target, a.out / "rag_questions_hard.json")
    qs = qs + make_hard_questions(client, dep, target, a.out / "rag_questions_hidden.json", hidden=True)
    kinds = ["single", "para", "multi", "distant", "hidden"]
    print("質問:", "、".join(f"{k}{sum(q['kind'] == k for q in qs)}件" for k in kinds))
    emb = Embedder(client, a.out / "rag_embcache.json")
    qvecs = emb.get([q["q"] for q in qs])
    qvecs /= np.linalg.norm(qvecs, axis=1, keepdims=True) + 1e-9
    docs = [(target, a.title)] + [(json.loads(p.read_text(encoding="utf-8")), None) for p in a.distract]
    mds = {g["doc_id"]: bg.load_markdown(raw_json(g["doc_id"]))[0] for g, _ in docs}
    strategies = {
        "fixed": (lambda g, t: fixed_chunks(g["doc_id"], mds[g["doc_id"]]), False),
        "heading": (lambda g, t: heading_chunks(g["doc_id"], mds[g["doc_id"]]), False),
        "graph_plain": (lambda g, t: graph_chunks(g, t, "plain"), False),
        "graph_crumb": (lambda g, t: graph_chunks(g, t, "crumb"), False),
        "graph_full": (lambda g, t: graph_chunks(g, t, "full"), False),
        "graph_expand": (lambda g, t: graph_chunks(g, t, "expand"), True),
    }
    rows = {}
    for name, (f, ex) in strategies.items():
        corpus = [c for g, t in docs for c in f(g, t or g["doc_id"])]
        rows[name] = evaluate(emb, corpus, qs, target["doc_id"], qvecs, use_expand=ex)
    n_clause = sum(1 for g, _ in docs for n in g["nodes"] if n["type"] == "Clause")
    print(f"\n対象 {target['doc_id']} / 妨害文書 {len(a.distract)}件(条 計{n_clause}) / 埋め込み {EMB_MODEL}")
    print("single=条全体 / para=項を狙う(指示語・省略あり) は R@1 R@5 MRR。multi・distant は上位5件に両方の条が入った割合")
    print(f"{'戦略':13}{'チャンク':>6}   {'single':>16}   {'para':>16}   {'multi':>6}  {'distant':>7}   {'hidden(Bのみ)':>14}")
    for name, (r, n) in rows.items():
        def sg(k):
            s = r.get(k)
            return f"{s['r1'] / s['n']:>4.0%} {s['r5'] / s['n']:>4.0%} {s['mrr'] / s['n']:.2f}" if s else "-"

        def mu(k):
            m = r.get(k)
            return f"{m['both5'] / m['n']:>4.0%}" if m else "-"
        print(f"{name:13}{n:>6}   {sg('single'):>16}   {sg('para'):>16}   {mu('multi'):>6}  {mu('distant'):>7}   {sg('hidden'):>14}")
    (a.out / "rag_eval_result.json").write_text(json.dumps({k: v[0] for k, v in rows.items()}, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
