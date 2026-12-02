#!/usr/bin/env python3
"""スパイク: 読み取り結果(Markdown)から、構造層+参照層だけの文書グラフを作る。

入力: Markdown(.md)、または CU/DI の結果JSON(contents[].markdown を使う)
出力: <out>/<名前>.graph.json   ノードとエッジ(全エッジに method / status / evidence)
      <out>/<名前>.mmd          Mermaid 図(確認用)
LLM は使わない(L1〜L2 の決定的な部分のみ)。標準ライブラリだけで動く。

使い方: python tools/graph_spike/build_graph.py <入力ファイル...> [--out <フォルダ>]
"""
import argparse
import json
import re
import sys
from pathlib import Path

# ---- 1. Markdown → ブロック列 -------------------------------------------------

HEADING = re.compile(r"^(#{1,6})\s+(.*\S)\s*$")
LIST_ITEM = re.compile(r"^\s*[-*+]\s+(.*\S)\s*$")
TR = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S | re.I)
TD = re.compile(r"<t[dh]([^>]*)>(.*?)</t[dh]>", re.S | re.I)
ROWSPAN = re.compile(r'rowspan\s*=\s*"?(\d+)', re.I)


def expand_rows(html: str):
    """HTML表を、rowspan を展開した行×列にする(結合セルでも列がずれない)。"""
    rows, carry = [], {}  # carry: 列番号 -> (残り行数, 値)
    for tr in TR.findall(html):
        row, col = [], 0
        cells = [(a, re.sub(r"<[^>]+>", "", t).strip()) for a, t in TD.findall(tr)]
        for attrs, text in cells:
            while col in carry:
                left, val = carry[col]
                row.append(val)
                carry[col] = (left - 1, val) if left > 1 else None
                if carry[col] is None:
                    del carry[col]
                col += 1
            row.append(text)
            m = ROWSPAN.search(attrs)
            if m and int(m.group(1)) > 1:
                carry[col] = (int(m.group(1)) - 1, text)
            col += 1
        while col in carry:
            left, val = carry[col]
            row.append(val)
            carry[col] = (left - 1, val) if left > 1 else None
            if carry[col] is None:
                del carry[col]
            col += 1
        rows.append(row)
    return rows


def load_markdown(path: Path):
    """(markdown, pages) を返す。pages = [(ページ番号, 開始offset, 終了offset)]。
    CU: contents[0].markdown と contents[0].pages[].spans、DI: analyzeResult.content と pages[].spans を想定。
    形式が違えば pages は空になる(ページ不明のまま動く)。実データで要確認。"""
    if path.suffix.lower() != ".json":
        return path.read_text(encoding="utf-8"), []
    data = json.loads(path.read_text(encoding="utf-8"))
    data = data.get("result", data)  # 実CUの応答は result で包まれている(実測で確認)
    if data.get("contents"):
        c = data["contents"][0]
        md, plist = c.get("markdown", ""), c.get("pages", [])
    else:
        r = data.get("analyzeResult", data)
        md, plist = r.get("content", ""), r.get("pages", [])
    pages = [(p.get("pageNumber", p.get("page_number")), sp["offset"], sp["offset"] + sp["length"])
             for p in plist for sp in p.get("spans", [])]
    return md, pages


def page_of(offset, pages):
    return next((n for n, st, en in pages if st <= offset < en), None)


