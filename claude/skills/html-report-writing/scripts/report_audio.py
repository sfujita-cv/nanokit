#!/usr/bin/env python3
"""HTML レポートに、Gemini Notebook（旧 NotebookLM）の音声解説を作って埋め込む。

html-report-writing のどのスターター (調査報告型、汎用型、議論ログ型) から作ったレポートにも使える。
本文 (題目から、参考文献や生成の記録の手前まで) をテキストにしてノートブックへ入れ、既定の形式・短めの長さ・日本語で
音声解説を作り、レポートと同じ場所の assets/<レポート名>-audio.m4a に保存して、
レポートの <!-- report-audio:start --> と <!-- report-audio:end --> の間へ再生欄を書き込む。
何度実行しても再生欄は 1 つのまま差し替わる。作業用のノートブックは最後に消す。

使い方:
    report_audio.py docs/2026-12-05_topic.html            # 作って埋め込む
    report_audio.py docs/2026-12-05_topic.html --dry-run  # 送る本文を表示するだけ (通信しない)
    report_audio.py docs/2026-12-05_topic.html --audio docs/assets/x.m4a  # 手元の音声を埋め込むだけ

ログインは `notebooklm -p report-audio login --browser chrome` で本人が仕事用アカウントで行う。
"""

from __future__ import annotations

import argparse
import html
import json
import re
import subprocess
import sys
import tempfile
from html.parser import HTMLParser
from pathlib import Path

DEFAULT_PROFILE = "report-audio"
START = "<!-- report-audio:start -->"
END = "<!-- report-audio:end -->"
# テンプレートの CSS が入る前に作ったレポートへ足す CSS。どのスターターにも当てられるよう自分の中だけで閉じている。
CSS = (
    ".audio-summary{margin:28px 0;display:flex;flex-direction:column;gap:8px}\n"
    ".audio-summary audio{width:100%;max-width:560px;color-scheme:light dark}\n"
    ".audio-summary .lbl{font-size:12px;letter-spacing:.12em;color:var(--muted,#666)}\n"
    ".audio-summary .cap{font-size:14px;line-height:1.7}\n"
    "@media print{.audio-summary{display:none!important}}\n"
)
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
BLOCK = {"p", "div", "li", "tr", "dt", "dd", "figcaption", "caption", "section", "h1", "h2", "h3", "h4", "blockquote", "pre"}
SKIP_TAGS = {"script", "style", "footer", "audio", "svg", "button", "nav"}
SKIP_IDS = {"toc-panel", "cite-card"}
SKIP_CLASSES = {"meta", "screen-only", "audio-summary", "note", "cite"}
STOP_IDS = {"sec-gen", "refs"}  # 生成の記録 (調査報告型) か参考文献 (汎用型と議論ログ型) から後は送らない


