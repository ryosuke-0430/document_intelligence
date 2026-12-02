#!/usr/bin/env python3
"""RAG前処理: グラフ(build_graph.py の出力)から、検索用のチャンクを作る。

チャンクの単位:
  - 条(Clause)・要件(Requirement): 項・号を含めて1チャンク(長ければ項の境目で分割)
  - 条を持たない文書: 見出し(Section)直下の本文を1チャンク。表(Table)は別チャンク
各チャンクに付けるもの:
  - breadcrumb: 「文書名 > 第三章 … > 第一節 … > 第四条(認定)」
  - 用語: 本文で使われている定義語の定義文(USES_TERM)
  - 参照先: 本文が参照する条の見出しと冒頭(REFERS_TO、解決済みのみ、1段)
  - 根拠: ページ、座標(regions)、本文(Markdown)上の span
出力: {"chunks":[{id, doc_id, kind, node_ids, text, context, embed_text, span, pages, regions}]}
使い方: python tools/graph_spike/make_chunks.py <X.graph.json> --out <X.chunks.json> [--title 文書名] [--no-terms] [--no-refs]
"""
import argparse
import json
import sys
from pathlib import Path

MAX_CHARS = 1200
REF_HEAD_CHARS = 120


def build(graph, title=None, with_terms=True, with_refs=True, max_chars=MAX_CHARS):
    nodes = {n["id"]: n for n in graph["nodes"]}
    children, parent = {}, {}
    for e in graph["edges"]:
        if e["type"] == "CONTAINS":
            children.setdefault(e["source"], []).append(e["target"])
            parent[e["target"]] = e["source"]
    for k in children:
        children[k].sort(key=lambda i: nodes[i].get("order", 0))
    uses_term, refers = {}, {}
    for e in graph["edges"]:
        if e["type"] == "USES_TERM":
            uses_term.setdefault(e["source"], []).append(e["target"])
        elif e["type"] == "REFERS_TO" and e.get("verification_status") == "resolved" and e["target"]:
            refers.setdefault(e["source"], []).append(e["target"])
    doc_id = graph["doc_id"]
    title = title or doc_id

    def descend(i):
        yield i
        for c in children.get(i, []):
            yield from descend(c)

    def label(n):
        t = n["text"].strip().splitlines()[0]
        return (t[:40] + "…") if len(t) > 40 else t

    def breadcrumb(i):
        parts, p = [], parent.get(i)
        while p:
            n = nodes[p]
            if n["type"] == "Section":
                parts.append(label(n))
            p = parent.get(p)
        n = nodes[i]
        own = ""
        if n["type"] == "Clause":
            head = n["text"].split()[0] if n.get("text") else ""
            own = head + (n.get("caption") or "")
        elif n["type"] == "Table":
            own = n.get("caption") or "表"
        elif n["type"] == "Section":
            own = label(n)
        elif n["type"] == "Requirement":
            own = n.get("number") or label(n)
        crumb = [title] + [x for x in reversed(parts) if x != title] + ([own] if own else [])
        return " > ".join(crumb)

    def span_of(ids):
        sp = [nodes[x]["provenance"]["span"] for x in ids if nodes[x].get("provenance", {}).get("span", {}).get("start") is not None]
        return {"start": min(s["start"] for s in sp), "end": max(s["end"] for s in sp)} if sp else None

    def evidence(ids):
        pages = sorted({p for x in ids for p in (nodes[x].get("provenance", {}).get("pages") or [])})
        regions = [r for x in ids for r in nodes[x].get("provenance", {}).get("regions", [])]
        return pages, regions

    def context_for(ids):
        lines = []
        if with_terms:
            seen = set()
            for x in ids:
                for t in uses_term.get(x, []):
                    tn = nodes[t]
                    if t not in seen and tn.get("definition"):
                        seen.add(t)
                        lines.append(f"【用語】{tn['name']}: {tn['definition'][:150]}")
        if with_refs:
            seen = set()
            for x in ids:
                for t in refers.get(x, []):
                    tn = nodes.get(t)
                    if not tn or t in ids or t in seen or tn["type"] in ("Document",):
                        continue
                    seen.add(t)
                    head = tn["text"].strip().replace("\n", " ")[:REF_HEAD_CHARS]
                    cap = tn.get("caption") or ""
                    lines.append(f"【参照先】{cap}{head}")
        return "\n".join(lines)

    chunks = []

    def add(kind, unit_id, member_ids, parts):
        """parts: 本文を項の境目で分けた文字列のリスト。max_chars を超えないように束ねる。"""
        groups, cur = [], ""
        for p in parts:
            if cur and len(cur) + len(p) > max_chars:
                groups.append(cur)
                cur = ""
            cur += ("\n" if cur else "") + p
        if cur:
            groups.append(cur)
        crumb = breadcrumb(unit_id)
        ctx = context_for(member_ids)
        pages, regions = evidence(member_ids)
        for gi, body in enumerate(groups, 1):
            cid = f"{unit_id}" + (f"~{gi}" if len(groups) > 1 else "")
            chunks.append({"id": cid, "doc_id": doc_id, "kind": kind, "node_ids": member_ids, "breadcrumb": crumb,
                           "text": body, "context": ctx, "span": span_of(member_ids), "pages": pages, "regions": regions,
                           "embed_text": f"{crumb}\n{body}" + (f"\n{ctx}" if ctx else "")})

    has_clauses = any(n["type"] in ("Clause", "Requirement") for n in nodes.values())
    for n in sorted(nodes.values(), key=lambda x: x.get("order", 0)):
        if n["type"] in ("Clause", "Requirement"):
            members = list(descend(n["id"]))
            # 条の下の表は、条の一部として本文に含める(行を連結)
            parts = []
            for m in members:
                mn = nodes[m]
                if mn["type"] == "Table":
                    parts.append(mn["text"])
                elif mn.get("text") and mn["type"] not in ("Caption", "TocEntry", "Figure"):
                    parts.append(mn["text"])
            add(n["type"], n["id"], members, parts)
        elif n["type"] == "Table" and not any(nodes[a]["type"] in ("Clause", "Requirement") for a in _ancestors(parent, n["id"], nodes)):
            add("Table", n["id"], [n["id"]], [((n.get("caption") or "") + "\n" + n["text"]).strip()])
        elif n["type"] == "Section" and not has_clauses:
            body = [nodes[c] for c in children.get(n["id"], []) if nodes[c]["type"] in ("Paragraph", "ListItem", "Para", "Item")]
            if body:
                add("Section", n["id"], [n["id"]] + [b["id"] for b in body], [b["text"] for b in body])
    return {"doc_id": doc_id, "title": title, "chunks": chunks}


def _ancestors(parent, i, nodes):
    p = parent.get(i)
    while p:
        yield p
        p = parent.get(p)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("graph", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--title")
    ap.add_argument("--no-terms", action="store_true")
    ap.add_argument("--no-refs", action="store_true")
    a = ap.parse_args()
    g = json.loads(a.graph.read_text(encoding="utf-8"))
    res = build(g, a.title, not a.no_terms, not a.no_refs)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{a.graph.name}: チャンク{len(res['chunks'])}件 → {a.out}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
