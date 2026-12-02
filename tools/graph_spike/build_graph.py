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
COLSPAN = re.compile(r'colspan\s*=\s*"?(\d+)', re.I)


FURIGANA_TAIL = re.compile(r"(?<=[^゠-ヿー\s])[ァ-ヿー]{2,}$")


# 項目名・見出しによく付くカタカナ語尾。ふりがなの読みと見分けるための辞書(足りなければ追加する)
KATAKANA_SUFFIXES = sorted([
    "コード", "フラグ", "ファイル", "サイズ", "タイプ", "ステータス", "グループ", "ナンバー", "データ", "リスト",
    "システム", "サーバー", "サーバ", "ユーザー", "ユーザ", "テーブル", "ページ", "メール", "アドレス", "ボタン",
    "マスター", "マスタ", "ログ", "キー", "ルール", "モード", "パターン", "テンプレート", "メッセージ", "レベル",
    "ラベル", "カテゴリ", "コメント", "ステップ", "バージョン", "パス", "アカウント", "ポイント", "オプション",
    "プログラム", "インタフェース", "インターフェース", "ネットワーク", "セキュリティ", "ドメイン", "リクエスト",
    "レスポンス", "ステータス", "トークン", "セッション", "イベント", "エラー", "ジョブ", "バッチ", "フォーム", "フィールド",
    "レコード", "インデックス", "シーケンス", "ストレージ", "クラウド", "サービス", "アプリケーション", "ワークフロー",
    "ダウンロード", "アップロード", "ファイル", "フォルダ", "コンテンツ", "ドキュメント", "スキーマ", "ライセンス", "タイムスタンプ",
], key=len, reverse=True)