def parse_blocks(md: str):
    """見出し・段落・箇条書き・表(HTML/パイプ)に分ける。読み順を保つ。"""
    blocks, lines, i = [], md.splitlines(), 0
    starts, pos = [], 0
    for l in md.splitlines(keepends=True):
        starts.append(pos)
        pos += len(l)
    while i < len(lines):
        ln = lines[i]
        if not ln.strip():
            i += 1
            continue
        nb, i0 = len(blocks), i
        m = HEADING.match(ln)
        if m:
            blocks.append({"type": "heading", "level": len(m.group(1)), "text": m.group(2)})
            i += 1
        elif ln.lstrip().lower().startswith("<table"):
            j = i
            while j < len(lines) and "</table>" not in lines[j].lower():
                j += 1
            html = "\n".join(lines[i:j + 1])
            rows = expand_rows(html)
            if len(rows) == 1 and len(rows[0]) == 1:
                # 1行1列の表は、表ではなく枠付きの本文。実CUのWord契約書では1つの条がこの形になっていた
                blocks.append({"type": "paragraph", "text": rows[0][0], "_last": -1})
            else:
                blocks.append({"type": "table", "rows": rows, "text": " / ".join(" | ".join(r) for r in rows)})
            i = j + 1
        elif ln.lstrip().startswith("|"):
            j = i
            while j < len(lines) and lines[j].lstrip().startswith("|"):
                j += 1
            rows = [[c.strip() for c in l.strip().strip("|").split("|")]
                    for l in lines[i:j] if not re.fullmatch(r"[\s|:\-]+", l)]
            blocks.append({"type": "table", "rows": rows, "text": " / ".join(" | ".join(r) for r in rows)})
            i = j
        elif LIST_ITEM.match(ln):
            blocks.append({"type": "list_item", "text": LIST_ITEM.match(ln).group(1)})
            i += 1
        elif re.fullmatch(r"<!--.*-->", ln.strip()):
            i += 1  # <!-- PageBreak --> など。ブロックにしない
            continue
        else:
            txt, prev = ln.strip(), (blocks[-1] if blocks else None)
            # 実CUはPDFの行末で段落の途中に改行を入れる。直前が文の途中(句点などで終わらない)で、
            # 次の行が条・要件の書き出しでなければ、同じ段落として連結する(実測で確認した崩れへの対処)
            if (prev and prev["type"] == "paragraph" and prev.get("_last") == i - 1
                    and not re.search(r"[。．.!?!?」』)）:：]$", prev["text"])
                    and not (CLAUSE.match(txt) or REQ_ID.match(txt))):
                prev["text"] += txt
                prev["end"] = starts[i] + len(lines[i])
                prev["_last"] = i
                i += 1
                continue
            blocks.append({"type": "paragraph", "text": txt, "_last": i})
            i += 1
        for b in blocks[nb:]:
            b["offset"] = starts[i0]
            b["end"] = starts[i - 1] + len(lines[i - 1])  # 本文(Markdown)上の半開区間 [offset, end)
    return blocks


# ---- 2. 構造層: ノードと CONTAINS / NEXT ---------------------------------------

CLAUSE = re.compile(r"^(?:（[^）]*）\s*)?第(\d+)条")  # 「（契約の目的） 第1条…」の形も条とみなす
CHAPTER = re.compile(r"^第(\d+)章")
SECNUM = re.compile(r"^(\d+(?:\.\d+)*)\.?\s")
REQ_ID = re.compile(r"^(REQ-\d+)")