class ReportText(HTMLParser):
    """レポートの HTML から、耳で聞かせる本文だけを Markdown 風のテキストにする."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip_depth = 0  # 読み飛ばし中の要素の入れ子の深さ
        self.stopped = False
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        if tag == "title":
            self._in_title = True
        if self.stopped or tag in VOID:
            if tag == "br" and not self.skip_depth:
                self.out.append("\n")
            return
        if self.skip_depth:
            self.skip_depth += 1
            return
        if a.get("id") in STOP_IDS:
            self.stopped = True
            return
        classes = set((a.get("class") or "").split())
        if tag in SKIP_TAGS or a.get("id") in SKIP_IDS or classes & SKIP_CLASSES or "popover" in a:
            self.skip_depth = 1
            return
        if tag in BLOCK:
            self.out.append("\n")
        if tag == "h1":
            self.out.append("# ")
        elif tag == "h2":
            self.out.append("\n## ")
        elif tag == "h3":
            self.out.append("\n### ")
        elif tag == "li":
            self.out.append("- ")
        elif tag in {"td", "th"}:
            self.out.append(" | ")

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        if self.stopped or tag in VOID:
            return
        if self.skip_depth:
            self.skip_depth -= 1
            return
        if tag in BLOCK:
            self.out.append("\n")
        elif tag == "span" and self.out and self.out[-1].strip().isdigit():
            self.out.append(" ")  # 節番号 <span class="n">2</span> と見出しの間

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
            return
        if self.stopped or self.skip_depth:
            return
        self.out.append(data)

    def text(self) -> str:
        t = "".join(self.out)
        t = re.sub(r"[🟢🟡🔴]\s*[高中低]|❓\s*要確認", "", t)  # 確信度の記号は耳で聞いても意味が無い
        t = re.sub(r"\[[\s;；、,]*\]", "", t)  # 出典のリンクを抜いた後に残る括弧
        t = re.sub(r"[ \t　]+", " ", t)
        t = re.sub(r" *\n *", "\n", t)
        t = re.sub(r"\n{3,}", "\n\n", t)
        return t.strip() + "\n"


def extract(report: Path) -> tuple[str, str]:
    p = ReportText()
    p.feed(report.read_text(encoding="utf-8"))
    title = html.unescape(p.title).strip() or report.stem
    return title, p.text()


def nlm(profile: str, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    cmd = ["notebooklm", "-p", profile, *args]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if check and r.returncode != 0:
        sys.exit(f"失敗: {' '.join(cmd)}\n{r.stdout}{r.stderr}")
    return r


def nlm_json(profile: str, *args: str) -> dict:
    out = nlm(profile, *args, "--json").stdout
    return json.loads(out[out.index("{"):])


def generate(report: Path, text: str, title: str, profile: str, dest: Path, keep: bool) -> None:
    auth = nlm(profile, "auth", "check", "--test", "--passive", check=False)
    if auth.returncode != 0:
        sys.exit(
            f"プロファイル {profile} にログインしていません。仕事用のアカウントで次を実行してから、もう一度実行してください。\n"
            f"  notebooklm -p {profile} login --browser chrome"
        )
    nb = nlm_json(profile, "create", f"音声: {title}")["notebook"]["id"]
    try:
        with tempfile.TemporaryDirectory() as d:
            src_file = Path(d).resolve() / f"{report.stem}.txt"  # macOS の /var は /private/var への symlink で、CLI が拒む
            src_file.write_text(text, encoding="utf-8")
            src = nlm_json(profile, "source", "add", str(src_file), "-n", nb, "--type", "file", "--title", title)["source"]["id"]
        nlm(profile, "source", "wait", src, "-n", nb, "--timeout", "300")
        # 既定の形式 (deep-dive) のまま、長さだけ短めにする。指示文は渡さない。
        nlm(profile, "generate", "audio", "-n", nb, "--length", "short", "--language", "ja", "--wait", "--timeout", "1800", "--retry", "2")
        dest.parent.mkdir(parents=True, exist_ok=True)
        nlm(profile, "download", "audio", "-n", nb, "--force", str(dest))
    finally:
        if not keep:
            nlm(profile, "delete", "-n", nb, "-y", check=False)


def minutes(audio: Path) -> int:
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(audio)],
        capture_output=True, text=True, check=True,
    )
    return max(1, round(float(r.stdout.strip()) / 60))


def embed(report: Path, audio: Path) -> None:
    rel = audio.resolve().relative_to(report.resolve().parent).as_posix()
    block = (
        f"{START}\n"
        '  <section class="audio-summary screen-only" aria-label="音声の要約">\n'
        '    <span class="lbl">音声の要約</span>\n'
        f'    <audio controls preload="metadata" src="{html.escape(rel)}"></audio>\n'
        f'    <div class="cap">本稿を Gemini Notebook の音声解説（短め）にかけて自動で作った、二人の話し手による約 {minutes(audio)} 分の要約。'
        "聞き流し用なので、数字や結論が本文と食い違うときは本文を正とする。</div>\n"
        "  </section>\n"
        f"  {END}"
    )
    doc = report.read_text(encoding="utf-8")
    if START in doc and END in doc:
        doc = re.sub(re.escape(START) + r".*?" + re.escape(END), lambda _: block, doc, count=1, flags=re.S)
    else:  # 置き場所の印が無い古いレポートは、要旨 (調査報告型) か TL;DR (汎用型と議論ログ型) の直後に足す
        m = re.search(r'<section class="abstract">.*?</section>', doc, flags=re.S) or re.search(
            r'<section id="tldr">.*?</section>', doc, flags=re.S
        )
        if not m:
            sys.exit("置き場所の印も、要旨や TL;DR の節も見つかりません。")
        doc = doc[: m.end()] + "\n\n  " + block + doc[m.end():]
    if not re.search(r"\.audio-summary\s*\{", doc):  # テンプレートに再生欄の CSS が入る前に作ったレポート
        doc = doc.replace("</style>", CSS + "</style>", 1)
    report.write_text(doc, encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("report", type=Path, help="html-report-writing で作ったレポートの HTML")
    ap.add_argument("--profile", default=DEFAULT_PROFILE, help=f"notebooklm のプロファイル (既定 {DEFAULT_PROFILE})")
    ap.add_argument("--audio", type=Path, help="作らずに、この音声ファイルを埋め込むだけにする")
    ap.add_argument("--dry-run", action="store_true", help="送る本文を表示して終わる。通信しない")
    ap.add_argument("--keep-notebook", action="store_true", help="作業用のノートブックを消さずに残す")
    a = ap.parse_args()

    report = a.report.resolve()
    title, text = extract(report)
    if a.dry_run:
        print(f"題: {title}\n{len(text)} 文字\n\n{text}")
        return
    audio = a.audio.resolve() if a.audio else report.parent / "assets" / f"{report.stem}-audio.m4a"
    if not a.audio:
        generate(report, text, title, a.profile, audio, a.keep_notebook)
    embed(report, audio)
    print(f"埋め込みました: {audio}")


if __name__ == "__main__":
    main()
