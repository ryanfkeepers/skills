"""Plumbing for review-stack: review a stack of GitHub PRs, or one, as a single change with the lens reviewers.

`stack` walks a PR's base chain down to trunk. `prepare --pr` takes one PR, or several that form one lineage:
the reviewed change is then the whole range, trunk-side base to top head, never a PR at a time.

quick-review reuses everything below with a restricted roster (`prepare --only`) or, for a revision or a
revset range with no PR, `prepare-local`, which reviews it in the repo it runs in and builds no clone.

The review-stack controller only coordinates. This script does everything that has
a right answer: clones the PR's repo, makes a jj
workspace at the PR head, lists the reviewers to dispatch, collects and checks
what they return, and writes the spec that visualize-pr-review renders.

Layout, under ~/.claude/lens/ (override with LENS_HOME), never inside any repo. A repo has one home,
named by cores.repo_slug, the same one lensctl (/lens:init, /lens:run) uses; a review of a local revision with no
GitHub origin lives in local-<name>-<hash>/ instead:

  gh-<owner>-<repo>/repo/            managed jj clone; also owns the core graph's workspace
  gh-<owner>-<repo>/conventions/     conventions core, built by /lens:init (read here, never written)
  gh-<owner>-<repo>/graph/core/      core graph that /lens:init builds; reviews never read or write it
  gh-<owner>-<repo>/prs/<n>-<head7>/ one review (<bottom>to<top>-<head7> for a stack): review.json, diff.patch,
                                     workspace/, findings/, collected.json, triage/<id>.json (one row per
                                     finding, from the one pr-triage agent), triaged.json (the rows merged)
  gh-<owner>-<repo>/reviews/<head7>-*/ one review of a local revision (prepare-local)

A core found only in an older home of the same repo (lensctl's <basename>-<hash>) is read from there.

All output is compact JSON; a failure prints {"error": ...} and exits 1.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from urllib.parse import quote

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cores  # noqa: E402

PLUGIN = os.path.realpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
SPEC_BASE = "/tmp"

STATUSES = ("done", "failed", "not_applicable")
SEVERITIES = ("nit", "ugly", "conditional", "broken")
SEVERITY_RANK = {"broken": 0, "conditional": 1, "ugly": 2, "nit": 3}
VERDICTS = ("confirmed", "partly", "unproven", "refuted")
# why a finding was refuted: the claim is wrong, misses something that changes it, is true but not this PR's,
# is true but intended or harmless, or fits none of those
CAUSES = ("incorrect", "incomplete", "out_of_scope", "by_design", "other")
MAX_SOURCE_LINES = 4
MAX_SENTENCES = 3
MAX_EXPLANATION_SENTENCES = 1
MAX_DETAILS_SENTENCES = 10
EXPLANATION_FIELDS = ("if", "then", "was")
MAX_WHY_WORDS = 10
MAX_STACK = 30

LENS_REVIEWERS = [
    ("blast-radius", "Blast radius"),
    ("concurrency", "Concurrency"),
    ("correctness", "Correctness"),
    ("error-contract", "Error contract"),
    ("failure-modes", "Failure modes"),
    ("integration-correctness", "Integration"),
    ("performance", "Performance"),
    ("reuse-helpers", "Reuse"),
    ("security", "Security"),
    ("code-trim", "Code trim"),
]
CONVENTIONS = ("conventions", "Conventions")
OTHER_REVIEWERS = [
    ("generic", "Code review", "lens:pr-generic"),
    ("adversarial", "Outside review", "lens:pr-adversarial"),
]

# the quick review of a revision runs just these two; --full adds the lenses
LOCAL_REVIEWERS = ("generic", "adversarial")

PR_URL = re.compile(r"^https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/pull/(\d+)(?:[/?#].*)?$")
HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
GH_FIELDS = (
    "number,title,author,baseRefName,headRefName,headRefOid,headRepository,headRepositoryOwner,"
    "isCrossRepository,url,additions,deletions,changedFiles,body,state"
)


class PrError(Exception):
    pass


# ---- paths and names -------------------------------------------------------


def lens_home():
    return os.environ.get("LENS_HOME") or os.path.join(os.path.expanduser("~"), ".claude", "lens")


def parse_pr_url(url):
    m = PR_URL.match((url or "").strip())
    if not m:
        raise PrError(f"not a GitHub PR url: {url!r} (want https://github.com/<owner>/<repo>/pull/<number>)")
    owner, repo, number = m.groups()
    if owner in (".", "..") or repo in (".", ".."):
        raise PrError(f"not a GitHub PR url: {url!r}")
    return owner, repo, int(number)


def q(text):
    """A string literal for a jj revset or fileset."""
    if "\n" in text or "\r" in text:
        raise PrError(f"name with a line break: {text!r}")
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def one_line(text):
    return " ".join(str(text).split())


def plural(n, word):
    if n == 1:
        return f"{n} {word}"
    return f"{n} {word[:-1]}ies" if word.endswith("y") else f"{n} {word}s"


def sentence_count(text):
    return len([p for p in re.split(r"(?<=[.!?])\s+", text.strip()) if p])


# ---- diff ------------------------------------------------------------------


def _diff_path(raw, prefix):
    path = raw.split("\t")[0].strip()
    if path == "/dev/null":
        return None
    if len(path) > 1 and path[0] == '"' and path[-1] == '"':
        path = path[1:-1]
    return path[len(prefix):] if path.startswith(prefix) else path


def parse_diff(text):
    """Line ranges a PR diff shows, per side, as GitHub's file view shows them (context lines included).

    Returns {"new": {path: [(start, end)]}, "old": {path: [(start, end)]}, "deleted": {path}}.
    A hunk's body is consumed by its counts, so a deleted line that reads `-- x` is not mistaken for a header.
    """
    new, old, deleted = {}, {}, set()
    old_path = new_path = None
    left_old = left_new = 0
    for raw in text.splitlines():
        if left_old > 0 or left_new > 0:
            tag = raw[:1]
            if tag == " " or raw == "":
                left_old -= 1
                left_new -= 1
            elif tag == "-":
                left_old -= 1
            elif tag == "+":
                left_new -= 1
            continue
        if raw.startswith("diff --git "):
            m = re.match(r"^diff --git a/(.+) b/(.+)$", raw)
            old_path, new_path = (m.group(1), m.group(2)) if m else (None, None)
        elif raw.startswith("--- "):
            old_path = _diff_path(raw[4:], "a/")
        elif raw.startswith("+++ "):
            new_path = _diff_path(raw[4:], "b/")
            if new_path is None and old_path:
                deleted.add(old_path)
        elif raw.startswith("@@"):
            m = HUNK.match(raw)
            if not m:
                continue
            o_start, o_len, n_start, n_len = int(m.group(1)), m.group(2), int(m.group(3)), m.group(4)
            o_len = 1 if o_len is None else int(o_len)
            n_len = 1 if n_len is None else int(n_len)
            if o_len and old_path:
                old.setdefault(old_path, []).append((o_start, o_start + o_len - 1))
            if n_len and new_path:
                new.setdefault(new_path, []).append((n_start, n_start + n_len - 1))
            left_old, left_new = o_len, n_len
    return {"new": new, "old": old, "deleted": deleted}


HUNK_BEFORE = 3
HUNK_AFTER = 2
HUNK_MAX_TARGET = 10
HUNK_MAX_TEXT = 400
ROW_KINDS = {"+": "add", "-": "del"}


def _row(kind, old, new, text):
    return {"kind": kind, "old": old, "new": new, "text": text[:HUNK_MAX_TEXT]}


def parse_hunks(text):
    """The rows of every hunk in a PR diff, by file path: {path: [{"header", "rows": [{kind, old, new, text}]}]}.

    kind is add, del or ctx; old and new are the line numbers on each side (None where a side has no such line).
    Hunk bodies are consumed by their counts, as parse_diff does.
    """
    hunks = {}
    old_path = new_path = None
    cur = None
    left_old = left_new = old_no = new_no = 0
    for raw in text.splitlines():
        if cur is not None and (left_old > 0 or left_new > 0):
            tag = raw[:1]
            if tag == "\\":
                continue
            if tag == "-":
                cur["rows"].append(_row("del", old_no, None, raw[1:]))
                old_no += 1
                left_old -= 1
            elif tag == "+":
                cur["rows"].append(_row("add", None, new_no, raw[1:]))
                new_no += 1
                left_new -= 1
            else:
                cur["rows"].append(_row("ctx", old_no, new_no, raw[1:]))
                old_no += 1
                new_no += 1
                left_old -= 1
                left_new -= 1
            continue
        if raw.startswith("diff --git "):
            m = re.match(r"^diff --git a/(.+) b/(.+)$", raw)
            old_path, new_path = (m.group(1), m.group(2)) if m else (None, None)
            cur = None
        elif raw.startswith("--- "):
            old_path = _diff_path(raw[4:], "a/")
        elif raw.startswith("+++ "):
            new_path = _diff_path(raw[4:], "b/")
        elif raw.startswith("@@"):
            m = HUNK.match(raw)
            path = new_path or old_path
            if not m or not path:
                continue
            o_len = 1 if m.group(2) is None else int(m.group(2))
            n_len = 1 if m.group(4) is None else int(m.group(4))
            cur = {"header": raw[:160], "rows": []}
            hunks.setdefault(path, []).append(cur)
            old_no, new_no = int(m.group(1)), int(m.group(3))
            left_old, left_new = o_len, n_len
    return hunks


def hunk_view(hunks, path, line, line_end, side):
    """The diff rows around a finding, as a review comment shows them, or None when the line is not in the diff."""
    key = "old" if side == "old" else "new"
    end = line_end or line
    for h in hunks.get(path, []):
        rows = h["rows"]
        hits = [i for i, r in enumerate(rows) if r[key] is not None and line <= r[key] <= end][:HUNK_MAX_TARGET]
        if not hits:
            continue
        lo = max(0, hits[0] - HUNK_BEFORE)
        hi = min(len(rows), hits[-1] + 1 + HUNK_AFTER)
        marked = set(hits)
        return {"in_diff": True, "header": h["header"],
                "rows": [dict(rows[i], target=i in marked) for i in range(lo, hi)]}
    return None


def context_view(lines, line, line_end, side):
    """Rows of unchanged code around a finding the PR did not touch: numbered on the side it was read from."""
    end = min(line_end or line, line + HUNK_MAX_TARGET - 1)
    lo = max(1, line - HUNK_BEFORE)
    hi = min(len(lines), end + HUNK_AFTER)
    if hi < lo:
        return None
    rows = []
    for n in range(lo, hi + 1):
        row = _row("ctx", n if side == "old" else None, None if side == "old" else n, lines[n - 1])
        row["target"] = line <= n <= end
        rows.append(row)
    return {"in_diff": False, "header": None, "rows": rows}


def build_link(pr, path, line, line_end, side, diff):
    """A link to the line: the PR's files view when the line is in the diff, else the file at a commit."""
    base = f"https://github.com/{pr['owner']}/{pr['repo']}"
    old_side = side == "old"
    ranges = diff["old" if old_side else "new"].get(path, [])
    hit = next(((s, e) for s, e in ranges if s <= line <= e), None)
    if pr.get("stack"):
        # the reviewed diff spans several PRs, so no one PR's files view holds the line
        hit = None
    if hit:
        letter = "L" if old_side else "R"
        digest = hashlib.sha256(path.encode()).hexdigest()
        frag = f"{letter}{line}"
        if line_end and line < line_end <= hit[1]:
            frag += f"-{letter}{line_end}"
        return f"{base}/pull/{pr['number']}/files#diff-{digest}{frag}"
    sha = pr["base_sha"] if old_side else pr["head_sha"]
    frag = f"L{line}" + (f"-L{line_end}" if line_end and line_end > line else "")
    return f"{base}/blob/{sha}/{quote(path, safe='/')}#{frag}"


