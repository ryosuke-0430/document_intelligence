#!/usr/bin/env python3
"""リポジトリ直下の NN_*.md を、1枚のHTML(view/index.html)にまとめる。

- 外部のCDN・フォント・画像に依存しない(社内ネットでもそのまま開ける)。
- 必要なライブラリ: markdown  (pip install markdown)
- 使い方:  python tools/build_html.py
"""
import datetime as dt
import html
import re
import sys
from pathlib import Path

import markdown

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "view" / "index.html"

# 一覧に出す一言説明(ファイル番号 → 説明)。なければ空欄。
DESCRIPTIONS = {
    "01": "要件・ユースケースの初期整理と、技術調査の初版",
    "02": "役割別のユースケース(参考)",
    "03": "文書の型(T1〜T7)と、型ごとに取り出したい形",
    "04": "到達度の物差し(L0〜L3)。検証で「どこまで届いたか」を言うための基準",
    "05": "ストーリー(I want / so that)と受け入れ条件、第1リリースの合格ライン案",
    "06": "技術調査の全体像(商用・OSS・図/地図/図面)と、候補の絞り込み",
    "07": "実測計画(候補、サンプル、進め方、判断の目安)",
    "08": "出力スキーマ案(blocks / chunks / 権限欄 / 追跡)",
    "09": "実測の記録シート(結果表、失敗ログ、確認欄)",
    "10": "Content Understanding の公式仕様メモ(制限、言語、料金、提供状態)",
    "11": "アナライザカタログ(92件)と、SDKでの組み方",
    "12": "実測手順(社内端末で実施)",
    "13": "実測前の追加調査結果(SDKの食い違い、データの扱い、Document Intelligence、OSSのオフライン運用)",
    "14": "OSS試行メモ(NDLOCR-Lite と Docling を設計用PCで実行した結果と比較)",
    "15": "文書グラフ化の調査と試作(スパイク。構造層・参照層・LLM抽出)",
    "16": "評価用文書の候補と入手状況(公開文書での評価結果を含む)",
    "17": "サーバ・Webアプリ化を前提とした候補の優先順位(OSSの性能・精度の実測を含む)",
    "18": "OSS(Docling・NDLOCR-Lite)のセキュリティ確認(通信・脆弱性・モデル・持ち込みの対応)",
}


def slugify_factory(prefix: str):
    def _slug(value, sep):
        s = re.sub(r"[^\w\- ]", "", value, flags=re.UNICODE).strip().replace(" ", sep)
        return f"{prefix}-{s}" if s else prefix
    return _slug


def convert(md_text: str, doc_id: str):
    md = markdown.Markdown(
        extensions=["tables", "fenced_code", "toc", "sane_lists"],
        extension_configs={"toc": {"slugify": slugify_factory(doc_id), "toc_depth": "2"}},
    )
    body = md.convert(md_text)
    toc_tokens = md.toc_tokens  # [{level, id, name, children}]
    # 後処理
    body = body.replace("<table>", '<div class="tw"><table>').replace("</table>", "</table></div>")
    body = re.sub(r"<li>\[ \]\s*", '<li class="task"><input type="checkbox" disabled> ', body)
    body = re.sub(r"<li>\[[xX]\]\s*", '<li class="task"><input type="checkbox" checked disabled> ', body)
    body = re.sub(r"~~(.+?)~~", r"<del>\1</del>", body)
    # 文書間リンク(NN_xxx.md → #doc-NN)
    body = re.sub(r'href="(\d\d)_[^"]*\.md"', r'href="#doc-\1"', body)
    return body, toc_tokens


def first_h1(md_text: str, fallback: str) -> str:
    m = re.search(r"^#\s+(.+)$", md_text, re.MULTILINE)
    return m.group(1).strip() if m else fallback


