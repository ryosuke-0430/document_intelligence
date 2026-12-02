#!/usr/bin/env python3
"""e-Gov 法令API v2 の法令JSONから、評価用の Word 文書と正解データ(構造)を作る。

法令は条・項・号・章が機械可読で、**構造の正解を人手なしで作れる**。作った Word を CU に流し、
build_graph.py の出力と正解を突き合わせれば、条・項・号の検出精度を測れる。

出力:
  <out>/<名前>.docx          法令の先頭 N 条を Word にしたもの(章見出し、条の見出し語、項番号、号)
  <out>/<名前>.truth.json    正解: 章・条(番号・見出し語・項数・号数)と、本文中の参照表記(規則で抽出した参考値)
注意:
  - 正解の「参照」は正規表現で作った参考値(独立した人手の正解ではない)。人のレビューが要る。
  - 法令の文言は著作権法13条により著作権の目的にならない。e-Gov の利用条件は未確認なので、
    生成物は measure/samples_local/ など Git に入れない場所に置く。

使い方: python tools/eval/make_law_eval.py <法令JSON> <出力フォルダ> [--articles 12]
"""
import argparse
import json
import re
from pathlib import Path

from docx import Document
from docx.shared import Mm, Pt

KANJI = "〇一二三四五六七八九"


def kanji_num(n: int) -> str:
    if n < 10:
        return KANJI[n]
    t, o = divmod(n, 10)
    return ("" if t == 1 else KANJI[t]) + "十" + (KANJI[o] if o else "")


def num_label(num: str) -> str:
    """'3' → '第三条'、'3_2' → '第三条の二'(法令の枝番)。"""
    parts = [int(p) for p in num.split("_")]
    return "第" + kanji_num(parts[0]) + "条" + "".join("の" + kanji_num(p) for p in parts[1:])


def text_of(n) -> str:
    if isinstance(n, str):
        return n
    return "".join(text_of(c) for c in n.get("children", []))


def find(n, tag):
    if isinstance(n, dict):
        if n.get("tag") == tag:
            yield n
        for c in n.get("children", []):
            yield from find(c, tag)


def child(n, tag):
    return next((c for c in n.get("children", []) if isinstance(c, dict) and c.get("tag") == tag), None)


def walk_articles(n):
    """章の中を文書順に辿り、('Section', 節) と ('Article', 条) を返す。"""
    for c in n.get("children", []):
        if isinstance(c, dict):
            if c["tag"] == "Article":
                yield "Article", c
            elif c["tag"] in ("Section", "Subsection", "Division"):
                yield "Section", c
                yield from walk_articles(c)


REF = re.compile(r"第[〇一二三四五六七八九十百]+条(?:の[〇一二三四五六七八九十]+)*|前条|前項|次条|次項|前各項|同条|同項")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("law_json", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--articles", type=int, default=12)
    a = ap.parse_args()
    j = json.loads(a.law_json.read_text(encoding="utf-8"))
    title = j["revision_info"]["law_title"]
    body = next(find(j["law_full_text"], "MainProvision"))
    doc = Document()
    doc.styles["Normal"].font.size = Pt(10.5)
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Mm(210), Mm(297)
    doc.add_heading(title, level=1)
    doc.add_paragraph(j["law_info"]["law_num"])
    truth = {"law_title": title, "law_num": j["law_info"]["law_num"], "chapters": [], "articles": []}
    count = 0
    for node in body["children"]:
        if not isinstance(node, dict):
            continue
        chapters = [node] if node["tag"] == "Chapter" else []
        arts_here = [node] if node["tag"] == "Article" else []
        for ch in chapters:
            ct = text_of(child(ch, "ChapterTitle") or "")
            if count >= a.articles:
                break
            doc.add_heading(ct, level=2)
            truth["chapters"].append(ct)
            # 章の直下だけでなく、節(Section)の中の条も文書順に拾う
            for kind, art in walk_articles(ch):
                if kind == "Section":
                    if count < a.articles:
                        doc.add_heading(text_of(child(art, "SectionTitle") or ""), level=3)
                    continue
                if count >= a.articles:
                    break
                count += 1
                num = art["attr"]["Num"]
                cap = text_of(child(art, "ArticleCaption") or "")
                if cap:
                    doc.add_paragraph(cap)
                paras = [c for c in art["children"] if isinstance(c, dict) and c["tag"] == "Paragraph"]
                n_items = 0
                refs = []
                for pi, p in enumerate(paras, 1):
                    sent = text_of(child(p, "ParagraphSentence") or "")
                    head = num_label(num) if pi == 1 else str(pi).translate(str.maketrans("0123456789", "０１２３４５６７８９"))
                    doc.add_paragraph(f"{head}　{sent}")
                    refs += REF.findall(sent)
                    for it in find(p, "Item"):
                        n_items += 1
                        t = text_of(child(it, "ItemTitle") or "")
                        s = text_of(child(it, "ItemSentence") or "")
                        para = doc.add_paragraph(f"{t}　{s}")
                        para.paragraph_format.left_indent = Mm(8)
                        refs += REF.findall(s)
                truth["articles"].append({"num": num, "label": num_label(num), "caption": cap,
                                          "paragraphs": len(paras), "items": n_items, "references": refs})
    a.out.mkdir(parents=True, exist_ok=True)
    stem = f"law_{title}_先頭{count}条"
    doc.save(a.out / f"{stem}.docx")
    (a.out / f"{stem}.truth.json").write_text(json.dumps(truth, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{stem}: 章{len(truth['chapters'])} 条{len(truth['articles'])} "
          f"項{sum(x['paragraphs'] for x in truth['articles'])} 号{sum(x['items'] for x in truth['articles'])} "
          f"参照{sum(len(x['references']) for x in truth['articles'])}")


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    main()