# ---- locations -------------------------------------------------------------


def norm(text):
    return " ".join(text.split())


def probe_line(source):
    """The source line to look for: the first with letters or digits in it, else the first non-empty one."""
    lines = [norm(l) for l in source.splitlines() if l.strip()]
    for l in lines:
        if re.search(r"[A-Za-z0-9]", l):
            return l
    return lines[0] if lines else ""


def check_location(source, file_lines, line, line_end):
    """('verified'|'adjusted'|'unverified', line, line_end): is the quoted source where the finding says?"""
    probe = probe_line(source)
    if not probe:
        return "unverified", line, line_end
    hi = line_end if line_end and line_end >= line else line + max(len(source.splitlines()), 1) - 1

    def at(i):
        return 1 <= i <= len(file_lines) and probe in norm(file_lines[i - 1])

    if any(at(i) for i in range(line, hi + 1)):
        return "verified", line, line_end
    best = None
    for i in range(max(1, line - 5), min(len(file_lines), hi + 5) + 1):
        if line <= i <= hi or not at(i):
            continue
        dist = line - i if i < line else i - hi
        if best is None or dist < best[0]:
            best = (dist, i)
    if best is None:
        return "unverified", line, line_end
    new_line = best[1]
    return "adjusted", new_line, (line_end + new_line - line) if line_end else line_end


class FileReader:
    """Reads files at a commit of the managed clone, once each."""

    def __init__(self, repo):
        self.repo = repo
        self.cache = {}

    def lines(self, rev, path):
        key = (rev, path)
        if key not in self.cache:
            code, out, _ = cores.runner(
                ["jj", "--no-pager", "-R", self.repo, "file", "show", "-r", rev, f"root-file:{q(path)}"])
            self.cache[key] = out.splitlines() if code == 0 else None
        return self.cache[key]