CSS = """
:root{--bg:#fbfbfa;--fg:#1f2328;--muted:#656d76;--line:#d8dee4;--panel:#f3f4f2;--accent:#1f6feb;--code:#eef0ee;--warn:#9a6700;
--nav-w:280px}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){--bg:#14161a;--fg:#e6e8ea;--muted:#9aa4ae;--line:#2d333b;--panel:#1b1f24;--accent:#58a6ff;--code:#222831;--warn:#d29922}}
:root[data-theme="dark"]{--bg:#14161a;--fg:#e6e8ea;--muted:#9aa4ae;--line:#2d333b;--panel:#1b1f24;--accent:#58a6ff;--code:#222831;--warn:#d29922}
*{box-sizing:border-box}
html{scroll-behavior:smooth;scroll-padding-top:16px}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.8 "Yu Gothic UI","Meiryo UI","Hiragino Sans","Noto Sans JP",system-ui,sans-serif}
a{color:var(--accent)}
.layout{display:flex;min-height:100vh}
nav.side{position:sticky;top:0;align-self:flex-start;width:var(--nav-w);height:100vh;overflow:auto;padding:20px 14px;border-right:1px solid var(--line);background:var(--panel);flex:none}
nav.side h1{font-size:15px;margin:0 0 4px;line-height:1.5}
nav.side .gen{font-size:12px;color:var(--muted);margin-bottom:14px}
nav.side ol{list-style:none;margin:0;padding:0}
nav.side > ol > li{margin:2px 0}
nav.side a{display:block;padding:5px 8px;border-radius:6px;text-decoration:none;color:var(--fg);font-size:13.5px;line-height:1.5}
nav.side a:hover{background:var(--line)}
nav.side a.active{background:var(--accent);color:#fff}
nav.side details > summary{cursor:pointer;list-style:none}
nav.side details > summary::-webkit-details-marker{display:none}
nav.side ol ol{margin:2px 0 6px 14px;border-left:1px solid var(--line)}
nav.side ol ol a{font-size:12.5px;color:var(--muted);padding:3px 8px}
.tools{margin:0 0 12px;display:flex;gap:6px;flex-wrap:wrap}
.tools button{font:inherit;font-size:12px;padding:3px 9px;border:1px solid var(--line);border-radius:6px;background:var(--bg);color:var(--fg);cursor:pointer}
main{flex:1;min-width:0;padding:32px 40px 80px}
.wrap{max-width:960px;margin:0 auto}
section.doc{padding-top:8px;margin-bottom:64px;border-top:3px solid var(--line)}
section.doc:first-of-type{border-top:0}
.docno{display:inline-block;font-size:12px;color:var(--muted);border:1px solid var(--line);border-radius:999px;padding:0 10px;margin-top:20px}
h1,h2,h3,h4{line-height:1.45}
h1{font-size:26px;margin:.4em 0 .6em}
h2{font-size:20px;margin:2em 0 .6em;padding-bottom:6px;border-bottom:1px solid var(--line)}
h3{font-size:16.5px;margin:1.6em 0 .4em}
h4{font-size:15px}
p,li{overflow-wrap:anywhere}
code{background:var(--code);padding:1px 5px;border-radius:4px;font:13px/1.6 ui-monospace,Consolas,"Courier New",monospace}
pre{background:var(--code);padding:12px 14px;border-radius:8px;overflow:auto;line-height:1.55}
pre code{background:none;padding:0;white-space:pre}
.tw{overflow-x:auto;margin:12px 0;border:1px solid var(--line);border-radius:8px}
table{border-collapse:collapse;width:100%;font-size:13.5px;line-height:1.6}
th,td{padding:7px 10px;border-bottom:1px solid var(--line);border-right:1px solid var(--line);vertical-align:top;text-align:left;min-width:3em}
th:last-child,td:last-child{border-right:0}
tr:last-child td{border-bottom:0}
th{background:var(--panel);white-space:nowrap}
blockquote{margin:12px 0;padding:6px 14px;border-left:4px solid var(--accent);background:var(--panel);color:var(--fg)}
blockquote p{margin:.4em 0}
li.task{list-style:none;margin-left:-1.2em}
del{color:var(--muted)}
.index td:first-child{white-space:nowrap}
.note{color:var(--muted);font-size:13px}
@media (max-width:860px){.layout{display:block}nav.side{position:static;width:auto;height:auto;border-right:0;border-bottom:1px solid var(--line)}main{padding:20px 16px 60px}}
@media print{nav.side,.tools{display:none}main{padding:0}.layout{display:block}section.doc{page-break-before:always;border-top:0}section.doc:first-of-type{page-break-before:auto}}
"""

