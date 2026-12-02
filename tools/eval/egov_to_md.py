#!/usr/bin/env python3
"""e-Gov 法令API v2 の法令JSON → 法令PDFをCUに通したときに近いMarkdown(本文のみ、附則・別表は除く)。

RAG評価の「妨害文書」(検索を難しくする他の法令)を、CUの費用なしで大量に用意するためのもの。
実CUの出力ではなく疑似。章は `##`、節は `###`、条の見出し語は独立した行、条は「第N条 本文」の段落。
使い方: python tools/eval/egov_to_md.py <法令JSON> <出力.md>
"""
import json
import sys
from pathlib import Path


def text_of(n):
    if isinstance(n, str):
        return n
    return "".join(text_of(c) for c in n.get("children", []))


def child(n, tag):
    return next((c for c in n.get("children", []) if isinstance(c, dict) and c.get("tag") == tag), None)


def find(n, tag):
    if isinstance(n, dict):
        if n.get("tag") == tag:
            yield n
        for c in n.get("children", []):
            yield from find(c, tag)


def children(n, tag):
    return [c for c in n.get("children", []) if isinstance(c, dict) and c.get("tag") == tag]


def emit_items(parent, out, indent_tag="Item"):
    for it in children(parent, indent_tag):
        t = text_of(child(it, indent_tag + "Title") or "")
        s = text_of(child(it, indent_tag + "Sentence") or "")
        out.append(f"{t} {s}".strip())
        for sub in ("Subitem1", "Subitem2"):
            emit_items(it, out, sub)
        out.append("")


def emit_article(art, out):
    cap = text_of(child(art, "ArticleCaption") or "")
    if cap:
        out += [cap, ""]
    title = text_of(child(art, "ArticleTitle") or "")
    for pi, p in enumerate(children(art, "Paragraph")):
        sent = text_of(child(p, "ParagraphSentence") or "")
        num = text_of(child(p, "ParagraphNum") or "")
        head = title if pi == 0 else num
        out += [f"{head} {sent}".strip(), ""]
        emit_items(p, out)


def walk(node, out, depth=2):
    for c in node.get("children", []):
        if not isinstance(c, dict):
            continue
        if c["tag"] == "Article":
            emit_article(c, out)
        elif c["tag"] in ("Part", "Chapter", "Section", "Subsection", "Division"):
            t = text_of(child(c, c["tag"] + "Title") or "")
            out += [f"{'#' * min(depth, 4)} {t}", ""]
            walk(c, out, depth + 1)


def convert(j):
    title = j["revision_info"]["law_title"]
    main = next(find(j["law_full_text"], "MainProvision"))
    out = [f"# {title}", "", j["law_info"]["law_num"], ""]
    walk(main, out)
    return "\n".join(out)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    j = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    md = convert(j)
    Path(sys.argv[2]).write_text(md, encoding="utf-8")
    print(f"{sys.argv[1]} → {sys.argv[2]} ({len(md)}字)")