def build_structure(doc_id: str, blocks, pages=()):
    nodes = [{"id": doc_id, "type": "Document", "name": doc_id}]
    edges = []
    stack = [(0, doc_id)]  # (見出しレベル, node id)
    prev = None  # 読み順の直前ブロック
    cur_clause = None  # 直近の条。条の本文・表・箇条書きはここに属させる
    for n, b in enumerate(blocks, 1):
        nid = f"{doc_id}#b{n:03d}"
        node = {"id": nid, "type": {"heading": "Section", "table": "Table", "list_item": "ListItem"}
                .get(b["type"], "Paragraph"), "text": b["text"], "order": n,
                "provenance": {"doc_id": doc_id, "block_id": nid,
                                "pages": [pg] if (pg := page_of(b.get("offset", -1), pages)) else None,
                                "span": {"start": b.get("offset"), "end": b.get("end")}}}
        if b["type"] == "table":
            node["rows"] = b["rows"]  # 行×列(rowspan展開済み)。下流(項目抽出など)で使う
        if b["type"] == "heading":
            # 実CUは同じ種類の見出しでも # の数が揺れる(第1章は##、第2章は#)ため、番号体系から階層を決める
            if CHAPTER.match(b["text"]):
                b["level"] = 2
            elif CLAUSE.match(b["text"]):
                b["level"] = 3
            elif (sm := SECNUM.match(b["text"] + " ")):
                b["level"] = sm.group(1).count(".") + 2
            while stack[-1][0] >= b["level"]:
                stack.pop()
            m = CHAPTER.match(b["text"]) or SECNUM.match(b["text"] + " ")
            node.update(level=b["level"], number=m.group(1) if m else None,
                        kind="chapter" if CHAPTER.match(b["text"]) else "section")
            cm = CLAUSE.match(b["text"])
            if cm:  # 実CUは「第1条」だけを見出しにして本文を別段落に分けることがある(実測で確認)
                node.update(type="Clause", number=cm.group(1), kind="clause")
        else:
            m = CLAUSE.match(b["text"])
            if m:
                node.update(type="Clause", number=m.group(1))
            m = REQ_ID.match(b["text"])
            if m:
                node.update(type="Requirement", number=m.group(1))
        nodes.append(node)
        # 実CUは「第1条」を見出しにし「第2条 …」は段落にする、のように揺れる。
        # 条はどちらでも章・節の直下に兄弟として並べ、条の本文・表は直近の条に属させる
        is_clause = node["type"] == "Clause"
        if is_clause:
            parent, cur_clause = stack[-1][1], nid
        elif b["type"] == "heading":
            parent, cur_clause = stack[-1][1], None
        else:
            parent = cur_clause or stack[-1][1]
        edges.append(edge(parent, nid, "CONTAINS", "rule", "resolved", nid))
        if prev:
            edges.append(edge(prev, nid, "NEXT", "rule", "resolved", nid))
        prev = nid
        if b["type"] == "heading" and not is_clause:
            stack.append((b["level"], nid))
    return nodes, edges


def edge(src, dst, typ, method, status, block_id, **extra):
    e = {"source": src, "target": dst, "type": typ, "extraction_method": method,
         "verification_status": status, "evidence": {"block_id": block_id}}
    e.update(extra)
    return e


# ---- 3. 参照層: REFERS_TO / DEFINES / USES_TERM ------------------------------------

REF_PATTERNS = [
    # (正規表現, 参照先の kind, 番号の取り出し)
    (re.compile(r"第(\d+)条(?:第(\d+)項)?"), "clause"),  # 「第3条第1項」は第3条へ辺を張り、項番号は ref.paragraph に残す
    (re.compile(r"第(\d+)章"), "chapter"),
    (re.compile(r"(\d+(?:\.\d+)+)\s*(?:を|に)?\s*参照"), "section"),
    (re.compile(r"\b(REQ-\d+)\b"), "requirement"),
    (re.compile(r"(別紙\s*\d+)"), "label"),
    (re.compile(r"(表\s*\d+|図\s*\d+)"), "label"),
    (re.compile(r"(前条|前項)"), "prev"),
    (re.compile(r"(次条|次項)"), "next"),
]
RANGE_REF = re.compile(r"第(\d+)条\s*(?:から|〜|~|ないし)\s*第(\d+)条")
LABEL_HEAD = re.compile(r"^(?:#+\s*)?((?:別紙|表|図)\s*\d+)")


