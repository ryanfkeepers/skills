#!/usr/bin/env python3
"""Render a visualize-pr-review spec into a tabbed page for a human reviewing a pull request.

Usage:
  build.py --spec <spec.json> [--out-dir DIR] [--slug NAME] [--verify]

Same shell as visualize-changes, visualize-design and visualize-bug (shared/viz-shell): same
layout, settings, links, hotkeys and outputs. The spec is the output of review-stack's compose
step. Two block types are its own: `roster` (every reviewer and how it ended, in the overview)
and `findings` (one reviewer's findings as cards). Standalone mermaid diagrams, design
decisions and failure models are switched off; they do not fit a review. A finding's
`explanation` is the one place a review uses the IF/THEN/was shape of a failure model. Its
`source` snippet and its `details` are the only places on any viz page where multi-line text is
allowed; `details` takes a small markdown subset (see block_md), mermaid fences included.

Writes <slug>.html (standalone) and <slug>.artifact.html (Artifact fragment).
See ../SKILL.md for the spec format.
"""
import argparse
import json
import os
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "shared" / "viz-shell"))

from shell import (  # noqa: E402
    Page,
    SpecError,
    assemble,
    esc,
    open_under_base,
    output_slug,
    sentences,
    slug_ok,
    verify,
)

SEVERITIES = ("alarm", "worry", "bother", "nit")
SEVERITY_BADGE = {"alarm": "del", "worry": "mod", "bother": "bother", "nit": "legacy"}
VERDICTS = ("confirmed", "partly", "unproven", "refuted")
VERDICT_BADGE = {"confirmed": "add", "partly": "mod", "unproven": "legacy", "refuted": "del"}
VERDICT_LABEL = {"partly": "partly confirmed"}
CAUSES = {"incorrect": "incorrect", "incomplete": "incomplete", "out_of_scope": "out of scope", "by_design": "by design", "other": "other"}
LOCATIONS = ("verified", "adjusted", "unverified")
STATUSES = ("done", "failed", "not_applicable")
SIDES = ("new", "old")
FINDING_FIELDS = {
    "id", "agent", "source", "sourcefile", "line", "lineEnd", "side", "explanation", "details", "suggestion",
    "evidence", "severity", "link", "location", "verdict", "reason", "cause", "also_found_by", "hunk", "why",
    "test", "about_comment",
}
ROW_KINDS = {"add": "+", "del": "-", "ctx": " "}
MAX_HUNK_ROWS = 24
CONTEXT_NOTE = "Unchanged code, not part of this PR's diff"
PR_FIELDS = {"title", "url", "number", "author", "base", "head", "head_sha", "files", "additions", "deletions"}
MAX_EXPLANATION_SENTENCES = 1
MAX_DETAILS_SENTENCES = 10
EXPLANATION_KEYS = ("if", "then", "was")
MAX_WHY_WORDS = 10
MAX_SOURCE_LINES = 6

PR_LEGEND = [
    ("Severity", [
        ('<span class="vc-badge del">alarm</span>', "definite bugs, or would put data or users at risk"),
        ('<span class="vc-badge mod">worry</span>', "potential bugs or misbehavior in edge cases"),
        ('<span class="vc-badge bother">bother</span>', "conformance, standards, or quality degradations and misalignment"),
        ('<span class="vc-badge legacy">nit</span>', "styling, neatness, simplifications, and other superficials"),
    ]),
    ("Card", [
        ('<span class="vc-badge test">test</span>', "the finding is in a test file; its card comes after the non-test cards"),
        ('<span class="vc-badge comment">comment</span>', "the finding is about a code comment, not the code it sits on"),
    ]),
    ("Explanation", [
        ('<span class="pr-key">IF:</span>', "the cause the reviewer found; same rows as a failure model on a changes page"),
        ('<span class="pr-key">THEN:</span>', "the consequence of that cause"),
        ('<span class="pr-key">was</span>', "what the changed or removed code used to do; left out when the IF already says it"),
    ]),
    ("Verdict", [
        ('<span class="vc-badge add">confirmed</span>', "the check against the code held the finding up"),
        ('<span class="vc-badge mod">partly confirmed</span>', "part of the finding held and part did not; the Check says which"),
        ('<span class="vc-badge legacy">unproven</span>', "the check could neither confirm nor refute it"),
        ('<span class="vc-badge legacy">out of scope</span>', "a refuted finding's cause: incorrect, incomplete, out of scope (real but not this PR's), by design, or other"),
        ('<span class="vc-badge del">refuted</span>', "the check found the finding wrong; the card sits in the Refuted tab with the reason attached"),
    ]),
    ("Location", [
        ('<span class="vc-badge mod">line adjusted</span>', "the quoted code was found a few lines from the line the reviewer gave"),
        ('<span class="vc-badge legacy">location unverified</span>', "the quoted code was not found at that line in the PR head"),
        ('<span class="vc-badge legacy">also found by</span>', "another reviewer reported the same issue; click to jump to its card's tab"),
    ]),
    ("Reviewers", [
        ('<span class="vc-badge flag">failed</span>', "a reviewer did not finish, so that angle was not reviewed; the notice above the tabs names it"),
    ]),
]