def strip_furigana(text: str) -> str:
    """Excelのセルに隠れているふりがな(読み)が、実CUでは本文の末尾に連結される。
    実測で分かった形: 読みは漢字部分だけで、カタカナ語尾は読みに含まれない
    (「市区町村コード」→「市区町村コードシクチョウソン」)。そのため末尾のカタカナの塊のうち、
    先頭から辞書(KATAKANA_SUFFIXES)にある語尾を残し、残りを読みとして取り除く。
    読みが語尾で終わる形(…コードシクチョウソンコード)も、先頭k字=末尾k字の一致で残す。
    辞書にない語尾は削られる(限界)。漢字・英数字の直後の塊だけが対象。
    呼び出し側は、ふりがな付きxlsxと判定した文書の表にだけ使う。"""
    m = FURIGANA_TAIL.search(text)
    if not m:
        return text
    run = m.group(0)
    for k in range(2, len(run) // 2 + 1):
        if run[:k] == run[-k:]:
            return text[:m.start()] + run[:k]
    kept = ""
    while True:
        w = next((x for x in KATAKANA_SUFFIXES if run[len(kept):].startswith(x)), None)
        if not w:
            break
        kept += w
    return text[:m.start()] + kept


def detect_furigana(md: str) -> bool:
    """表のセルの多くが「漢字+末尾のカタカナ読み」なら、ふりがな付きのExcelと判定する。
    mimeType は xlsx でも application/zip と返るため使えない。手元の実測では、ふりがな付きxlsx 77%、
    その他の文書は 0〜4%(AD編 4%、NISC 1%)で分かれた。しきい値は 30%。"""
    cells = [re.sub(r"<[^>]+>", "", c).strip() for c in TD.findall(md) and [m[1] for m in TD.findall(md)]]
    cells = [c for c in cells if c and len(c) <= 40 and re.search(r"[一-鿿]", c)]
    if len(cells) < 10:
        return False
    tail = [c for c in cells if (m := FURIGANA_TAIL.search(c)) and len(m.group(0)) >= 3]
    return len(tail) / len(cells) >= 0.3


def expand_rows(html: str, furigana: bool = False):
    """HTML表を、rowspan を展開した行×列にする(結合セルでも列がずれない)。"""
    rows, carry = [], {}  # carry: 列番号 -> (残り行数, 値)
    for tr in TR.findall(html):
        row, col = [], 0
        cells = [(a, re.sub(r"<[^>]+>", "", t).strip()) for a, t in TD.findall(tr)]
        if furigana:
            cells = [(a, strip_furigana(t)) for a, t in cells]
        for attrs, text in cells:
            while col in carry:
                left, val = carry[col]
                row.append(val)
                carry[col] = (left - 1, val) if left > 1 else None
                if carry[col] is None:
                    del carry[col]
                col += 1
            cs = COLSPAN.search(attrs)
            width = int(cs.group(1)) if cs and int(cs.group(1)) > 1 else 1
            m = ROWSPAN.search(attrs)
            for k in range(width):  # colspan: 結合範囲の全列に同じ値を入れ、列の位置がずれないようにする
                while col in carry:  # 途中に rowspan の持ち越しがあれば先に詰める
                    left, val = carry[col]
                    row.append(val)
                    carry[col] = (left - 1, val) if left > 1 else None
                    if carry[col] is None:
                        del carry[col]
                    col += 1
                row.append(text)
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
        return path.read_text(encoding="utf-8"), [], ""
    data = json.loads(path.read_text(encoding="utf-8"))
    data = data.get("result", data)  # 実CUの応答は result で包まれている(実測で確認)
    if data.get("contents"):
        c = data["contents"][0]
        md, plist, mime = c.get("markdown", ""), c.get("pages", []), c.get("mimeType", "")
    else:
        r = data.get("analyzeResult", data)
        md, plist, mime = r.get("content", ""), r.get("pages", []), ""
    pages = [(p.get("pageNumber", p.get("page_number")), sp["offset"], sp["offset"] + sp["length"])
             for p in plist for sp in p.get("spans", [])]
    return md, pages, mime


def load_regions(path: Path):
    """CUのJSONの paragraphs[] から、(span開始, 終了, ページ, bbox[x0,y0,x1,y1], 単位) を返す。
    source は "D(ページ,x1,y1,x2,y2,x3,y3,x4,y4)"(多角形の4頂点)。単位は contents[0].unit(PDFはinch)。無ければ空。"""
    if path.suffix.lower() != ".json":
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    data = data.get("result", data)
    c = (data.get("contents") or [{}])[0]
    out = []
    for p in c.get("paragraphs", []):
        m = re.match(r"D\((\d+),([^)]*)\)", p.get("source", ""))
        sp = p.get("span")
        if not (m and sp):
            continue
        xy = [float(v) for v in m.group(2).split(",")]
        xs, ys = xy[0::2], xy[1::2]
        out.append((sp["offset"], sp["offset"] + sp["length"], int(m.group(1)), [min(xs), min(ys), max(xs), max(ys)], c.get("unit")))
    return out


def attach_regions(nodes, regions):
    """ノードの span と重なる段落の外接矩形を、ページごとにまとめて provenance.regions に入れる(画面上でハイライトする用)。"""
    for n in nodes:
        sp = (n.get("provenance") or {}).get("span") or {}
        st, en = sp.get("start"), sp.get("end")
        if st is None or en is None:
            continue
        per = {}
        for a, z, pg, bb, unit in regions:
            if a < en and z > st:
                cur = per.get(pg)
                per[pg] = bb if cur is None else [min(cur[0], bb[0]), min(cur[1], bb[1]), max(cur[2], bb[2]), max(cur[3], bb[3])]
        if per:
            n["provenance"]["regions"] = [{"page": pg, "bbox": [round(v, 4) for v in bb], "unit": regions[0][4]} for pg, bb in sorted(per.items())]


def page_of(offset, pages):
    return next((n for n, st, en in pages if st <= offset < en), None)


def parse_blocks(md: str, furigana: bool = False):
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
        if m and CAPTION.match(m.group(2).strip()):
            # 実CUのPDFは「(目的)」を見出し(##)にする。見出しにすると直前の章が階層から外れるため、条の見出し語として扱う
            blocks.append({"type": "paragraph", "text": m.group(2).strip(), "caption": True, "_last": -1})
            i += 1
        elif m:
            # 2段組みのPDFでは「第一章 総則 (目的)」「第一節 … (認定)」と、条の見出し語が章・節の見出しの行末に付く
            tm = TRAILING_CAPTION.match(m.group(2).strip())
            if tm:
                blocks.append({"type": "heading", "level": len(m.group(1)), "text": tm.group(1)})
                blocks.append({"type": "paragraph", "text": tm.group(2), "caption": True, "_last": -1})
            else:
                blocks.append({"type": "heading", "level": len(m.group(1)), "text": m.group(2)})
            i += 1
        elif ln.lstrip().lower().startswith("<table"):
            j = i
            while j < len(lines) and "</table>" not in lines[j].lower():
                j += 1
            html = "\n".join(lines[i:j + 1])
            rows = expand_rows(html, furigana)
            if len(rows) == 1 and len(rows[0]) == 1:
                # 1行1列の表は、表ではなく枠付きの本文。実CUのWord契約書では1つの条がこの形になっていた
                blocks.append({"type": "paragraph", "text": rows[0][0], "_last": -1})
            else:
                cm = re.search(r"<caption>(.*?)</caption>", html, re.S | re.I)
                blocks.append({"type": "table", "rows": rows, "text": " / ".join(" | ".join(r) for r in rows),
                               "table_caption": re.sub(r"\s+", " ", cm.group(1)).strip() if cm else None})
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
            # 狭い段で、条の見出し語が2行に折れる「(利用者の真偽の確認に関する情報の適」+「正な使用)」
            if re.match(r"^[（(][^）)]*$", txt) and i + 1 < len(lines) and re.fullmatch(r"[^（(）)]{1,30}[）)]", lines[i + 1].strip()) and len(txt) <= 40:
                txt = txt + lines[i + 1].strip()
                i += 1
            if CAPTION.match(txt):
                blocks.append({"type": "paragraph", "text": txt, "caption": True, "_last": -1})
                i += 1
                continue
            if PSEUDO_HEAD.match(txt) and len(txt) <= 50 and "。" not in txt:
                # ページ末などで見出し記号が落ちた「第三章 …」「第一節 …」を見出しに戻す
                blocks.append({"type": "heading", "level": 2 if PSEUDO_HEAD.match(txt).group(2) == "章" else 3, "text": txt})
                i += 1
                continue
            # 実CUはPDFの行末で段落の途中に改行を入れる。直前が文の途中(句点などで終わらない)で、
            # 次の行が条・要件の書き出しでなければ、同じ段落として連結する(実測で確認した崩れへの対処)
            if (prev and prev["type"] == "paragraph" and prev.get("_last") == i - 1
                    and not re.search(r"[。．.!?!?」』)）:：]$", prev["text"])
                    and not (CLAUSE.match(txt) or REQ_ID.match(txt) or PSEUDO_HEAD.match(txt))):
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

NUM = r"[0-9０-９〇一二三四五六七八九十百]+"  # 算用数字・全角数字・漢数字(法令・規程は漢数字が多い)
_KANJI = {c: i for i, c in enumerate("〇一二三四五六七八九")}


def to_int(s: str) -> int:
    """「十二」「二十三」「百」「３」を数に。"""
    s = s.translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    if s.isdigit():
        return int(s)
    total, cur = 0, 0
    for ch in s:
        if ch in _KANJI:
            cur = cur * 10 + _KANJI[ch]
        elif ch in "十百":
            total += (cur or 1) * (10 if ch == "十" else 100)
            cur = 0
    return total + cur


def norm_num(main: str, suffix: str = "") -> str:
    """第三条の二 → '3_2'(e-Govの条番号と同じ形)。"""
    parts = [to_int(main)] + [to_int(x) for x in re.findall(rf"の({NUM})", suffix)]
    return "_".join(str(p) for p in parts)


CLAUSE = re.compile(rf"^(?:（[^）]*）\s*)?第({NUM})条((?:の{NUM})*)(?![第はがをにへとでも及又並若、，,・]|から|まで|また|または|並び|の規定|の定め|の適用|の例|の各号|のうち|のほか)")  # 「（契約の目的） 第1条…」の形も条とみなす
TRAILING_CAPTION = re.compile(r"^(第[0-9０-９〇一二三四五六七八九十百]+[章節編款].*?)\s+([（(][^）)]{1,40}[）)])$")
CHAPTER = re.compile(rf"^第({NUM})章")
SECTION_JP = re.compile(rf"^第({NUM})節")
_CAPTION_SHAPE = re.compile(r"^[（(][^）)]{1,40}[）)]$")     # 条の見出し語: 「（目的）」「(定義)」
# 改正履歴・注記は見出し語ではない: 「(平二五法二八·改称)」「(令三法三六·一部改正)」「(同 三年 五月一九日同 第 三七号)」「(法律第百五十三号)」
_AMENDMENT = re.compile(r"改正|改称|新設|削除|追加|[平令昭大明][元〇一二三四五六七八九十百0-9]+法|^[（(](?:同|平|令|昭|大|明)[ 　]?[〇一二三四五六七八九十百0-9元]|法律第|第[ 　]*[〇一二三四五六七八九十百0-9百]+[ 　]*号[）)]$|[·・ー]改|[〇一二三四五六七八九十百0-9]年.*[〇一二三四五六七八九十百0-9]月")  # 末尾: 日付(平成十四年十二月…)


class _Caption:
    @staticmethod
    def match(t):
        return _CAPTION_SHAPE.match(t) and not _AMENDMENT.search(t)


CAPTION = _Caption()
PSEUDO_HEAD = re.compile(rf"^第({NUM})([章節])[ 　]")  # 見出し記号なしの「第三章 …」「第一節 …」
SUBPARA = re.compile(r"^([0-9０-９]+)[　 ]")        # 項: 「２　この法律において…」
SUBITEM = re.compile(r"^([一二三四五六七八九十]+)[　 ]")  # 号: 「一　当該情報が…」
SECNUM = re.compile(r"^(\d+(?:\.\d+)*)\.?\s")
REQ_ID = re.compile(r"^(REQ-\d+)")


def mark_toc(blocks):
    """「目次」から「附則」まで(または最初の条まで)を目次の項目として印を付ける。
    目次の行は見出し・条・参照として扱わない(章番号が重複し、未解決の参照が大量に出るため)。"""
    in_toc = False
    for b in blocks:
        t = b["text"].strip() if "text" in b else ""
        if t.replace("　", "").replace(" ", "") == "目次":
            in_toc = True
            b["toc"] = True
            if b["type"] == "heading":
                b["type"] = "paragraph"
            continue
        if not in_toc:
            continue
        if b["type"] == "table":
            rows = b.get("rows") or []
            paged = [r for r in rows if r and re.fullmatch(r"\d{1,4}", r[-1].strip() or "x")]
            if rows and len(paged) / len(rows) >= 0.7:  # 目次の表: 最終列がページ番号
                b["toc"] = True
                continue
            in_toc = False  # 目次ではない表。ここで目次は終わり
            continue
        if b["type"] == "paragraph" and len(t) > 60 and "。" in t:
            in_toc = False  # 普通の長い文が出たら目次は終わり
            continue
        if CLAUSE.match(t) and re.match(rf"^第({NUM})条((?:の{NUM})*)[ 　]", t):
            in_toc = False  # 本文の最初の条
            continue
        b["toc"] = True
        if b["type"] == "heading":
            b["type"] = "paragraph"
        if t == "附則":
            in_toc = False


def build_structure(doc_id: str, blocks, pages=()):
    mark_toc(blocks)
    nodes = [{"id": doc_id, "type": "Document", "name": doc_id}]
    edges = []
    stack = [(0, doc_id)]  # (見出しレベル, node id)
    prev = None  # 読み順の直前ブロック
    cur_clause = None  # 直近の条。条の本文・表・箇条書きはここに属させる
    pending_caption = None  # 直前の条の見出し語(「（目的）」)。次の条に付ける
    for n, b in enumerate(blocks, 1):
        nid = f"{doc_id}#b{n:03d}"
        node = {"id": nid, "type": {"heading": "Section", "table": "Table", "list_item": "ListItem"}
                .get(b["type"], "Paragraph"), "text": b["text"], "order": n,
                "provenance": {"doc_id": doc_id, "block_id": nid,
                                "pages": [pg] if (pg := page_of(b.get("offset", -1), pages)) else None,
                                "span": {"start": b.get("offset"), "end": b.get("end")}}}
        if b["type"] == "table":
            if b.get("table_caption"):
                node["caption"] = b["table_caption"]  # <caption>「表 2-2 …(2/4)」
            node["rows"] = b["rows"]  # 行×列(rowspan展開済み)。下流(項目抽出など)で使う
        if b["text"].startswith("!["):
            node["type"] = "Figure"  # 図(CUが図中の文字を代替テキストとして本文に出す)。抽出・参照の対象にしない
        elif (fm := FUNC_DEF.search(b["text"])):
            node.update(function_id=fm.group(2), function_name=re.sub(r"^[0-9０-９]+[ 　.．]?", "", fm.group(1)).strip())
        if b["type"] == "heading":
            # 実CUは同じ種類の見出しでも # の数が揺れる(第1章は##、第2章は#)ため、番号体系から階層を決める
            if CHAPTER.match(b["text"]):
                b["level"] = 2
            elif SECTION_JP.match(b["text"]):
                b["level"] = 3
            elif CLAUSE.match(b["text"]):
                b["level"] = 4
            elif (sm := SECNUM.match(b["text"] + " ")):
                b["level"] = sm.group(1).count(".") + 2
            while stack[-1][0] >= b["level"]:
                stack.pop()
            ch = CHAPTER.match(b["text"])
            sj = SECTION_JP.match(b["text"])
            m = ch or sj or SECNUM.match(b["text"] + " ")
            node.update(level=b["level"], number=(str(to_int(m.group(1))) if (ch or sj) else (m.group(1) if m else None)),
                        kind="chapter" if ch else "section")
            cm = CLAUSE.match(b["text"])
            if cm:  # 実CUは「第1条」だけを見出しにして本文を別段落に分けることがある(実測で確認)
                node.update(type="Clause", number=norm_num(cm.group(1), cm.group(2)), kind="clause")
        elif not b.get("toc"):
            m = CLAUSE.match(b["text"])
            if m:
                node.update(type="Clause", number=norm_num(m.group(1), m.group(2)))
            m = REQ_ID.match(b["text"])
            if m:
                node.update(type="Requirement", number=m.group(1))
            if node["type"] == "Paragraph" and cur_clause:  # 条の下の項・号(法令・規程の階層)
                if (pm := SUBPARA.match(b["text"])):
                    node.update(type="Para", number=str(to_int(pm.group(1))))
                elif (im := SUBITEM.match(b["text"])):
                    node.update(type="Item", number=str(to_int(im.group(1))))
        if b.get("toc"):
            node["type"] = "TocEntry"
        elif b.get("caption"):
            node["type"] = "Caption"
            pending_caption = b["text"]
        elif node["type"] == "Clause":
            if pending_caption:
                node["caption"] = pending_caption
            pending_caption = None
        else:
            pending_caption = None
        nodes.append(node)
        # 実CUは「第1条」を見出しにし「第2条 …」は段落にする、のように揺れる。
        # 条はどちらでも章・節の直下に兄弟として並べ、条の本文・表は直近の条に属させる
        is_clause = node["type"] == "Clause"
        if node["type"] == "Caption":
            parent, cur_clause = stack[-1][1], None
        elif is_clause:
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
    (re.compile(rf"第({NUM})条((?:の{NUM})*)(?:第({NUM})項)?"), "clause"),  # 「第3条第1項」は第3条へ辺を張り、項番号は ref.paragraph に残す
    (re.compile(rf"第({NUM})章"), "chapter"),
    (re.compile(r"(\d+(?:\.\d+)+)\s*(?:を|に)?\s*参照"), "section"),
    (re.compile(r"\b(REQ-\d+)\b"), "requirement"),
    (re.compile(r"(別紙\s*\d+)"), "label"),
    (re.compile(r"((?:表|図)\s*\d+(?:[.\-－]\d+)*)"), "label"),
    (re.compile(r"機能\s*ID\s*([0-9]{7})"), "function"),
    (re.compile(r"(同条|同項)"), "same"),
    (re.compile(r"(前条|前項)"), "prev"),
    (re.compile(r"(次条|次項)"), "next"),
]
RANGE_REF = re.compile(rf"第({NUM})条\s*(?:から|〜|~|ないし)\s*第({NUM})条")
LAB = r"\d+(?:[.\-－]\d+)*"
LABEL_HEAD = re.compile(r"^(?:#+\s*)?((?:別紙|表|図)\s*\d+(?:[.\-－]\d+)*)")