def resolve_references(nodes, edges, md=""):
    index = {}
    for n in nodes:
        lm = LABEL_HEAD.match(n.get("text", ""))
        if lm:
            index[("label", re.sub(r"\s", "", lm.group(1)))] = n["id"]
        if n.get("number"):
            kind = {"Clause": "clause", "Requirement": "requirement"}.get(n["type"]) or n.get("kind")
            index[(kind, n["number"])] = n["id"]
    unresolved = []

    def abs_span(n, matched):
        """参照文字列の、本文(Markdown)上の位置。ブロックの範囲内で探す。"""
        sp = (n.get("provenance") or {}).get("span") or {}
        if md and sp.get("start") is not None:
            at = md.find(matched, sp["start"], sp["end"])
            if at >= 0:
                return {"start": at, "end": at + len(matched)}
        return None

    for n in nodes:
        text = n.get("text", "")
        if n["type"] in ("Document", "Table"):
            continue
        for m in RANGE_REF.finditer(text):  # 「第2条から第5条」→ 範囲内に実在する条すべてへ
            a, b = int(m.group(1)), int(m.group(2))
            for x in nodes:
                if x["type"] == "Clause" and a <= int(x["number"]) <= b and x["id"] != n["id"]:
                    edges.append(edge(n["id"], x["id"], "REFERS_TO", "rule", "resolved", n["id"],
                                      ref={"matched": m.group(0), "range": [a, b], "span": abs_span(n, m.group(0))}))
        for rx, kind in REF_PATTERNS:
            for m in rx.finditer(text):
                hm = CLAUSE.match(text)
                if kind == "clause" and hm and n.get("number") == m.group(1) and m.start() == hm.start(1) - 1:
                    continue  # 自分自身の見出し番号(「第1条 …」「（目的） 第1条…」の先頭)は参照ではない
                if n.get("number") == m.group(1) and kind == "requirement" and text.startswith(m.group(0)):
                    continue
                key = re.sub(r"\s", "", m.group(1)) if kind == "label" else m.group(1)
                if kind == "label" and LABEL_HEAD.match(text) and re.sub(r"\s", "", LABEL_HEAD.match(text).group(1)) == key:
                    continue  # 見出し(キャプション)自身
                if kind == "prev":
                    # 直前の条(Clause)を相対参照として解決する。条でなければ未解決
                    prior = [x for x in nodes if x["type"] == "Clause" and x.get("order", 0) < n.get("order", 0)]
                    target = prior[-1]["id"] if prior else None
                elif kind == "next":
                    after = [x for x in nodes if x["type"] == "Clause" and x.get("order", 0) > n.get("order", 0)]
                    target = after[0]["id"] if after else None
                else:
                    target = index.get((kind, key))
                ev = {"matched": m.group(0), "span": abs_span(n, m.group(0))}
                if kind == "clause" and m.group(2):
                    ev["paragraph"] = int(m.group(2))
                if target and target != n["id"]:
                    edges.append(edge(n["id"], target, "REFERS_TO", "rule", "resolved", n["id"], ref=ev))
                elif not target:
                    unresolved.append({"from": n["id"], "ref": m.group(0), "kind": kind})
                    edges.append(edge(n["id"], None, "REFERS_TO", "rule", "unresolved", n["id"], ref=ev))
    seen, kept = set(), []  # 範囲参照と単独参照で同じ辺が二重にならないようにする
    for e in edges:
        k = (e["source"], e["target"]) if e["type"] == "REFERS_TO" and e["target"] else None
        if k and k in seen:
            continue
        if k:
            seen.add(k)
        kept.append(e)
    edges[:] = kept
    return unresolved


FIELD_HEADERS = {"項目名": "name", "型": "data_type", "必須": "required", "備考": "note", "桁数": "length",
                 "データ型": "data_type", "説明": "note"}


def link_fields(doc_id, nodes, edges):
    """「項目名」列を持つ表(項目定義書)から、項目(Field)ノードを作る。
    見出し行は <th> でなく <td> のことがある(実CUのWord)ので、先頭行を見出しとして扱う。"""
    for n in [n for n in nodes if n["type"] == "Table" and n.get("rows")]:
        hdr = n["rows"][0]
        if "項目名" not in hdr:
            continue
        ni = hdr.index("項目名")
        for r in n["rows"][1:]:
            if len(r) <= ni or not r[ni]:
                continue
            attrs = {FIELD_HEADERS[h]: r[i] for i, h in enumerate(hdr) if h in FIELD_HEADERS and h != "項目名" and i < len(r)}
            fid = f"{doc_id}#field:{r[ni]}"
            nodes.append({"id": fid, "type": "Field", "name": r[ni], **attrs,
                          "provenance": dict(n["provenance"])})
            edges.append(edge(n["id"], fid, "DEFINES_FIELD", "rule", "resolved", n["id"]))