PR_CSS = """
.vc-tabs .vc-num { display: none; }
.pr-strip { display: grid; gap: 8px; padding-block-start: 12px; }
.pr-link { color: var(--accent); font-weight: 600; text-decoration: none; overflow-wrap: anywhere; }
.pr-link:hover { text-decoration: underline; }
.pr-notice { display: flex; flex-wrap: wrap; gap: 8px; align-items: baseline; padding: 8px 12px; background: var(--del-bg); border: 1px solid var(--del-line); border-radius: var(--radius); }
.pr-cards { display: grid; gap: 32px; }
.pr-fx { min-width: 0; background: var(--surface); border: 1px solid var(--line); border-radius: var(--radius); overflow: hidden; }
:root { --test-path: #b94e00; --comment-pill: #7b3fbf; }
@media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) { --test-path: #ff9f45; --comment-pill: #c39bff; } }
:root[data-theme="dark"] { --test-path: #ff9f45; --comment-pill: #c39bff; }
.vc-badge.test { color: var(--test-path); background: color-mix(in srgb, var(--test-path) 14%, transparent); }
.vc-badge.comment { color: var(--comment-pill); background: color-mix(in srgb, var(--comment-pill) 14%, transparent); }
.pr-fx.alarm { border-inline-start: 3px solid var(--del-line); }
.pr-fx.worry { border-inline-start: 3px solid var(--mod-line); }
.pr-fx.bother { border-inline-start: 3px solid var(--accent); }
.vc-badge.bother { color: var(--accent); background: color-mix(in srgb, var(--accent) 14%, transparent); }
.pr-reply { padding: 8px 12px; display: grid; gap: 4px; background: var(--sunken); border: 1px solid var(--line); border-inline-start: 3px solid var(--line); border-radius: 4px; }
.pr-cause { border: 1px solid var(--line); color: var(--ink); }
.pr-reply.suggestion { border-inline-start-color: var(--accent); }
details.pr-reply > summary { display: flex; flex-wrap: wrap; gap: 6px; align-items: baseline; cursor: pointer; list-style: none; }
details.pr-reply > summary::-webkit-details-marker { display: none; }
details.pr-reply > summary::before { content: "\\25B8"; color: var(--muted); font-size: 0.75rem; }
details.pr-reply[open] > summary::before { content: "\\25BE"; }
details.pr-reply > summary:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
details.pr-reply[open] > summary { margin-block-end: 4px; }
.pr-reply.confirmed { border-inline-start-color: var(--add-line); }
.pr-reply.partly { border-inline-start-color: var(--mod-line); }
.pr-reply.refuted { border-inline-start-color: var(--del-line); }
.pr-diff { border-bottom: 1px solid var(--line); }
.pr-loc { display: flex; flex-wrap: wrap; gap: 6px 10px; align-items: baseline; padding: 8px 12px; background: var(--sunken); font-family: var(--font-mono); font-size: var(--step--1); min-width: 0; overflow-wrap: anywhere; }
.pr-dscroll { overflow-x: auto; max-width: 100%; }
.pr-dt { width: 100%; border-collapse: collapse; font-family: var(--font-mono); font-size: var(--step--1); line-height: 1.55; }
.pr-dt td { padding: 0 8px; vertical-align: top; white-space: pre; color: var(--ink); }
.pr-dt td.n { width: 3.5em; min-width: 3.5em; text-align: right; color: var(--muted); user-select: none; }
.pr-dt td.s { width: 1.5em; text-align: center; color: var(--muted); user-select: none; }
.pr-dt td.c { width: 100%; tab-size: 4; }
.pr-dt tr.add { background: var(--add-bg); }
.pr-dt tr.add td.s { color: var(--add); }
.pr-dt tr.del { background: var(--del-bg); }
.pr-dt tr.del td.s { color: var(--del); }
.pr-dt tr.target td:first-child { box-shadow: inset 3px 0 0 var(--accent); }
.pr-dt tr.target td.c { font-weight: 700; }
.pr-dt tr.ctx.target { background: var(--mod-bg); }
.pr-dt tr.hd td { padding: 2px 8px; background: var(--sunken); color: var(--muted); }
.pr-body { padding: 12px calc(16px + (16px + 1.5em) / 2) 12px calc((16px + 1.5em) / 2); }
.pr-main { display: grid; gap: 16px; min-width: 0; }
.pr-src { margin: 0; padding: 8px 10px; background: var(--sunken); border: 1px solid var(--line); border-radius: 4px; overflow-x: auto; max-width: 100%; }
.pr-src code { font-family: var(--font-mono); font-size: var(--step--1); line-height: 1.55; white-space: pre; color: var(--ink); tab-size: 4; }
.pr-text { overflow-wrap: anywhere; }
.pr-text code { padding: 1px 5px; background: var(--sunken); border: 1px solid var(--line); border-radius: 4px; overflow-wrap: anywhere; }
.pr-head { display: flex; flex-wrap: wrap; gap: 6px 10px; align-items: center; padding: 10px 12px; border-bottom: 1px solid var(--line); }
.pr-why { font-weight: 700; overflow-wrap: anywhere; }
.pr-pills { display: inline-flex; flex-wrap: wrap; gap: 6px; align-items: center; }
.pr-key { font-weight: 700; }
.pr-explain { display: grid; gap: 3px; padding-block: 8px; }
.pr-explain .vc-item-key.if, .pr-explain .vc-item-key.then, .pr-explain .vc-was .vc-was-label { color: var(--ink); }
.pr-explain .vc-was { margin-block-start: 14px; }
.pr-md { display: grid; gap: 8px; min-width: 0; }
.pr-md p, .pr-md ul, .pr-md ol { margin: 0; }
.pr-md ul, .pr-md ol { padding-inline-start: 1.4em; }
.pr-md .pr-tscroll { overflow-x: auto; max-width: 100%; }
.pr-md table { border-collapse: collapse; font-size: var(--step--1); }
.pr-md th, .pr-md td { padding: 4px 10px; border: 1px solid var(--line); text-align: left; vertical-align: top; }
.pr-md th { background: var(--sunken); }
.pr-md pre.vc-mermaid { margin: 0; padding: 8px; background: var(--sunken); border: 1px solid var(--line); border-radius: 4px; text-align: center; white-space: pre; overflow-x: auto; font-family: var(--font-mono); color: var(--muted); }
.pr-md pre.vc-mermaid svg { max-width: 100%; height: auto; }
.pr-aux { color: var(--muted); font-size: var(--step--1); overflow-wrap: anywhere; }
.pr-k { font-weight: 700; text-transform: uppercase; letter-spacing: 0.05em; font-size: 0.75rem; margin-inline-end: 0.5em; }
.pr-meta { display: flex; flex-wrap: wrap; gap: 6px; align-items: baseline; }
a.pr-chip { text-decoration: none; }
a.pr-chip:hover { color: var(--accent); }
.pr-empty { margin: 0; color: var(--muted); }
"""