# ---- envelopes -------------------------------------------------------------


def as_int(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def clean_source(text):
    lines = [l.rstrip() for l in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines)


def clean_path(raw, strip_prefixes):
    path = raw.strip().replace("\\", "/")
    for prefix in strip_prefixes:
        prefix = prefix.rstrip("/") + "/"
        if path.startswith(prefix):
            path = path[len(prefix):]
            break
    if path.startswith("/"):
        raise ValueError("sourcefile must be a repo-relative path")
    path = os.path.normpath(path)
    if path in ("", ".") or path == ".." or path.startswith("../"):
        raise ValueError("sourcefile must be a repo-relative path")
    return path


def clean_details(text):
    """Details keeps its line breaks (lists, tables, fenced blocks); trailing spaces and edge blank lines go."""
    lines = [ln.rstrip() for ln in str(text).replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    return "\n".join(lines).strip("\n")


def validate_explanation(raw, where, warn):
    """The `if`/`then`/`was` statement of a finding. Raises ValueError when it cannot be used."""
    if not isinstance(raw, dict):
        raise ValueError("explanation must be an object with if and then")
    extra = set(raw) - set(EXPLANATION_FIELDS)
    if extra:
        raise ValueError(f"explanation has unknown field(s) {sorted(extra)}; use if, then and was")
    out = {}
    for key in EXPLANATION_FIELDS:
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            out[key] = one_line(value)
        elif key != "was" or key in raw:
            raise ValueError(f"explanation.{key} must be a non-empty string")
    for key, value in out.items():
        if sentence_count(value) > MAX_EXPLANATION_SENTENCES:
            warn(f"explanation.{key} is over {MAX_EXPLANATION_SENTENCES} sentence at {where}")
    return out


def validate_finding(raw, strip_prefixes, warn):
    """One agent finding, normalized. Raises ValueError with the reason it cannot be used."""
    if not isinstance(raw, dict):
        raise ValueError("not an object")
    for field in ("source", "sourcefile"):
        if not isinstance(raw.get(field), str) or not raw[field].strip():
            raise ValueError(f"missing {field}")
    line = as_int(raw.get("line"))
    if line is None or line < 1:
        raise ValueError("line must be an integer of 1 or more")
    side = raw.get("side", "new")
    if side not in ("new", "old"):
        raise ValueError("side must be 'new' or 'old'")
    source = clean_source(raw["source"])
    if not source:
        raise ValueError("empty source")
    if len(source.splitlines()) > MAX_SOURCE_LINES:
        warn(f"source is over {MAX_SOURCE_LINES} lines at {raw['sourcefile']}:{line}")
    out = {
        "source": source,
        "sourcefile": clean_path(raw["sourcefile"], strip_prefixes),
        "line": line,
        "side": side,
    }
    out["explanation"] = validate_explanation(raw.get("explanation"), f"{out['sourcefile']}:{line}", warn)
    details = raw.get("details")
    if isinstance(details, str) and details.strip():
        out["details"] = clean_details(details)
        if sentence_count(out["details"]) > MAX_DETAILS_SENTENCES:
            warn(f"details is over {MAX_DETAILS_SENTENCES} sentences at {out['sourcefile']}:{line}")
    if raw.get("lineEnd") is not None:
        end = as_int(raw["lineEnd"])
        if end is None or end < line:
            warn(f"lineEnd ignored at {out['sourcefile']}:{line}: it must be an integer at or after line")
        else:
            out["lineEnd"] = end
    for field in ("suggestion", "evidence"):
        value = raw.get(field)
        if isinstance(value, str) and value.strip():
            out[field] = one_line(value)
    why = raw.get("why")
    if isinstance(why, str) and why.strip():
        out["why"] = one_line(why)
        if len(out["why"].split()) > MAX_WHY_WORDS:
            warn(f"why is over {MAX_WHY_WORDS} words at {out['sourcefile']}:{line}")
    else:
        warn(f"no why at {out['sourcefile']}:{line}")
    if "suggestion" in out and sentence_count(out["suggestion"]) > MAX_SENTENCES:
        warn(f"suggestion is over {MAX_SENTENCES} sentences at {out['sourcefile']}:{line}")
    return out


def failed_envelope(key, reason):
    return {"agent": key, "status": "failed", "summary": reason, "findings": []}


def normalize_envelope(key, raw, strip_prefixes=()):
    """(envelope, warnings). An unusable envelope becomes a failed one, never an empty clean one."""
    warnings = []

    def warn(msg):
        warnings.append(f"{key}: {msg}")

    if not isinstance(raw, dict):
        return failed_envelope(key, "invalid result: not a JSON object"), warnings
    status = raw.get("status")
    if status not in STATUSES:
        return failed_envelope(key, f"invalid result: status must be one of {list(STATUSES)}"), warnings
    findings_raw = raw.get("findings", [])
    if not isinstance(findings_raw, list):
        return failed_envelope(key, "invalid result: findings is not a list"), warnings
    if raw.get("agent") not in (None, key):
        warn(f"envelope names agent {raw.get('agent')!r}")
    summary = one_line(raw.get("summary") or "")
    if status == "not_applicable" and findings_raw:
        warn("not_applicable envelope carried findings; ignored")
        findings_raw = []
    findings, dropped = [], 0
    for i, f in enumerate(findings_raw, 1):
        try:
            findings.append(validate_finding(f, strip_prefixes, warn))
        except ValueError as e:
            dropped += 1
            warn(f"finding {i} dropped: {e}")
    if dropped:
        summary = f"{summary} ({plural(dropped, 'malformed finding')} dropped)".strip()
    return {"agent": key, "status": status, "summary": summary, "findings": findings}, warnings


def counts_of(findings):
    counts = {s: 0 for s in ("broken", "conditional", "ugly", "nit")}
    for f in findings:
        counts[f["severity"]] += 1
    return counts


# ---- roster ----------------------------------------------------------------


def agent_roster(review, check_rules=False):
    """Reviewers in dispatch order: lens reviewers, conventions when a core is present, then the rest.

    A review prepared with `only` runs just the reviewers it names, in dispatch order; every other
    reviewer is left out of the roster, so it is never dispatched and never reported as failed."""
    only = review.get("only")
    rules_dir = os.path.join(review.get("plugin") or PLUGIN, "review-rules")
    lenses = [lens for lens in LENS_REVIEWERS if not only or lens[0] in only]
    if review.get("conventions") and (not only or CONVENTIONS[0] in only):
        lenses.append(CONVENTIONS)
    roster = []
    for key, title in lenses:
        rules = os.path.join(rules_dir, f"{key}.md")
        if check_rules and not os.path.isfile(rules):
            raise PrError(f"rules file for {key} is missing: {rules}")
        roster.append({"key": key, "title": title, "agent": "lens:pr-lens", "params": {"lens": key, "rules": rules}})
    for key, title, agent in OTHER_REVIEWERS:
        if only and key not in only:
            continue
        roster.append({"key": key, "title": title, "agent": agent, "params": {}})
    return roster


# ---- collect ---------------------------------------------------------------


def read_json_file(path):
    try:
        with open(path) as f:
            return json.load(f), None
    except FileNotFoundError:
        return None, "no result"
    except (OSError, ValueError) as e:
        return None, f"invalid result: {one_line(e)}"[:200]


def load_review(rdir):
    path = os.path.join(rdir, "review.json")
    if not os.path.isfile(path):
        raise PrError(f"no review at {rdir}: run `prepare` first")
    return cores.read_json(path)


def locate(reader, review, diff, finding, hunks=None):
    """Check the finding's location and attach its link and the diff rows around it. None when the file is not there to be reviewed."""
    pr = review["pr"]
    side = finding["side"]
    path = finding["sourcefile"]
    rev = pr["base_sha"] if side == "old" else pr["head_sha"]
    lines = reader.lines(rev, path)
    line, line_end = finding["line"], finding.get("lineEnd")
    if lines is None:
        if side == "new" and path not in diff["deleted"]:
            return None
        location = "unverified"
    else:
        location, line, line_end = check_location(finding["source"], lines, line, line_end)
    out = dict(finding, line=line, location=location)
    if line_end:
        out["lineEnd"] = line_end
    if pr.get("local"):
        link = None
    else:
        link = build_link(pr, path, line, line_end, side, diff)
    if link:
        out["link"] = link
    view = hunk_view(hunks or {}, path, line, line_end, side)
    if view is None and lines is not None:
        view = context_view(lines, line, line_end, side)
    if view is not None:
        out["hunk"] = view
    return out


def cmd_collect(rdir):
    review = load_review(rdir)
    ws = review["workspace"]["path"]
    prefixes = list(dict.fromkeys([ws, os.path.realpath(ws), review["repo"], os.path.realpath(review["repo"])]))
    diff = {"new": {}, "old": {}, "deleted": set()}
    hunks = {}
    if os.path.isfile(review["diff"]):
        with open(review["diff"]) as f:
            text = f.read()
        diff, hunks = parse_diff(text), parse_hunks(text)
    reader = FileReader(review["repo"])
    agents, findings, warnings = [], [], []
    for entry in agent_roster(review):
        key = entry["key"]
        raw, problem = read_json_file(os.path.join(review["findings_dir"], f"{key}.json"))
        if problem:
            env, w = failed_envelope(key, problem), []
        else:
            env, w = normalize_envelope(key, raw, prefixes)
        warnings += w
        kept = []
        for f in env["findings"]:
            located = locate(reader, review, diff, f, hunks)
            if located is None:
                warnings.append(f"{key}: finding dropped: {f['sourcefile']} is not in the PR head")
                continue
            located.update(agent=key, id=f"{key}-{len(kept) + 1}")
            kept.append(located)
        findings += kept
        agents.append({"key": key, "title": entry["title"], "status": env["status"],
                       "summary": env["summary"], "count": len(kept)})
    collected = {"agents": agents, "findings": findings, "warnings": warnings}
    path = os.path.join(rdir, "collected.json")
    cores.write_json(path, collected)
    stale = os.path.join(rdir, TRIAGE_DIR)
    if os.path.isdir(stale):
        shutil.rmtree(stale)
    return {
        "collected": path,
        "agents": len(agents),
        "findings": len(findings),
        "ids": [f["id"] for f in findings],
        "failed": [a["key"] for a in agents if a["status"] == "failed"],
        "unverified": sum(1 for f in findings if f["location"] == "unverified"),
        "warnings": warnings,
    }


# ---- triage ----------------------------------------------------------------

TRIAGE_DIR = "triage"


def cmd_triage_merge(rdir):
    """Merge the per-finding rows the pr-triage agent wrote into triaged.json.

    Findings from different reviewers at the same file and line are linked as `also_found_by`."""
    path = os.path.join(rdir, "collected.json")
    if not os.path.isfile(path):
        raise PrError(f"no collected.json at {rdir}: run `collect` first")
    findings = cores.read_json(path)["findings"]
    by_place = {}
    for f in findings:
        by_place.setdefault((f["sourcefile"], f["line"]), []).append(f)
    rows, missing, warnings = [], [], []
    for f in findings:
        raw, problem = read_json_file(os.path.join(rdir, TRIAGE_DIR, f"{f['id']}.json"))
        if problem or not isinstance(raw, dict):
            missing.append(f["id"])
            if problem != "no result":
                warnings.append(f"{f['id']}: triage row ignored: {problem or 'expected an object'}")
            continue
        also = [o["id"] for o in by_place[(f["sourcefile"], f["line"])] if o["agent"] != f["agent"]]
        rows.append(dict(raw, id=f["id"], also_found_by=also))
    out = os.path.join(rdir, "triaged.json")
    cores.write_json(out, {"verdicts": rows})
    return {"triaged": out, "rows": len(rows), "missing": missing, "warnings": warnings}


# ---- compose ---------------------------------------------------------------


def pr_label(pr):
    """What the review covers, as a short phrase: owner/repo#n for a PR, repo and change id for a local revision."""
    if pr.get("local"):
        return f"{pr['repo']} {pr['number']}"
    if pr.get("stack"):
        return f"{pr['owner']}/{pr['repo']} stack #{pr['stack'][0]['number']} to #{pr['stack'][-1]['number']}"
    return f"{pr['owner']}/{pr['repo']}#{pr['number']}"


def overview_summary(pr, agents, findings, refuted=0):
    """At most four sentences, written from the counts alone."""
    head7 = pr["head_sha"][:7]
    parts = [f"{plural(len(agents), 'reviewer')} covered {pr_label(pr)} at {head7}."]
    counts = counts_of(findings)
    if findings:
        line = (f"They reported {plural(len(findings), 'finding')}: {counts['broken']} broken, "
                f"{counts['conditional']} conditional, {counts['ugly']} ugly and "
                f"{plural(counts['nit'], 'nit')}")
        line += f", and triage refuted {refuted}." if refuted else "."
        parts.append(line)
    else:
        parts.append("No reviewer reported an issue.")
    failed = [a["title"] for a in agents if a["status"] == "failed"]
    if failed:
        parts.append(f"{plural(len(failed), 'reviewer')} failed and is missing from this review: {', '.join(failed)}."
                     if len(failed) == 1 else
                     f"{plural(len(failed), 'reviewer')} failed and are missing from this review: {', '.join(failed)}.")
    clean = sum(1 for a in agents if a["status"] == "done" and not sum(a["counts"].values()))
    skipped = sum(1 for a in agents if a["status"] == "not_applicable")
    if clean or skipped:
        bits = ([f"{clean} found nothing"] if clean else []) + ([f"{skipped} did not apply"] if skipped else [])
        parts.append(" and ".join(bits).capitalize() + ".")
    return " ".join(parts)


def read_triage(rdir, findings):
    """(verdicts by finding id, warnings). A broken triage file costs the verdicts, not the page."""
    path = os.path.join(rdir, "triaged.json")
    if not os.path.isfile(path):
        return {}, []
    raw, problem = read_json_file(path)
    if problem or not isinstance(raw, dict) or not isinstance(raw.get("verdicts"), list):
        reason = problem or "expected an object with a verdicts list"
        return {}, [f"triaged.json ignored: {reason}"]
    known = {f["id"] for f in findings}
    out, warnings = {}, []
    for v in raw["verdicts"]:
        if not isinstance(v, dict) or v.get("id") not in known or v.get("verdict") not in VERDICTS:
            continue
        also = [i for i in (v.get("also_found_by") or []) if i in known and i != v["id"]]
        out[v["id"]] = {"verdict": v["verdict"], "reason": one_line(v.get("reason") or ""), "also": also}
        if v.get("severity") in SEVERITIES:
            out[v["id"]]["severity"] = v["severity"]
        if v.get("about_comment") is True:
            out[v["id"]]["about_comment"] = True
        if v["verdict"] == "refuted":
            if v.get("cause") in CAUSES:
                out[v["id"]]["cause"] = v["cause"]
            else:
                warnings.append(f"{v['id']}: refuted without a valid cause (one of {', '.join(CAUSES)})")
    return out, warnings


CATEGORIES = [
    ("broken", "Broken",
     "Wrong on the ordinary path every time, incorrect writes on stored data, or exploitable security flaws.",
     "Nothing broken."),
    ("conditional", "Conditional",
     "Wrong only for a particular input, state or timing: races, concurrency, edge cases, broken invariants.",
     "Nothing conditional."),
    ("ugly", "Ugly",
     "Conformance, standards, performance, consistency, design simplification and deduplication.",
     "Nothing ugly."),
    ("nits", "Nits", "Non-logic concerns: styling, neatness, local cleanliness, and other superficials.", "No nits."),
    ("refuted", "Refuted", "The check against the code found these wrong; each card carries the reason.",
     "Nothing was refuted."),
]
SEVERITY_CATEGORY = {"broken": "broken", "conditional": "conditional", "ugly": "ugly", "nit": "nits"}
UNRATED_SEVERITY = "conditional"

TEST_DIRS = {"test", "tests", "__tests__", "testdata", "testutil", "testutils", "e2e"}
TEST_SUFFIXES = ("_test.go", "_test.py", "test.java", "tests.java", "test.kt", "tests.cs", "test.cs", "_test.rb",
                 "_spec.rb", "_test.rs")


def is_test_path(path):
    """Whether a file is test code, by its name and directories alone."""
    parts = path.lower().split("/")
    name = parts[-1]
    return (any(p in TEST_DIRS for p in parts[:-1])
            or name.endswith(TEST_SUFFIXES)
            or (name.startswith("test_") and name.endswith(".py"))
            or ".test." in name or ".spec." in name)


def rate_findings(findings, triage):
    """(findings with the severity triage gave them, `test` set on test-code files and `about_comment` as triage tagged it, warnings).
    Triage owns severity: the reviewers give none.

    A finding triage did not rate shows as conditional, so it is never hidden, and a warning says so."""
    rated, unrated = [], []
    for f in findings:
        sev = (triage.get(f["id"]) or {}).get("severity")
        if sev not in SEVERITIES:
            unrated.append(f["id"])
            sev = UNRATED_SEVERITY
        tags = {}
        if is_test_path(f["sourcefile"]):
            tags["test"] = True
        if (triage.get(f["id"]) or {}).get("about_comment"):
            tags["about_comment"] = True
        rated.append(dict(f, severity=sev, **tags))
    warnings = []
    if unrated:
        warnings.append(f"{len(unrated)} finding(s) had no severity from triage and show as {UNRATED_SEVERITY}: "
                        + ", ".join(unrated))
    return rated, warnings


def categorize(findings, triage):
    """Findings by top-level tab: refuted ones apart (any severity), the rest by severity."""
    groups = {key: [] for key, _, _, _ in CATEGORIES}
    for f in findings:
        t = triage.get(f["id"])
        key = "refuted" if t and t["verdict"] == "refuted" else SEVERITY_CATEGORY[f["severity"]]
        groups[key].append(f)
    return groups


def build_spec(review, collected, triage):
    pr = review["pr"]
    agents = collected["agents"]
    findings = collected["findings"]
    titles = {a["key"]: a["title"] for a in agents}
    by_id = {f["id"]: f for f in findings}
    refuted = sum(1 for v in triage.values() if v["verdict"] == "refuted")

    def spec_finding(f):
        out = dict(f)
        t = triage.get(f["id"])
        if t:
            out["verdict"] = t["verdict"]
            if t["reason"]:
                out["reason"] = t["reason"]
            if t.get("cause"):
                out["cause"] = t["cause"]
            if t["also"]:
                out["also_found_by"] = [{"key": by_id[i]["agent"], "title": titles[by_id[i]["agent"]], "id": i}
                                        for i in t["also"]]
        return out

    groups = categorize(findings, triage)
    tabs = []
    for key, label, lede, empty in CATEGORIES:
        mine = groups[key]
        tab = {"key": key, "title": f"{label} {len(mine)}", "lede": lede}
        if not mine:
            tab["blocks"] = [{"type": "findings", "findings": [], "empty": empty}]
        else:
            tab["children"] = []
            for a in agents:
                own = sorted((f for f in mine if f["agent"] == a["key"]),
                             key=lambda f: (bool(f.get("test")), SEVERITY_RANK[f["severity"]], f["sourcefile"], f["line"]))
                if own:
                    tab["children"].append({
                        "key": a["key"], "title": f"{a['title']} {len(own)}",
                        "blocks": [{"type": "findings", "findings": [spec_finding(f) for f in own]}]})
        tabs.append(tab)
    roster = [{"key": a["key"], "title": a["title"], "status": a["status"], "summary": a["summary"],
               "counts": a["counts"]} for a in agents]
    local = bool(pr.get("local"))
    stacked = bool(pr.get("stack"))
    if local:
        eyebrow = f"{pr['repo']} · {pr['number']} · {pr['head_sha'][:7]} · by {pr['author']}"
    elif stacked:
        eyebrow = (f"{pr['owner']}/{pr['repo']} · stack #{pr['stack'][0]['number']} to #{pr['stack'][-1]['number']} · "
                   f"{pr['head_sha'][:7]} · by {pr['author']}")
    else:
        eyebrow = f"{pr['owner']}/{pr['repo']} #{pr['number']} · {pr['head_sha'][:7]} · by {pr['author']}"
    return {
        "title": "Quick Review" if local else "Stack Review" if stacked else "PR Review",
        "eyebrow": eyebrow,
        "pr": {k: pr.get(k) for k in ("title", "url", "number", "author", "base", "head", "head_sha",
                                      "files", "additions", "deletions") if pr.get(k) is not None},
        "overview": {
            "summary": overview_summary(pr, agents, findings, refuted),
            "blocks": [{"type": "roster", "agents": roster}],
        },
        "tabs": tabs,
    }


def under_spec_base(path):
    base = os.path.realpath(SPEC_BASE)
    real = os.path.realpath(path)
    return real.startswith(base + os.sep)


def cmd_compose(rdir, out):
    if not under_spec_base(out):
        raise PrError(f"--out must sit under {SPEC_BASE}: the page build reads and writes only there")
    review = load_review(rdir)
    path = os.path.join(rdir, "collected.json")
    if not os.path.isfile(path):
        raise PrError(f"no collected.json at {rdir}: run `collect` first")
    collected = cores.read_json(path)
    triage, warnings = read_triage(rdir, collected["findings"])
    rated, rate_warnings = rate_findings(collected["findings"], triage)
    warnings += rate_warnings
    agents = []
    for a in collected["agents"]:
        counts = counts_of([f for f in rated if f["agent"] == a["key"]])
        agents.append({k: v for k, v in dict(a, counts=counts).items() if k != "count"})
    collected = dict(collected, findings=rated, agents=agents)
    spec = build_spec(review, collected, triage)
    os.makedirs(os.path.dirname(os.path.realpath(out)), exist_ok=True)
    cores.write_json(out, spec)
    counts = {key: len(found) for key, found in categorize(rated, triage).items()}
    return {"spec": out, "tabs": [t["key"] for t in spec["tabs"]], "counts": counts,
            "roster": len(spec["overview"]["blocks"][0]["agents"]), "triaged": len(triage), "warnings": warnings}


# ---- prepare ---------------------------------------------------------------


def clone_url(owner, repo):
    return cores.clone_url(owner, repo)


def gh_json(cmd):
    out = cores.must(cmd)
    try:
        return json.loads(out)
    except ValueError as e:
        raise PrError(f"{' '.join(cmd[:3])} returned invalid JSON: {e}")


def fetch_meta(url, number):
    meta = gh_json(["gh", "pr", "view", url, "--json", GH_FIELDS])
    if meta.get("number") != number:
        raise PrError(f"gh returned PR #{meta.get('number')} for {url}")
    for field in ("headRefName", "baseRefName", "headRefOid"):
        if not isinstance(meta.get(field), str) or not meta[field]:
            raise PrError(f"gh did not report {field} for {url}")
    return meta


def remote_urls(clone):
    out = cores.jj(clone, "git", "remote", "list")
    urls = {}
    for line in out.splitlines():
        parts = line.split(None, 1)
        if len(parts) == 2:
            urls[parts[0]] = parts[1].strip()
    return urls


def ensure_remote(clone, name, url):
    have = remote_urls(clone)
    if name not in have:
        cores.jj(clone, "git", "remote", "add", name, url)
    elif have[name] != url:
        cores.jj(clone, "git", "remote", "set-url", name, url)


def ensure_clone(owner, repo, clone):
    cores.ensure_clone(clone_url(owner, repo), clone)


def ensure_default_branch(owner, repo, clone, repo_home):
    """The repo's default branch, remembered, and wired in as the clone's trunk()."""
    path = os.path.join(repo_home, "default-branch")
    if os.path.isfile(path):
        return cores.read_text(path)
    info = gh_json(["gh", "repo", "view", f"{owner}/{repo}", "--json", "defaultBranchRef"])
    name = (info.get("defaultBranchRef") or {}).get("name")
    if not name:
        raise PrError(f"{owner}/{repo} reports no default branch")
    cores.jj(clone, "config", "set", "--repo", "revset-aliases.'trunk()'",
             f"remote_bookmarks(exact:{q(name)}, exact:\"origin\")")
    with open(path, "w") as f:
        f.write(name + "\n")
    return name


def fork_remote_name(login):
    return "pr-fork-" + re.sub(r"[^a-z0-9_-]", "-", login.lower())


def fetch_branches(clone, remote, branches):
    wanted = list(dict.fromkeys(branches))
    args = ["git", "fetch", "--remote", remote]
    for b in wanted:
        args += ["--branch", f"exact:{q(b)}"]
    try:
        cores.jj(clone, *args)
    except cores.CoreError as e:
        raise PrError(f"cannot fetch {', '.join(wanted)} from {remote}: {e}")


def resolve_head(clone, meta, remote):
    """The PR head commit: the reported one, else the tip of the fetched branch."""
    oid = meta["headRefOid"]
    try:
        return cores.commit_of(clone, oid), None
    except cores.CoreError:
        pass
    tip = f"remote_bookmarks(exact:{q(meta['headRefName'])}, exact:{q(remote)})"
    try:
        return cores.commit_of(clone, tip), oid
    except cores.CoreError:
        raise PrError(
            f"the PR head {oid[:12]} ({meta['headRefName']}) cannot be fetched from {remote}; "
            "a merged or closed PR whose branch was deleted cannot be reviewed")


def add_workspace(clone, name, commit, path):
    """A jj workspace at commit; a stale record of the same name from a deleted directory is forgotten first."""
    cores.runner(["jj", "--no-pager", "-R", clone, "workspace", "forget", name])
    cores.jj(clone, "workspace", "add", "--name", name, "-r", commit, path)


def forget_workspace(clone, name, path):
    code, _, _ = cores.runner(["jj", "--no-pager", "-R", clone, "workspace", "forget", name])
    if os.path.isdir(path):
        shutil.rmtree(path)
    return code == 0


def pr_diff(url, clone, base_commit, head_commit, stacked=False):
    """GitHub's own diff, else jj's diff of the same range when GitHub refuses (it caps large PRs).

    A stack has no diff of its own on GitHub, so jj always gives the range from the base to the top head."""
    if not stacked:
        code, out, _ = cores.runner(["gh", "pr", "diff", url])
        if code == 0 and out.strip():
            return out if out.endswith("\n") else out + "\n"
    return cores.jj(clone, "diff", "--git", "--from", base_commit, "--to", head_commit) + "\n"


def order_stack(metas):
    """The PRs of one lineage, bottom first: each one's base branch is the head branch of the one below."""
    heads = {m["headRefName"] for m in metas}
    if len(heads) != len(metas):
        raise PrError("two of the PRs share a head branch, so they are not one stack")
    bottoms = [m for m in metas if m["baseRefName"] not in heads]
    if len(bottoms) != 1:
        raise PrError("the PRs are not one lineage: exactly one must sit on a branch outside the set")
    ordered = [bottoms[0]]
    while len(ordered) < len(metas):
        above = [m for m in metas if m["baseRefName"] == ordered[-1]["headRefName"]]
        if len(above) != 1:
            raise PrError(f"the PRs are not one lineage: {len(above)} of them sit on {ordered[-1]['headRefName']}")
        ordered.append(above[0])
    return ordered


def cmd_stack(url):
    """The open PRs of the stack a PR is in, below it and above it.

    Below: follow each base branch to the PR that has it as its head, until a base branch is no open PR's
    head (trunk). Above: follow each head branch to the PR that has it as its base, until none does.
    Bottom first, top PR last; `given` is the PR the url named."""
    owner, repo, number = parse_pr_url(url)
    meta = fetch_meta(url, number)
    repo_slug = f"{owner}/{repo}"

    def neighbour(flag, branch, seen, side):
        found = gh_json(["gh", "pr", "list", "--repo", repo_slug, "--state", "open", flag, branch,
                         "--json", "number,url,headRefName,baseRefName,isCrossRepository", "--limit", "10"])
        key = "headRefName" if flag == "--head" else "baseRefName"
        found = [p for p in found if p.get(key) == branch and not p.get("isCrossRepository")
                 and p.get("number") not in seen]
        if len(found) > 1:
            numbers = ", ".join(f"#{p['number']}" for p in found)
            raise PrError(f"{numbers} are all open PRs {side} branch {branch}: name the stack's PRs explicitly")
        if found and len(seen) >= MAX_STACK:
            raise PrError(f"the stack around {url} is more than {MAX_STACK} PRs deep: name the PRs explicitly")
        return fetch_meta(found[0]["url"], found[0]["number"]) if found else None

    seen = {number}
    below, cur = [], meta
    while (nxt := neighbour("--head", cur["baseRefName"], seen, "with head")) is not None:
        below.append(nxt)
        seen.add(nxt["number"])
        cur = nxt
    above, cur = [], meta
    while (nxt := neighbour("--base", cur["headRefName"], seen, "on")) is not None:
        above.append(nxt)
        seen.add(nxt["number"])
        cur = nxt
    chain = below[::-1] + [meta] + above
    return {"owner": owner, "repo": repo, "given": number, "prs": [
        {"number": m["number"], "url": m.get("url") or "", "title": m.get("title") or "",
         "author": (m.get("author") or {}).get("login") or "unknown", "base": m["baseRefName"],
         "head": m["headRefName"], "state": m.get("state") or ""} for m in chain]}


def parse_only(raw):
    """The reviewers a restricted review runs, from a comma list, or None for all of them."""
    keys = list(dict.fromkeys(k.strip() for k in (raw or "").split(",") if k.strip()))
    known = [k for k, _ in LENS_REVIEWERS] + [CONVENTIONS[0]] + [k for k, _, _ in OTHER_REVIEWERS]
    bad = [k for k in keys if k not in known]
    if bad:
        raise PrError(f"--only takes reviewers from {', '.join(known)}; not {', '.join(bad)}")
    return keys or None


def cmd_prepare(urls, only=None, focus=""):
    """Prepare a review of one PR, or of several PRs that form one lineage as a single change.

    The reviewed change is the top PR's head against the fork point of the bottom PR's base."""
    urls = [urls] if isinstance(urls, str) else list(urls)
    parsed = [parse_pr_url(u) for u in urls]
    if len({(o, r) for o, r, _ in parsed}) != 1:
        raise PrError("the PRs are in different repositories, so they are not one stack")
    if len({n for _, _, n in parsed}) != len(parsed):
        raise PrError("the same PR is listed twice")
    owner, repo, _ = parsed[0]
    slug = cores.gh_slug(owner, repo)
    home = lens_home()
    repo_home = cores.repo_home(home, slug)
    clone = os.path.join(repo_home, "repo")
    metas = [fetch_meta(u, n) for u, (_, _, n) in zip(urls, parsed)]
    for m in metas:
        if not m.get("headRepository") or not m.get("headRepositoryOwner"):
            raise PrError(f"the head repository of #{m['number']} is gone, so its code cannot be fetched")
    stacked = len(metas) > 1
    if stacked:
        metas = order_stack(metas)
    meta, bottom = metas[-1], metas[0]
    number = meta["number"]
    url = (meta.get("url") or "") if stacked else urls[0]

    ensure_clone(owner, repo, clone)
    default = ensure_default_branch(owner, repo, clone, repo_home)
    cross = bool(meta.get("isCrossRepository"))
    base_ref, head_ref = bottom["baseRefName"], meta["headRefName"]
    fetch_branches(clone, "origin", [default, base_ref] + ([] if cross else [head_ref]))
    remote = "origin"
    if cross:
        head_owner = meta["headRepositoryOwner"]["login"]
        remote = fork_remote_name(head_owner)
        ensure_remote(clone, remote, clone_url(head_owner, meta["headRepository"]["name"]))
        fetch_branches(clone, remote, [head_ref])

    head_commit, reported = resolve_head(clone, meta, remote)
    base_rev = f"remote_bookmarks(exact:{q(base_ref)}, exact:\"origin\")"
    try:
        base_tip = cores.commit_of(clone, base_rev)
        base_commit = cores.commit_of(clone, f"fork_point({base_tip} | {head_commit})")
    except cores.CoreError:
        raise PrError(f"cannot find where {head_ref} branches from {base_ref}; the base branch is not fetchable")

    label = f"{bottom['number']}to{number}" if stacked else str(number)
    rdir = os.path.join(repo_home, "prs", f"{label}-{head_commit[:7]}")
    os.makedirs(os.path.join(rdir, "findings"), exist_ok=True)
    ws_path = os.path.join(rdir, "workspace")
    ws_name = f"pr-{slug}-{os.path.basename(rdir)}"
    if not os.path.isdir(ws_path):
        add_workspace(clone, ws_name, head_commit, ws_path)

    diff_path = os.path.join(rdir, "diff.patch")
    if not os.path.isfile(diff_path):
        with open(diff_path, "w") as f:
            f.write(pr_diff(url, clone, base_commit, head_commit, stacked))
    with open(diff_path) as f:
        diff = parse_diff(f.read())

    changed = sorted(set(diff["new"]) | set(diff["old"]) | diff["deleted"])
    pr = {
        "url": meta.get("url") or url, "owner": owner, "repo": repo, "number": number,
        "title": meta.get("title") or "", "author": (meta.get("author") or {}).get("login") or "unknown",
        "body": meta.get("body") or "", "state": meta.get("state") or "",
        "base": base_ref, "head": head_ref, "head_sha": head_commit, "base_sha": base_commit,
        "files": meta.get("changedFiles"), "additions": meta.get("additions"),
        "deletions": meta.get("deletions"),
    }
    if stacked:
        pr["stack"] = [{"number": m["number"], "url": m.get("url") or "", "title": m.get("title") or "",
                        "base": m["baseRefName"], "head": m["headRefName"]} for m in metas]
        pr["title"] = f"Stack of {len(metas)} PRs ending at: {meta.get('title') or ''}"
        pr["body"] = "\n\n".join(f"## #{m['number']} {m.get('title') or ''}\n{m.get('body') or ''}" for m in metas)
        pr["files"] = len(changed)
        pr["additions"] = sum(m.get("additions") or 0 for m in metas)
        pr["deletions"] = sum(m.get("deletions") or 0 for m in metas)
    review = {
        "mode": "stack" if stacked else "pr",
        "only": only,
        "focus": focus.strip(),
        "pr": pr,
        "dir": rdir,
        "repo": clone,
        "repo_home": repo_home,
        "slug": slug,
        "workspace": {"path": ws_path, "name": ws_name},
        "diff": diff_path,
        "conventions": cores.resolve(home, slug, "conventions", changed),
        "findings_dir": os.path.join(rdir, "findings"),
        "plugin": PLUGIN,
    }
    if reported:
        review["pr"]["head_reported"] = reported
    cores.write_json(os.path.join(rdir, "review.json"), review)
    return review


def cmd_prepare_local(rev, focus="", full=False):
    """Prepare a review of a revision in the repo the command runs in, with no PR or clone.

    The reviewed change is heads(rev); its base is where the range's roots branch from. A read-only jj
    workspace at the head gives the reviewers a tree to read, and cleanup forgets it again."""
    repo = os.path.realpath(cores.must(["jj", "--no-pager", "root"]))
    name = os.path.basename(repo)
    slug = cores.repo_slug(repo)
    head = cores.commit_of(repo, f"heads({rev})")
    base = cores.commit_of(repo, f"fork_point(roots({rev})-)")
    diff_text = cores.jj(repo, "diff", "--git", "--from", base, "--to", head)
    if not diff_text.strip():
        raise PrError(f"{rev!r} has no changes to review: it is empty (name a revision that carries the change)")
    diff = parse_diff(diff_text + "\n")

    def show(template):
        return cores.jj(repo, "log", "--no-graph", "-r", head, "-T", template)

    description = show("description").strip()
    change = show("change_id.shortest(8)")
    repo_home = cores.repo_home(lens_home(), slug)
    reviews = os.path.join(repo_home, "reviews")
    os.makedirs(reviews, exist_ok=True)
    # each review of a head is its own directory, so an earlier run's findings are never read as this one's
    rdir = tempfile.mkdtemp(prefix=f"{head[:7]}-", dir=reviews)
    os.makedirs(os.path.join(rdir, "findings"))
    ws_path = os.path.join(rdir, "workspace")
    ws_name = f"quick-{os.path.basename(rdir)}"
    add_workspace(repo, ws_name, head, ws_path)
    diff_path = os.path.join(rdir, "diff.patch")
    with open(diff_path, "w") as f:
        f.write(diff_text + "\n")
    review = {
        "mode": "local",
        "only": None if full else list(LOCAL_REVIEWERS),
        "focus": focus.strip(),
        "pr": {
            "local": True, "url": "", "owner": name, "repo": name, "number": change,
            "title": (description.splitlines() or ["(no description)"])[0], "author": show("author.name()") or "unknown",
            "body": description, "state": "", "base": base[:7], "head": rev, "head_sha": head, "base_sha": base,
            "files": len(set(diff["new"]) | set(diff["old"]) | diff["deleted"]), "additions": None, "deletions": None,
        },
        "dir": rdir,
        "repo": repo,
        "repo_home": repo_home,
        "slug": slug,
        "workspace": {"path": ws_path, "name": ws_name},
        "diff": diff_path,
        "conventions": [],
        "findings_dir": os.path.join(rdir, "findings"),
        "plugin": PLUGIN,
    }
    cores.write_json(os.path.join(rdir, "review.json"), review)
    return review


# ---- other commands --------------------------------------------------------


def cmd_agents(rdir):
    return {"agents": agent_roster(load_review(rdir), check_rules=True)}


def cmd_cleanup(rdir):
    review = load_review(rdir)
    ws = review["workspace"]
    forgotten = forget_workspace(review["repo"], ws["name"], ws["path"])
    return {"cleaned": rdir, "workspace_forgotten": forgotten}


# ---- cli -------------------------------------------------------------------


def build_parser():
    p = argparse.ArgumentParser(prog="prctl.py")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("stack")
    s.add_argument("--pr", required=True, help="any PR of the stack: https://github.com/<owner>/<repo>/pull/<n>")
    s = sub.add_parser("prepare")
    s.add_argument("--pr", required=True, action="append",
                   help="https://github.com/<owner>/<repo>/pull/<n>; repeat for each PR of one stack")
    s.add_argument("--only", help="comma list of reviewers to run (any lens, conventions, generic, adversarial); default all")
    s.add_argument("--focus", default="", help="what the user asked the reviewers to look at closely")
    s = sub.add_parser("prepare-local")
    s.add_argument("--rev", required=True, help="a jj revset naming the change, in the current repo")
    s.add_argument("--full", action="store_true", help="run every lens reviewer, not just the quick pair")
    s.add_argument("--focus", default="", help="what the user asked the reviewers to look at closely")
    for name in ("agents", "collect", "triage-merge", "cleanup"):
        sub.add_parser(name).add_argument("--review", required=True, help="the review directory prepare printed")
    s = sub.add_parser("compose")
    s.add_argument("--review", required=True)
    s.add_argument("--out", required=True, help="spec path, under /tmp")
    return p


def main(argv=None):
    a = build_parser().parse_args(argv)
    try:
        if a.cmd == "stack":
            out = cmd_stack(a.pr)
        elif a.cmd == "prepare":
            out = cmd_prepare(a.pr, parse_only(a.only), a.focus)
        elif a.cmd == "prepare-local":
            out = cmd_prepare_local(a.rev, a.focus, a.full)
        elif a.cmd == "agents":
            out = cmd_agents(a.review)
        elif a.cmd == "collect":
            out = cmd_collect(a.review)
        elif a.cmd == "triage-merge":
            out = cmd_triage_merge(a.review)
        elif a.cmd == "compose":
            out = cmd_compose(a.review, a.out)
        else:
            out = cmd_cleanup(a.review)
    except (PrError, cores.CoreError) as e:
        print(json.dumps({"error": str(e)}))
        return 1
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
