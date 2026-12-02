#!/usr/bin/env python3
"""複数文書のグラフ(*.graph.json)を1つに合成し、文書をまたぐ辺を足す。

- ノードIDは文書ID(doc_id)で始まるので、そのまま結合できる
- 文書をまたぐ辺(すべて extraction_method=rule, verification_status=unverified):
  * CROSS_REFERS_TO: 各文書の未解決参照(「機能ID 0310003」「REQ-001」「第3条」等)のうち、他の1文書だけが解決先を持つもの
  * USES_FIELD: 他文書の Field(項目名4文字以上)が、この文書の本文に出るもの
  * USES_TERM: 他文書の Term が、この文書の本文に出るもの(2文字以上)
  同名の候補が複数文書にあれば、曖昧なので辺は張らず ambiguous に残す。
使い方: python tools/graph_spike/merge_graphs.py <a.graph.json> <b.graph.json> ... --out <merged.graph.json>
"""
import argparse
import json
import re
import sys
from pathlib import Path

TEXT_SKIP = ("Document", "Table", "Term", "Field", "TocEntry", "Figure")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("graphs", nargs="+", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    gs = [json.loads(p.read_text(encoding="utf-8")) for p in a.graphs]
    nodes, edges, unresolved = [], [], []
    for g in gs:
        nodes += g["nodes"]
        edges += g["edges"]
        for u in g.get("unresolved_references", []):
            unresolved.append({**u, "doc_id": g["doc_id"]})
    doc_of = lambda nid: nid.split("#")[0]
    ids = {n["id"] for n in nodes}
    cross, ambiguous = [], []

    def add(src, dst, typ, quote):
        cross.append({"source": src, "target": dst, "type": typ, "extraction_method": "rule",
                      "verification_status": "unverified", "evidence": {"block_id": src, "quote": quote}})

    # 1) 未解決参照 → 他文書。機能ID・要件ID・条は、他文書のノードの番号と照合する
    key_index = {}
    for n in nodes:
        keys = []
        if n.get("function_id"):
            keys.append(("function", n["function_id"]))
        if n["type"] in ("Requirement", "Clause") and n.get("number"):
            keys.append((n["type"], str(n["number"])))
        for k in keys:
            key_index.setdefault(k, []).append(n["id"])
    for u in unresolved:
        m = re.search(r"機能\s*ID\s*([0-9]{7})", u["ref"])
        key = ("function", m.group(1)) if m else (("Requirement", u["ref"]) if re.fullmatch(r"REQ-\d+", u["ref"]) else None)
        if not key:
            continue
        cands = [c for c in key_index.get(key, []) if doc_of(c) != u["doc_id"]]
        if len(cands) == 1:
            add(u["from"], cands[0], "CROSS_REFERS_TO", u["ref"])
        elif len(cands) > 1:
            ambiguous.append({"ref": u["ref"], "doc_id": u["doc_id"], "candidates": cands})
    # 2) 他文書の Field / Term が本文に出る
    def name_hits(kind, minlen):
        by = {}
        for n in nodes:
            if n["type"] == kind and len(n["name"]) >= minlen:
                by.setdefault(n["name"], []).append(n["id"])
        return by
    for kind, edge_type, minlen in (("Field", "USES_FIELD", 4), ("Term", "USES_TERM", 2)):
        by = name_hits(kind, minlen)
        for n in nodes:
            if n["type"] in TEXT_SKIP or "text" not in n:
                continue
            for name, tids in by.items():
                others = [t for t in tids if doc_of(t) != doc_of(n["id"])]
                if name not in n["text"] or not others:
                    continue
                if len(others) == 1 and not [t for t in tids if doc_of(t) == doc_of(n["id"])]:
                    add(n["id"], others[0], edge_type, name)
                else:
                    ambiguous.append({"ref": name, "doc_id": doc_of(n["id"]), "candidates": others})
    cross = [e for e in cross if e["source"] in ids and e["target"] in ids]
    out = {"schema_version": "0.0-spike", "doc_ids": [g["doc_id"] for g in gs], "nodes": nodes,
           "edges": edges + cross, "cross_document_edges": len(cross), "ambiguous": ambiguous,
           "unresolved_references": unresolved}
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    from collections import Counter
    print(f"文書{len(gs)}件 ノード{len(nodes)} 辺{len(edges)} + 文書間の辺{len(cross)}  曖昧{len(ambiguous)}  → {a.out}")
    for k, v in Counter(e["type"] for e in cross).items():
        print(f"  {k}: {v}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