def one_line(text):
    return " ".join(str(text).split())


def inline_md(text):
    """Escaped text with `code` and **bold** rendered and nothing else; a code span is shown as typed."""
    spans = []

    def stash(m):
        spans.append(m.group(1))
        return f"\x00{len(spans) - 1}\x00"

    # code spans are lifted out first so bold can wrap one and stars inside one stay as typed
    flat = re.sub(r"`([^`\n]+)`", stash, esc(one_line(text)).replace("\x00", ""))
    flat = re.sub(r"\*\*([^*]+?)\*\*", r"<strong>\1</strong>", flat)
    return re.sub(r"\x00(\d+)\x00", lambda m: "<code>" + spans[int(m.group(1))] + "</code>", flat)


def block_md(text):
    """A finding's `details`: paragraphs, `-` and `1.` lists, pipe tables, fenced code and mermaid fences.

    Every piece is escaped before any markup is applied, so no HTML gets through; inline text takes
    inline_md's backticks and bold. A mermaid fence becomes the shell's `pre.vc-mermaid`, which the page
    draws itself (securityLevel strict) and `--verify` checks."""
    lines = text.replace("\r\n", "\n").split("\n")
    out, para, i = [], [], 0

    def flush():
        if para:
            out.append(f"<p>{inline_md(' '.join(para))}</p>")
            para.clear()

    def row(line):
        cells = line.strip().strip("|").split("|")
        return [c.strip() for c in cells]

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        fence = re.match(r"```\s*([A-Za-z0-9_-]*)\s*$", stripped)
        if fence:
            flush()
            body = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                body.append(lines[i])
                i += 1
            i += 1
            src = "\n".join(body).strip("\n")
            if fence.group(1).lower() == "mermaid":
                out.append(f'<pre class="vc-mermaid">{esc(src, quote=False)}</pre>')
            else:
                out.append(f'<pre class="pr-src"><code>{esc(src)}</code></pre>')
            continue
        if stripped.startswith("|") and i + 1 < len(lines) and re.fullmatch(r"\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?", lines[i + 1].strip()):
            flush()
            head = row(line)
            i += 2
            body = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                body.append(row(lines[i]))
                i += 1
            th = "".join(f"<th>{inline_md(c)}</th>" for c in head)
            tr = "".join("<tr>" + "".join(f"<td>{inline_md(c)}</td>" for c in r) + "</tr>" for r in body)
            out.append(f'<div class="pr-tscroll"><table><thead><tr>{th}</tr></thead><tbody>{tr}</tbody></table></div>')
            continue
        bullet = re.match(r"([-*]|\d+[.)])\s+(.*)", stripped)
        if bullet:
            flush()
            tag = "ol" if bullet.group(1)[0].isdigit() else "ul"
            items = []
            while i < len(lines):
                m = re.match(r"([-*]|\d+[.)])\s+(.*)", lines[i].strip())
                if not m or (m.group(1)[0].isdigit()) != (tag == "ol"):
                    break
                items.append(m.group(2))
                i += 1
            out.append(f"<{tag}>" + "".join(f"<li>{inline_md(t)}</li>" for t in items) + f"</{tag}>")
            continue
        if not stripped:
            flush()
        else:
            para.append(stripped)
        i += 1
    flush()
    return f'<div class="pr-md">{"".join(out)}</div>'