def label_key(x):
    return re.sub(r"\s", "", x).replace("－", "-")


def resolve_references(nodes, edges, md=""):
    index = {}
    for n in nodes:
        if n.get("caption_of"):
            continue  # 図のキャプション段落は、図(Figure)の方を参照先にする
        lm = LABEL_HEAD.match(n.get("text", "")) or (LABEL_HEAD.match(n["caption"]) if n["type"] == "Figure" and n.get("caption") else None) or (LABEL_HEAD.match(n["caption"]) if n["type"] == "Table" and n.get("caption") else None)
        if lm:
            index[("label", label_key(lm.group(1)))] = n["id"]
        if n.get("function_id"):
            index[("function", n["function_id"])] = n["id"]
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
        if n["type"] in ("Document", "Table", "TocEntry", "Figure"):
            continue
        for m in RANGE_REF.finditer(text):  # 「第2条から第5条」→ 範囲内に実在する条すべてへ
            a, b = to_int(m.group(1)), to_int(m.group(2))
            for x in nodes:
                if x["type"] == "Clause" and a <= int(x["number"].split("_")[0]) <= b and x["id"] != n["id"]:
                    edges.append(edge(n["id"], x["id"], "REFERS_TO", "rule", "resolved", n["id"],
                                      ref={"matched": m.group(0), "range": [a, b], "span": abs_span(n, m.group(0))}))
        for rx, kind in REF_PATTERNS:
            for m in rx.finditer(text):
                if kind == "clause":
                    key = norm_num(m.group(1), m.group(2) or "")
                elif kind == "chapter":
                    key = str(to_int(m.group(1)))
                elif kind == "label":
                    key = label_key(m.group(1))
                else:
                    key = m.group(1)
                hm = CLAUSE.match(text)
                if kind == "clause" and hm and n.get("number") == key and m.start() == hm.start(1) - 1:
                    continue  # 自分自身の見出し番号(「第1条 …」「（目的） 第1条…」の先頭)は参照ではない
                if n.get("number") == key and kind == "requirement" and text.startswith(m.group(0)):
                    continue
                if kind == "label" and LABEL_HEAD.match(text) and label_key(LABEL_HEAD.match(text).group(1)) == key:
                    continue  # 見出し(キャプション)自身
                if kind == "prev":
                    # 直前の条(Clause)を相対参照として解決する。条でなければ未解決
                    prior = [x for x in nodes if x["type"] == "Clause" and x.get("order", 0) < n.get("order", 0)]
                    target = prior[-1]["id"] if prior else None
                elif kind == "same":
                    # 「同条」「同項」: 同じ文の中で直前に出た第N条。無ければ、その文が属する条
                    before = list(re.finditer(rf"第({NUM})条((?:の{NUM})*)", text[:m.start()]))
                    if before:
                        target = index.get(("clause", norm_num(before[-1].group(1), before[-1].group(2) or "")))
                    elif n["type"] == "Clause":
                        target = n["id"]
                    else:
                        prior = [x for x in nodes if x["type"] == "Clause" and x.get("order", 0) < n.get("order", 0)]
                        target = prior[-1]["id"] if prior else None
                elif kind == "next":
                    after = [x for x in nodes if x["type"] == "Clause" and x.get("order", 0) > n.get("order", 0)]
                    target = after[0]["id"] if after else None
                else:
                    target = index.get((kind, key))
                ev = {"matched": m.group(0), "span": abs_span(n, m.group(0))}
                if kind == "clause" and m.group(3):
                    ev["paragraph"] = to_int(m.group(3))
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


