#!/usr/bin/env python3
"""法令の評価: build_graph.py の出力(graph.json)を、make_law_eval.py の正解(truth.json)と比べる。

測るもの:
  - 条の検出: 正解の条番号(例 3, 3_2)と、グラフの Clause ノードの番号を突き合わせ、再現率と適合率を出す
  - 章の検出: 章見出しの数
  - 参照: 正解の参照表記のうち「第X条」の明示参照が、REFERS_TO として解決されている割合
使い方: python tools/eval/score_law.py <X.graph.json> <X.truth.json>
"""
import json
import re
import sys
from pathlib import Path

KANJI = {c: i for i, c in enumerate("〇一二三四五六七八九")}


def kanji_to_int(s: str) -> int:
    """「十二」「二十三」「百」などを数に。算用数字(全角含む)はそのまま。"""
    s = s.translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    if s.isdigit():
        return int(s)
    total, cur = 0, 0
    for ch in s:
        if ch in KANJI:
            cur = cur * 10 + KANJI[ch]
        elif ch == "十":
            total += (cur or 1) * 10
            cur = 0
        elif ch == "百":
            total += (cur or 1) * 100
            cur = 0
    return total + cur


def label_to_num(label: str):
    """'第三条の二' → '3_2'。"""
    m = re.match(r"第([〇一二三四五六七八九十百0-9０-９]+)条((?:の[〇一二三四五六七八九十0-9０-９]+)*)", label)
    if not m:
        return None
    parts = [kanji_to_int(m.group(1))] + [kanji_to_int(x) for x in re.findall(r"の([〇一二三四五六七八九十0-9０-９]+)", m.group(2))]
    return "_".join(str(p) for p in parts)


def main():
    g = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    t = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
    truth_nums = [a["num"] for a in t["articles"]]
    got = [n.get("number") for n in g["nodes"] if n["type"] == "Clause" and n.get("number")]
    got_set, truth_set = set(map(str, got)), set(truth_nums)
    # 評価文書が正解より長いとき(PDFに第13条以降がある等)、正解の範囲外の条は誤りとして数えない
    last = max(int(x.split("_")[0]) for x in truth_set)
    beyond = {x for x in got_set if int(x.split("_")[0]) > last}
    got_set -= beyond
    hit = got_set & truth_set
    rec = len(hit) / len(truth_set) if truth_set else 0
    prec = len(hit) / len(got_set) if got_set else 0
    print(f"条: 正解{len(truth_set)}  検出{len(got_set)}  一致{len(hit)}  再現率{rec:.0%}  適合率{prec:.0%}"
          + (f"  (正解の範囲外の条{len(beyond)}件は除外)" if beyond else ""))
    # 見出し語(「（目的）」)の一致。全角・半角のカッコの違いは同一視する
    norm = lambda x: re.sub(r"[（）()\s]", "", x or "")
    got_cap = {n["number"]: n.get("caption") for n in g["nodes"] if n["type"] == "Clause" and n.get("number")}
    capt = [(a["num"], a["caption"]) for a in t["articles"] if a["caption"]]
    cok = sum(1 for k, c in capt if norm(got_cap.get(k)) == norm(c))
    if capt:
        print(f"見出し語: 正解{len(capt)}  一致{cok}  ({cok / len(capt):.0%})")
    miss = sorted(truth_set - got_set, key=lambda x: [int(p) for p in x.split("_")])
    extra = sorted(got_set - truth_set)
    if miss:
        print("  取りこぼし:", miss[:12], "…" if len(miss) > 12 else "")
    if extra:
        print("  余分:", extra[:12])

    chap = [n for n in g["nodes"] if n.get("kind") == "chapter"]
    print(f"章: 正解{len(t['chapters'])}  検出{len(chap)}")

    # 明示参照(第X条)の解決率
    explicit = [(a["num"], r) for a in t["articles"] for r in a["references"] if r.startswith("第")]
    resolved_edges = [e for e in g["edges"] if e["type"] == "REFERS_TO" and e["verification_status"] == "resolved"]
    resolved_texts = {e["ref"]["matched"] for e in resolved_edges}
    ok = sum(1 for _, r in explicit if any(r in s for s in resolved_texts))
    print(f"明示参照(第X条): 正解{len(explicit)}  解決{ok}  ({ok / len(explicit):.0%})" if explicit else "明示参照: なし")
    # 抜粋の範囲外の条への参照は、解決できないのが正しい。それを除いた割合も出す
    in_range = {label_to_num(a["label"]) for a in t["articles"]}
    resolvable = [(a, r) for a, r in explicit if label_to_num(r) in in_range]
    ok2 = sum(1 for _, r in resolvable if any(r in x for x in resolved_texts))
    if resolvable:
        print(f"  うち抜粋の範囲内の条への参照: 正解{len(resolvable)}  解決{ok2}  ({ok2 / len(resolvable):.0%})")
    outside = [r for _, r in explicit if label_to_num(r) not in in_range]
    unresolved = {u["ref"] for u in g.get("unresolved_references", [])}
    print(f"  範囲外への参照 {len(outside)}件のうち、未解決として記録: {sum(1 for r in outside if any(r in u for u in unresolved))}件")

    # 項・号: 条の下の2項目め以降(項)と号の数
    paras = sum(max(a["paragraphs"] - 1, 0) for a in t["articles"])
    items = sum(a["items"] for a in t["articles"])
    # 検出側も、正解の範囲内の条の下にあるものだけ数える(条ノードIDを辿る)
    cl_ids = {n["id"] for n in g["nodes"] if n["type"] == "Clause" and n.get("number") and int(n["number"].split("_")[0]) <= last}
    child = {}
    for e in g["edges"]:
        if e["type"] == "CONTAINS":
            child.setdefault(e["source"], []).append(e["target"])
    ntype = {n["id"]: n["type"] for n in g["nodes"]}
    gp = sum(1 for c in cl_ids for x in child.get(c, []) if ntype[x] == "Para")
    gi = sum(1 for c in cl_ids for x in child.get(c, []) if ntype[x] == "Item")
    print(f"項(2項め以降): 正解{paras}  検出{gp}   号: 正解{items}  検出{gi}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