def prose(text):
    """The sentences of markdown text, without its code fences and table rows, for the length check."""
    text = re.sub(r"```.*?(```|\Z)", " ", text, flags=re.DOTALL)
    lines = [re.sub(r"^\s*([-*]|\d+[.)])\s+", "", ln) for ln in text.split("\n") if not ln.strip().startswith("|")]
    return "\n".join(lines)


def plural(n, word):
    return f"{n} {word}" + ("" if n == 1 else "s")


class PRReviewPage(Page):
    TOOL = "visualize-pr-review"
    BLOCK_TYPES = "roster, findings"
    HAS_OVERVIEW = False

    def eyebrow(self):
        return "PR review"

    @staticmethod
    def render_legend():
        rows = []
        for title, entries in PR_LEGEND:
            items = "".join(f'<li><span class="vc-key">{swatch}</span><span>{esc(text)}</span></li>' for swatch, text in entries)
            rows.append(f"<section><h4>{esc(title)}</h4><ul>{items}</ul></section>")
        return f'<div class="vc-legend-pop" id="vc-legend-pop" role="dialog" aria-label="Legend" hidden>{"".join(rows)}</div>'

    # ---- spec handling

    def reject_multiline(self, node, where):
        """A finding's source snippet is code, so findings blocks are checked by block_findings instead."""
        if isinstance(node, dict) and node.get("type") == "findings":
            return
        super().reject_multiline(node, where)

    def render(self):
        if not self.spec.get("tabs"):
            # a review where nobody found anything still renders
            self.spec = {**self.spec, "tabs": [{
                "key": "clean", "title": "No findings", "lede": "No reviewer reported an issue.",
                "blocks": [{"type": "findings", "findings": []}],
            }]}
        body, tab_css = super().render()
        return body, tab_css + PR_CSS

    def validate(self):
        super().validate()
        pr = self.spec.get("pr")
        if not isinstance(pr, dict):
            raise SpecError("spec needs 'pr' with the PR's title, url, author and counts")
        extra = set(pr) - PR_FIELDS
        if extra:
            raise SpecError(f"pr: unknown field(s) {sorted(extra)}; allowed: {sorted(PR_FIELDS)}")
        for k in ("title", "url", "number"):
            if k not in pr:
                raise SpecError(f"pr: needs {k!r}")
        blocks = self.spec["overview"].get("blocks", [])
        if sum(1 for b in blocks if b.get("type") == "roster") != 1:
            raise SpecError("overview.blocks needs exactly one 'roster' block listing every reviewer")
        self.index_tabs()
        self.check_roster(next(b for b in blocks if b.get("type") == "roster"))

    def index_tabs(self):
        """Where each reviewer and each finding sits in the two-layer tabs, for the links that jump between them."""
        self.reviewer_tabs = {}
        self.finding_tab = {}
        for t in self.spec["tabs"]:
            for c in t.get("children", []):
                link = f'{t["key"]}--{c["key"]}'
                self.reviewer_tabs.setdefault(c["key"], link)
                for b in c.get("blocks", []):
                    for f in b.get("findings", []) if isinstance(b, dict) else []:
                        if isinstance(f, dict) and isinstance(f.get("id"), str):
                            self.finding_tab.setdefault(f["id"], link)

    def render_decisions(self, tab):
        return self.reject_item_section(tab, "decisions")

    def render_failures(self, tab):
        return self.reject_item_section(tab, "failures")

    def reject_item_section(self, tab, field):
        if self.tabs_by_key[tab].get(field):
            raise SpecError(
                f"tab {tab!r}: '{field}' is not supported; a review tab shows one reviewer's findings. "
                "Put anything else in 'etc'"
            )
        return ""

    def block_diagram(self, tab, b):
        raise SpecError(f"tab {tab!r}: Mermaid diagrams are not supported on a review page")

    # ---- the strip under the header: the PR's title, and a notice when a reviewer failed

    def render_header(self):
        return super().render_header() + self.render_strip()

    def render_strip(self):
        pr = self.spec["pr"]
        url = str(pr["url"])
        label = f'#{esc(str(pr["number"]))} {esc(one_line(pr["title"]))}'
        line = (
            f'<a class="pr-link" href="{esc(url)}" rel="noopener noreferrer" target="_blank">{label}</a>'
            if url.startswith("https://") else f"<span>{label}</span>"
        )
        agents = next(b for b in self.spec["overview"]["blocks"] if b.get("type") == "roster")["agents"]
        failed = [esc(a["title"]) for a in agents if a["status"] == "failed"]
        notice = ""
        if failed:
            verb = "is" if len(failed) == 1 else "are"
            notice = (
                '<div class="pr-notice" role="alert"><span class="vc-badge flag">failed</span>'
                f'<span>{plural(len(failed), "reviewer")} failed and {verb} missing from this review: {", ".join(failed)}.</span></div>'
            )
        return f'<div class="pr-strip"><div class="pr-prline">{line}</div>{notice}</div>'

    # ---- roster: checked, never drawn; the page shows only its failure notice

    def block_roster(self, tab, b):
        raise SpecError(f"tab {tab!r}: the 'roster' block belongs in overview.blocks, and the page does not draw it")

    def check_roster(self, b):
        agents = b.get("agents")
        if not isinstance(agents, list) or not agents:
            raise SpecError("roster: needs 'agents', each {key, title, status, summary, counts}")
        seen = set()
        for i, a in enumerate(agents):
            at = f"roster agents[{i}]"
            if not isinstance(a, dict):
                raise SpecError(f"{at}: must be an object")
            if not slug_ok(a.get("key", "")):
                raise SpecError(f"{at}: 'key' must be a lowercase slug (a-z 0-9 - _)")
            if a["key"] in seen:
                raise SpecError(f"{at}: duplicate key {a['key']!r}")
            seen.add(a["key"])
            if not isinstance(a.get("title"), str) or not a["title"].strip():
                raise SpecError(f"{at}: needs a 'title'")
            if a.get("status") not in STATUSES:
                raise SpecError(f"{at}: status must be one of {list(STATUSES)}")
            counts = a.get("counts") or {}
            if not isinstance(counts, dict) or set(counts) - set(SEVERITIES) or not all(isinstance(v, int) and v >= 0 for v in counts.values()):
                raise SpecError(f"{at}: 'counts' is {{alarm, worry, bother, nit}} of non-negative integers")
        for key in self.reviewer_tabs:
            if key not in seen:
                self.warn(f"reviewer tab {key!r} has no roster entry")

    # ---- findings

    def block_findings(self, tab, b):
        if tab == "overview":
            raise SpecError("the 'findings' block belongs in a tab, not the overview")
        findings = b.get("findings")
        if not isinstance(findings, list):
            raise SpecError(f"tab {tab!r}: findings block needs a 'findings' list")
        empty = b.get("empty", "No findings.")
        if not isinstance(empty, str) or not empty.strip():
            raise SpecError(f"tab {tab!r}: 'empty' must be a non-empty string")
        if not findings:
            return f'<p class="pr-empty">{esc(empty)}</p>'
        cards = [self.finding_card(self.check_finding(f"tab {tab!r} findings[{i}]", f)) for i, f in enumerate(findings)]
        return f'<div class="pr-cards">{"".join(cards)}</div>'

    def check_finding(self, where, f):
        if not isinstance(f, dict):
            raise SpecError(f"{where}: must be an object")
        extra = set(f) - FINDING_FIELDS
        if extra:
            raise SpecError(f"{where}: unknown field(s) {sorted(extra)}; allowed: {sorted(FINDING_FIELDS)}")
        for k in ("source", "sourcefile", "severity", "id"):
            if not isinstance(f.get(k), str) or not f[k].strip():
                raise SpecError(f"{where}: needs a non-empty {k!r}")
        if f["severity"] not in SEVERITIES:
            raise SpecError(f"{where}: severity must be one of {list(SEVERITIES)}")
        line = f.get("line")
        if isinstance(line, bool) or not isinstance(line, int) or line < 1:
            raise SpecError(f"{where}: 'line' must be an integer of 1 or more")
        end = f.get("lineEnd")
        if end is not None and (isinstance(end, bool) or not isinstance(end, int) or end < line):
            raise SpecError(f"{where}: 'lineEnd' must be an integer no smaller than 'line'")
        for key, allowed in (("side", SIDES), ("location", LOCATIONS), ("verdict", VERDICTS)):
            if key in f and f[key] not in allowed:
                raise SpecError(f"{where}: {key} must be one of {list(allowed)}")
        if "why" in f:
            if not isinstance(f["why"], str) or not f["why"].strip():
                raise SpecError(f"{where}: 'why' must be a non-empty string")
            if len(f["why"].split()) > MAX_WHY_WORDS:
                self.warn(f"{where}: why is over {MAX_WHY_WORDS} words")
        for k in ("details", "suggestion", "evidence", "reason", "sourcefile"):
            if k in f and not isinstance(f[k], str):
                raise SpecError(f"{where}: {k!r} must be a string")
        self.check_explanation(where, f.get("explanation"))
        if f.get("details") is not None:
            if not f["details"].strip():
                raise SpecError(f"{where}: 'details' must not be empty; leave it out")
            if len(sentences(prose(f["details"]))) > MAX_DETAILS_SENTENCES:
                self.warn(f"{where}: details is over {MAX_DETAILS_SENTENCES} sentences")
        if f["source"].strip().count("\n") + 1 > MAX_SOURCE_LINES:
            self.warn(f"{where}: source is over {MAX_SOURCE_LINES} lines; a couple of lines show where the problem is")
        link = f.get("link")
        if link is not None and not isinstance(link, str):
            raise SpecError(f"{where}: 'link' must be a string")
        if link and not link.startswith("https://"):
            self.warn(f"{where}: link does not start with https://, so it is shown as plain text")
        if "cause" in f:
            if f["cause"] not in CAUSES:
                raise SpecError(f"{where}: cause must be one of {list(CAUSES)}")
            if f.get("verdict") != "refuted":
                raise SpecError(f"{where}: 'cause' only goes with verdict 'refuted'")
        for flag in ("test", "about_comment"):
            if flag in f and not isinstance(f[flag], bool):
                raise SpecError(f"{where}: {flag!r} must be true or false")
        if "hunk" in f:
            self.check_hunk(where, f["hunk"])
        also = f.get("also_found_by", [])
        if not isinstance(also, list) or not all(isinstance(a, dict) and isinstance(a.get("title"), str) for a in also):
            raise SpecError(f"{where}: 'also_found_by' is a list of {{key, title, id}}")
        return f

    def check_explanation(self, where, e):
        if not isinstance(e, dict):
            raise SpecError(f"{where}: needs an 'explanation' object with 'if' and 'then' (and 'was' only when the IF does not explain the change)")
        extra = set(e) - set(EXPLANATION_KEYS)
        if extra:
            raise SpecError(f"{where}.explanation: unknown field(s) {sorted(extra)}; use {list(EXPLANATION_KEYS)}")
        for k in EXPLANATION_KEYS:
            v = e.get(k)
            if k == "was" and k not in e:
                continue
            if not isinstance(v, str) or not v.strip():
                raise SpecError(f"{where}.explanation: {k!r} must be a non-empty string")
            if "\n" in v.strip():
                raise SpecError(f"{where}.explanation: {k!r} is one sentence on one line")
            if len(sentences(v)) > MAX_EXPLANATION_SENTENCES:
                self.warn(f"{where}.explanation: {k!r} is over {MAX_EXPLANATION_SENTENCES} sentence")

    @staticmethod
    def check_hunk(where, h):
        """The diff rows a finding is shown against: {in_diff, header, rows: [{kind, old, new, text, target}]}."""
        if not isinstance(h, dict) or set(h) - {"in_diff", "header", "rows"}:
            raise SpecError(f"{where}.hunk: must be an object with only in_diff, header and rows")
        if not isinstance(h.get("in_diff"), bool):
            raise SpecError(f"{where}.hunk: 'in_diff' must be true or false")
        if h.get("header") is not None and not isinstance(h["header"], str):
            raise SpecError(f"{where}.hunk: 'header' must be a string or null")
        rows = h.get("rows")
        if not isinstance(rows, list) or not rows:
            raise SpecError(f"{where}.hunk: 'rows' must be a non-empty list")
        for i, r in enumerate(rows):
            at = f"{where}.hunk.rows[{i}]"
            if not isinstance(r, dict) or set(r) - {"kind", "old", "new", "text", "target"}:
                raise SpecError(f"{at}: must be an object with only kind, old, new, text and target")
            if r.get("kind") not in ROW_KINDS:
                raise SpecError(f"{at}: kind must be one of {list(ROW_KINDS)}")
            for side in ("old", "new"):
                n = r.get(side)
                if n is not None and (isinstance(n, bool) or not isinstance(n, int) or n < 1):
                    raise SpecError(f"{at}: {side!r} must be a line number or null")
            if not isinstance(r.get("text"), str) or "\n" in r["text"]:
                raise SpecError(f"{at}: 'text' must be one line of code")
            if "target" in r and not isinstance(r["target"], bool):
                raise SpecError(f"{at}: 'target' must be true or false")
        if len(rows) > MAX_HUNK_ROWS:
            raise SpecError(f"{where}.hunk: {len(rows)} rows; a review comment shows a few lines around the finding")

    @staticmethod
    def diff_view(h):
        """The rows as a GitHub review shows them: both line numbers, a +/- sign, the code, the finding's lines marked."""
        rows = []
        head = h.get("header") if h["in_diff"] else CONTEXT_NOTE
        if head:
            rows.append(f'<tr class="hd"><td colspan="4">{esc(head)}</td></tr>')
        for r in h["rows"]:
            cls = r["kind"] + (" target" if r.get("target") else "")
            old = "" if r.get("old") is None else r["old"]
            new = "" if r.get("new") is None else r["new"]
            rows.append(
                f'<tr class="{cls}"><td class="n">{old}</td><td class="n">{new}</td>'
                f'<td class="s">{ROW_KINDS[r["kind"]]}</td><td class="c">{esc(r["text"])}</td></tr>'
            )
        return f'<div class="pr-dscroll"><table class="pr-dt"><tbody>{"".join(rows)}</tbody></table></div>'

    @staticmethod
    def explanation_block(e, text):
        """IF/THEN lines, and a `was` rule under them, in the failure-model look of the changes page."""
        def line(key):
            return f'<div class="vc-item-line"><span class="vc-item-key {key}">{key.upper()}:</span> <span>{inline_md(e[key])}</span></div>'

        was = f'<div class="vc-was"><span class="vc-was-label">was</span><span>{inline_md(e["was"])}</span></div>' if e.get("was") else ""
        return f'<div class="pr-explain">{line("if")}{line("then")}{was}</div>'

    def finding_card(self, f):
        sev = f["severity"]
        line = f["line"]
        span = f"{line}-{f['lineEnd']}" if f.get("lineEnd") and f["lineEnd"] != line else str(line)
        where = f'{esc(f["sourcefile"])}:{span}'
        link = f.get("link")
        test = " test" if f.get("test") else ""
        loc = (
            f'<a class="pr-link" href="{esc(link)}" rel="noopener noreferrer" target="_blank">{where}</a>'
            if isinstance(link, str) and link.startswith("https://") else f'<span class="pr-path">{where}</span>'
        )
        if f.get("side") == "old":
            loc += '<span class="vc-badge legacy">removed side</span>'
        location = f.get("location")
        if location == "adjusted":
            loc += '<span class="vc-badge mod">line adjusted</span>'
        elif location == "unverified":
            loc += '<span class="vc-badge legacy">location unverified</span>'
        hunk = f.get("hunk")
        code = self.diff_view(hunk) if hunk else f'<pre class="pr-src"><code>{esc(f["source"].strip(chr(10)))}</code></pre>'
        pills = f'<span class="vc-badge {SEVERITY_BADGE[sev]}">{sev}</span>'
        if test:
            pills += '<span class="vc-badge test">test</span>'
        if f.get("about_comment"):
            pills += '<span class="vc-badge comment">comment</span>'
        diff = f'<div class="pr-diff"><div class="pr-loc">{loc}</div>{code}</div>'
        title = f'<div class="pr-why">{esc(one_line(f["why"]))}</div>' if f.get("why") else ""
        heading = f'<div class="pr-head">{title}<div class="pr-pills">{pills}</div></div>'
        parts = []

        def reply(cls, head, body, opened=False):
            return (
                f'<details class="pr-reply {cls}"{" open" if opened else ""}><summary>'
                f'<span class="pr-k">{head}</span></summary>{body}</details>'
            )

        def text(t):
            return f'<div class="pr-text">{inline_md(t)}</div>'

        parts.append(self.explanation_block(f["explanation"], text))
        if f.get("suggestion"):
            parts.append(reply("suggestion", "Suggestion", text(f["suggestion"])))
        if f.get("details"):
            parts.append(reply("details", "Details", block_md(f["details"])))
        if f.get("evidence"):
            parts.append(reply("evidence", "Evidence", text(f["evidence"])))
        meta = []
        verdict = f.get("verdict")
        if verdict:
            # the check's statement reads as a reply to the reviewer's comment; the verdict stays visible when it is collapsed
            cause = f'<span class="vc-badge legacy pr-cause">{CAUSES[f["cause"]]}</span>' if f.get("cause") else ""
            head = (
                f'<span class="pr-k">Check</span><span class="vc-badge {VERDICT_BADGE[verdict]}">'
                f'{VERDICT_LABEL.get(verdict, verdict)}</span>{cause}'
            )
            body = text(f["reason"]) if f.get("reason") else ""
            parts.append(
                f'<details class="pr-reply {verdict}"><summary>{head}</summary>{body}</details>'
            )
        for a in f.get("also_found_by", []):
            text = f'also found by {esc(a["title"])}'
            where = self.finding_tab.get(a.get("id"))
            if where:
                meta.append(f'<a class="vc-badge legacy pr-chip" href="#{where}">{text}</a>')
            else:
                meta.append(f'<span class="vc-badge legacy">{text}</span>')
        if meta:
            parts.append(f'<div class="pr-meta">{"".join(meta)}</div>')
        refuted = " refuted" if verdict == "refuted" else ""
        return (
            f'<article class="pr-fx {sev}{refuted}">{heading}{diff}'
            f'<div class="pr-body"><div class="pr-main">{"".join(parts)}</div></div></article>'
        )


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--spec", required=True, help="spec JSON, under /tmp")
    ap.add_argument("--out-dir", help="output directory, under /tmp (default: the spec's directory)")
    ap.add_argument("--slug", help="output basename (default: spec filename without .json / -spec)")
    ap.add_argument("--verify", action="store_true", help="render headlessly and report overflow")
    args = ap.parse_args()

    spec_path = Path(os.path.realpath(args.spec))
    out_dir = Path(args.out_dir or spec_path.parent)
    try:
        slug = output_slug(args.slug, spec_path)
        with open_under_base(spec_path) as f:
            spec = json.load(f)
        page = PRReviewPage(spec)
        body, tab_css = page.render()
        standalone, artifact = out_dir / f"{slug}.html", out_dir / f"{slug}.artifact.html"
        for path, mode in ((standalone, "standalone"), (artifact, "artifact")):
            with open_under_base(path, "w") as f:
                f.write(assemble(body, tab_css, spec["title"], mode))
    except SpecError as e:
        raise SystemExit(f"error: {e}")

    for w in page.warnings:
        print(f"warning: {w}")
    print(f"standalone: {standalone} ({standalone.stat().st_size // 1024} KB)")
    print(f"artifact:   {artifact} ({artifact.stat().st_size // 1024} KB)")
    if args.verify:
        for line in verify(standalone):
            print(line)


if __name__ == "__main__":
    main()