FUNC_DEF = re.compile(r"(.{2,60}?)\s*[（(]\s*機能\s*ID\s*([0-9]{7})\s*[）)]")  # 「…情報受信(機能 ID 0310003)」


FIELD_HEADERS = {"型": "data_type", "必須": "required", "備考": "note", "桁数": "length",
                 "データ型": "data_type", "説明": "note", "データ項目ID": "item_id", "項目ID": "item_id",
                 "繰り返し": "repeat", "連携頻度": "frequency", "データ集合名": "dataset"}


def link_figure_captions(nodes, edges):
    """図(Figure)の直前または直後の段落が「図 N-N …」なら、それを図のキャプションにする。"""
    ordered = sorted((n for n in nodes if n.get("order")), key=lambda n: n["order"])
    for i, n in enumerate(ordered):
        if n["type"] != "Figure":
            continue
        for j in (i - 1, i + 1):
            if 0 <= j < len(ordered) and ordered[j]["type"] in ("Paragraph", "Caption") and re.match(rf"図\s*{LAB}", ordered[j]["text"]):
                n["caption"] = ordered[j]["text"]
                ordered[j]["caption_of"] = n["id"]
                edges.append(edge(n["id"], ordered[j]["id"], "HAS_CAPTION", "rule", "resolved", n["id"]))
                break