def link_terms(doc_id, nodes, edges, blocks_by_id):
    terms = []
    for n in nodes:
        if n["type"] != "Table":
            continue
        rows = blocks_by_id[n["id"]]["rows"]
        hdr = next((r for r in rows if "用語" in r and "定義" in r), None)
        if not hdr:
            continue
        ti, di = hdr.index("用語"), hdr.index("定義")
        for r in rows[rows.index(hdr) + 1:]:
            if len(r) > max(ti, di):
                tid = f"{doc_id}#term:{r[ti]}"
                nodes.append({"id": tid, "type": "Term", "name": r[ti], "definition": r[di],
                              "provenance": {"doc_id": doc_id, "block_id": n["id"], "pages": None}})
                edges.append(edge(n["id"], tid, "DEFINES", "rule", "resolved", n["id"]))
                terms.append((r[ti], tid))
    link_fields(doc_id, nodes, edges)
    for n in list(nodes):
        if n["type"] in ("Document", "Table", "Term", "Field") or "text" not in n:
            continue
        for name, tid in terms:
            if name in n["text"]:
                edges.append(edge(n["id"], tid, "USES_TERM", "rule", "resolved", n["id"]))


# ---- 4. 出力 -------------------------------------------------------------------

def to_mermaid(nodes, edges) -> str:
    lines = ["graph LR"]
    keep = {n["id"]: n for n in nodes if n["type"] not in ("Paragraph", "ListItem", "Table", "Document")
            or any(e["type"] in ("REFERS_TO", "USES_TERM") and n["id"] in (e["source"], e["target"]) for e in edges)}
    label = lambda n: re.sub(r'["\[\]]', "", (n.get("text") or n.get("name") or n["id"]))[:24]
    safe = lambda s: re.sub(r"\W", "_", s)
    for n in keep.values():
        lines.append(f'  {safe(n["id"])}["{n["type"]}: {label(n)}"]')
    for e in edges:
        if e["type"] in ("REFERS_TO", "USES_TERM", "DEFINES") and e["source"] in keep and e["target"] in keep:
            style = "-.->" if e["type"] == "USES_TERM" else "-->"
            lines.append(f'  {safe(e["source"])} {style}|{e["type"]}| {safe(e["target"])}')
    return "\n".join(lines) + "\n"


def process(path: Path, out: Path):
    doc_id = path.stem
    md, pages = load_markdown(path)
    blocks = parse_blocks(md)
    nodes, edges = build_structure(doc_id, blocks, pages)
    by_id = {f"{doc_id}#b{n:03d}": b for n, b in enumerate(blocks, 1)}
    unresolved = resolve_references(nodes, edges, md)
    link_terms(doc_id, nodes, edges, by_id)
    out.mkdir(parents=True, exist_ok=True)
    graph = {"schema_version": "0.0-spike", "doc_id": doc_id, "nodes": nodes, "edges": edges,
             "unresolved_references": unresolved}
    (out / f"{doc_id}.graph.json").write_text(json.dumps(graph, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / f"{doc_id}.mmd").write_text(to_mermaid(nodes, edges), encoding="utf-8")
    cnt = lambda key, items: {k: sum(1 for i in items if i[key] == k) for k in sorted({i[key] for i in items})}
    print(f"\n== {path.name}")
    print("  nodes:", cnt("type", nodes))
    print("  edges:", cnt("type", edges))
    print("  ページ付きノード:", sum(1 for n in nodes if (n.get("provenance") or {}).get("pages")), "/", len(nodes))
    for e in edges:
        if e["type"] == "REFERS_TO":
            src = next(n for n in nodes if n["id"] == e["source"])
            dst = next((n for n in nodes if n["id"] == e["target"]), None)
            tag = "OK " if dst else "未解決"
            print(f"  [{tag}] {src['id'].split('#')[1]} 「{e['ref']['matched']}」 → {dst['id'].split('#')[1] if dst else '(対象なし)'}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("inputs", nargs="+", type=Path)
    ap.add_argument("--out", type=Path, default=Path("graph_out"))
    a = ap.parse_args()
    for p in a.inputs:
        process(p, a.out)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