JS = """
(function(){
  var links=[].slice.call(document.querySelectorAll('nav.side a[data-doc]'));
  var secs=[].slice.call(document.querySelectorAll('section.doc'));
  if('IntersectionObserver' in window){
    var io=new IntersectionObserver(function(es){
      es.forEach(function(e){ if(e.isIntersecting){
        links.forEach(function(a){a.classList.toggle('active',a.getAttribute('data-doc')===e.target.id)});
      }});
    },{rootMargin:'-10% 0px -80% 0px'});
    secs.forEach(function(s){io.observe(s)});
  }
  var root=document.documentElement;
  try{var t=localStorage.getItem('theme'); if(t) root.setAttribute('data-theme',t);}catch(e){}
  var tb=document.getElementById('toggleTheme');
  if(tb) tb.onclick=function(){
    var cur=root.getAttribute('data-theme');
    var dark=(cur==='dark')||(!cur&&window.matchMedia('(prefers-color-scheme:dark)').matches);
    var next=dark?'light':'dark'; root.setAttribute('data-theme',next);
    try{localStorage.setItem('theme',next);}catch(e){}
  };
  var open=document.getElementById('openAll'), close=document.getElementById('closeAll');
  if(open) open.onclick=function(){document.querySelectorAll('nav.side details').forEach(function(d){d.open=true})};
  if(close) close.onclick=function(){document.querySelectorAll('nav.side details').forEach(function(d){d.open=false})};
})();
"""


def build():
    files = sorted(ROOT.glob("[0-9][0-9]_*.md"))
    if not files:
        sys.exit("NN_*.md が見つかりません。")

    docs = []
    for f in files:
        no = f.name[:2]
        text = f.read_text(encoding="utf-8")
        body, toc = convert(text, f"d{no}")
        docs.append({"no": no, "file": f.name, "title": first_h1(text, f.stem), "body": body, "toc": toc})

    # サイドバー
    nav = []
    for d in docs:
        subs = "".join(
            f'<li><a href="#{t["id"]}">{html.escape(t["name"])}</a></li>' for t in d["toc"][0].get("children", [])
        ) if d["toc"] else ""
        if subs:
            nav.append(
                f'<li><details><summary><a href="#doc-{d["no"]}" data-doc="doc-{d["no"]}">'
                f'{d["no"]} {html.escape(d["title"])}</a></summary><ol>{subs}</ol></details></li>'
            )
        else:
            nav.append(f'<li><a href="#doc-{d["no"]}" data-doc="doc-{d["no"]}">{d["no"]} {html.escape(d["title"])}</a></li>')

    # 一覧
    idx_rows = "".join(
        f'<tr><td><a href="#doc-{d["no"]}">{d["no"]}</a></td><td><a href="#doc-{d["no"]}">{html.escape(d["title"])}</a></td>'
        f'<td>{html.escape(DESCRIPTIONS.get(d["no"], ""))}</td></tr>'
        for d in docs
    )
    index_html = (
        '<section class="doc" id="top"><h1>設計・検討資料(一覧)</h1>'
        '<p class="note">リポジトリの Markdown(NN_*.md)を1ページにまとめたものです。元は Markdown で、このHTMLは自動生成です。'
        '内容を直すときは Markdown を直して、<code>python tools/build_html.py</code> で作り直してください。</p>'
        '<div class="tw index"><table><thead><tr><th>No.</th><th>資料</th><th>内容</th></tr></thead>'
        f"<tbody>{idx_rows}</tbody></table></div></section>"
    )

    sections = "".join(
        f'<section class="doc" id="doc-{d["no"]}"><span class="docno">{d["no"]}_ {html.escape(d["file"][3:])}</span>{d["body"]}</section>'
        for d in docs
    )

    today = dt.date.today().isoformat()
    page = f"""<!doctype html>
<html lang="ja">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>AIレディーデータ 前処理の設計・検討資料</title>
<style>{CSS}</style>
</head>
<body>
<div class="layout">
<nav class="side">
<h1>AIレディーデータ<br>前処理の設計・検討資料</h1>
<div class="gen">生成: {today} / {len(docs)}資料</div>
<div class="tools"><button id="openAll" type="button">すべて開く</button><button id="closeAll" type="button">閉じる</button><button id="toggleTheme" type="button">明暗</button></div>
<ol><li><a href="#top">一覧</a></li>{"".join(nav)}</ol>
</nav>
<main><div class="wrap">
{index_html}
{sections}
</div></main>
</div>
<script>{JS}</script>
</body>
</html>
"""
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(page, encoding="utf-8")
    print(f"生成: {OUT}  ({len(docs)} 資料, {len(page) // 1024} KB)")


if __name__ == "__main__":
    build()