def link_continuations(doc_id, nodes, edges):
    """ページをまたいだ表: キャプションが同じ(「(2/4)」を除く)か、見出し行が同じ表を、直前の表の続きとして結ぶ。
    CUはページごとに別の表として返す。結合はせず CONTINUES で結ぶ(元の分割を残す)。"""
    prev = None
    norm = lambda c: re.sub(r"\s*[（(]\d+/\d+[）)]\s*$", "", c or "").strip()
    for n in [n for n in nodes if n["type"] == "Table"]:
        if prev and n.get("rows") and prev.get("rows"):
            same_cap = n.get("caption") and norm(n["caption"]) == norm(prev.get("caption"))
            same_hdr = n["rows"][0] == prev["rows"][0] and len(n["rows"][0]) >= 3
            pn = (n.get("provenance") or {}).get("pages"); pp = (prev.get("provenance") or {}).get("pages")
            adjacent = pn and pp and pn[0] == pp[-1] + 1
            if (same_cap or same_hdr) and adjacent:
                edges.append(edge(n["id"], prev["id"], "CONTINUES", "rule", "resolved", n["id"]))
                n["continued_from"] = prev["id"]
        prev = n


def link_fields(doc_id, nodes, edges):
    """「項目名」で終わる列名を持つ表(項目定義書・連携仕様)から、項目(Field)ノードを作る。
    見出し行は先頭とは限らず(Excelはタイトル行が上にある)、<th>でなく<td>のこともある。"""
    for n in [n for n in nodes if n["type"] == "Table" and n.get("rows")]:
        rows = n["rows"]
        hi = next((i for i, r in enumerate(rows[:15]) if any(c.endswith("項目名") for c in r)), None)
        if hi is None:
            continue
        hdr = rows[hi]
        ni = next(i for i, c in enumerate(hdr) if c.endswith("項目名"))
        seen = set()
        for r in rows[hi + 1:]:
            if len(r) <= ni or not r[ni] or r[ni] in ("-", "―"):
                continue
            attrs = {FIELD_HEADERS[h]: r[i] for i, h in enumerate(hdr) if h in FIELD_HEADERS and i < len(r)}
            key = attrs.get("item_id") or r[ni]
            fid = f"{doc_id}#field:{key}"
            if fid in seen:  # 同じ項目が複数行(枝番や結合の展開)に出る場合は1件にする
                continue
            seen.add(fid)
            nodes.append({"id": fid, "type": "Field", "name": r[ni], **attrs, "provenance": dict(n["provenance"])})
            edges.append(edge(n["id"], fid, "DEFINES_FIELD", "rule", "resolved", n["id"]))


INLINE_DEF = re.compile(r"(?:以下|以下単に)「([^」]{1,20})」(?:と|という|と総称)")
TERM_HEAD = re.compile(r"^(?:#+\s*)?([0-9０-９]{1,3})[ 　]+([^\s。、]{1,25})$")  # 「1 本件ソフトウェア」(定義条の用語行)


def collect_defined_terms(doc_id, nodes, edges):
    """契約書・規程の定義語を拾う。
    (1) 定義条(見出し語か本文に「定義」)の下の、番号付きの「用語」行と、その直後の定義文
    (2) 本文中の「(以下「甲」という。)」「(以下「本契約」という。)」(定義の対象は直前の語句)
    実CUは(1)の用語行を見出し(###)にしたり普通の行にしたりと不揃いなので、どちらも拾う。"""
    terms, seen = [], set()
    in_def = None
    order = [n for n in nodes if n.get("order")]
    order.sort(key=lambda n: n["order"])
    for idx, n in enumerate(order):
        if n["type"] == "Clause":
            in_def = n if ("定義" in (n.get("caption") or "") or "定義" in n["text"][:30]) else None
            continue
        if n["type"] in ("Section", "Paragraph") and in_def is not None:
            m = TERM_HEAD.match(n["text"].strip())
            if m and "。" not in n["text"]:
                nxt = next((x for x in order[idx + 1:idx + 3] if x["type"] == "Paragraph"), None)
                tid = f"{doc_id}#term:{m.group(2)}"
                if tid not in seen:
                    seen.add(tid)
                    nodes.append({"id": tid, "type": "Term", "name": m.group(2), "definition": nxt["text"] if nxt else None,
                                  "provenance": dict(n["provenance"])})
                    edges.append(edge(in_def["id"], tid, "DEFINES", "rule", "resolved", n["id"]))
                    terms.append((m.group(2), tid))
    for n in order:
        if n["type"] not in ("Paragraph", "Clause"):
            continue
        for m in INLINE_DEF.finditer(n["text"]):
            name = m.group(1)
            tid = f"{doc_id}#term:{name}"
            if tid in seen:
                continue
            seen.add(tid)
            before = n["text"][:m.start()].rstrip("(（ ").rstrip()
            cut = max(before.rfind(x) + len(x) for x in ("。)", "。）", "」という。)", "、", "。", "：", ":") if x in before) if any(
                x in before for x in ("。)", "。）", "、", "。")) else 0
            definition = re.sub(r"^(?:と|を|は|が)\s*", "", before[cut:].strip())
            nodes.append({"id": tid, "type": "Term", "name": name, "definition": definition[-60:], "inline": True,
                          "provenance": dict(n["provenance"])})
            edges.append(edge(n["id"], tid, "DEFINES", "rule", "resolved", n["id"]))
            terms.append((name, tid))
    return terms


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
    link_continuations(doc_id, nodes, edges)
    # 項目名(4文字以上)が本文に出たら USES_FIELD(短い項目名は誤検出しやすいので対象外。人の確認待ちにする)
    fields = [(f["name"], f["id"]) for f in nodes if f["type"] == "Field" and len(f["name"]) >= 4]
    for n in list(nodes):
        if n["type"] in ("Document", "Table", "Term", "Field", "TocEntry", "Figure") or "text" not in n:
            continue
        for name, fid in fields:
            if name in n["text"]:
                edges.append(edge(n["id"], fid, "USES_FIELD", "rule", "unverified", n["id"]))
    terms += collect_defined_terms(doc_id, nodes, edges)
    for n in list(nodes):
        if n["type"] in ("Document", "Table", "Term", "Field", "TocEntry", "Figure") or "text" not in n:
            continue
        hits = []
        for name, tid in terms:
            # 1文字の語(甲・乙)は、漢字に挟まれた別の語の一部を拾わないようにする
            pat = rf"(?<![一-鿿]){re.escape(name)}(?![一-鿿])" if len(name) == 1 else re.escape(name)
            for m in re.finditer(pat, n["text"]):
                hits.append((m.start(), m.end(), name, tid))
        # 長い語を優先: 他の語の範囲に完全に含まれる合致は捨てる(「要件定義書」の中の「要件定義」)
        hits = [h for h in hits if not any(o is not h and o[0] <= h[0] and h[1] <= o[1] and (o[1] - o[0]) > (h[1] - h[0]) for o in hits)]
        defined_here = {e["target"] for e in edges if e["type"] == "DEFINES" and e["evidence"]["block_id"] == n["id"]}
        for tid in dict.fromkeys(h[3] for h in hits):
            if tid not in defined_here and tid != n["id"]:  # その語を定義している行自身は使用としない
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
    md, pages, mime = load_markdown(path)
    furigana = detect_furigana(md)  # ふりがな付きExcelのみ、読みを除く
    blocks = parse_blocks(md, furigana=furigana)
    nodes, edges = build_structure(doc_id, blocks, pages)
    by_id = {f"{doc_id}#b{n:03d}": b for n, b in enumerate(blocks, 1)}
    link_figure_captions(nodes, edges)
    attach_regions(nodes, load_regions(path))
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
