import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cores  # noqa: E402
import prctl  # noqa: E402

HAS_JJ = shutil.which("jj") is not None
HEAD = "h" * 40
BASE = "b" * 40

# the shell's own overview sentence rule (shared/viz-shell/shell.py: sentences)
SHELL_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9`\"'(\[])")

DIFF = """diff --git a/a.go b/a.go
index 111..222 100644
--- a/a.go
+++ b/a.go
@@ -1,3 +1,4 @@
 package a
-func Old() {}
+func New() {}
+func Extra() {}
 var x = 1
@@ -10,2 +11,2 @@
--- a deleted line that starts with dashes
+++ a plus line that starts with pluses
 tail
diff --git a/gone.go b/gone.go
deleted file mode 100644
--- a/gone.go
+++ /dev/null
@@ -1,2 +0,0 @@
-package gone
-var z = 1
diff --git a/old name.go b/new name.go
similarity index 90%
rename from old name.go
rename to new name.go
--- a/old name.go
+++ b/new name.go
@@ -5 +5 @@
-a
+b
"""

PR = {"owner": "o", "repo": "r", "number": 7, "head_sha": HEAD, "base_sha": BASE}


def sh(cwd, *cmd):
    subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True)


def out_of(cwd, *cmd):
    return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class PureTest(unittest.TestCase):
    def test_pr_url_parses_with_trailing_path_and_rejects_the_rest(self):
        self.assertEqual(prctl.parse_pr_url("https://github.com/Veeam/foo.bar/pull/12"), ("Veeam", "foo.bar", 12))
        self.assertEqual(prctl.parse_pr_url("https://github.com/o/r/pull/3/files#diff-x")[2], 3)
        for bad in ("https://github.com/o/r/issues/3", "http://github.com/o/r/pull/3", "https://github.com/o/pull/3",
                    "https://github.com/../r/pull/3", "https://example.com/o/r/pull/3", ""):
            with self.assertRaises(prctl.PrError, msg=bad):
                prctl.parse_pr_url(bad)

    def test_slug_is_lowercase_and_prefixed(self):
        self.assertEqual(cores.gh_slug("Veeam", "Foo"), "gh-veeam-foo")

    def test_revset_strings_are_quoted_and_line_breaks_refused(self):
        self.assertEqual(prctl.q('feat/"x"'), '"feat/\\"x\\""')
        with self.assertRaises(prctl.PrError):
            prctl.q("a\nb")

    # ---- diff and links --------------------------------------------------

    def test_diff_ranges_per_side_include_context_and_survive_dashed_body_lines(self):
        d = prctl.parse_diff(DIFF)
        self.assertEqual(d["new"]["a.go"], [(1, 4), (11, 12)])
        self.assertEqual(d["old"]["a.go"], [(1, 3), (10, 11)])
        self.assertEqual(d["old"]["gone.go"], [(1, 2)])
        self.assertNotIn("gone.go", d["new"])
        self.assertEqual(d["deleted"], {"gone.go"})
        self.assertEqual(d["new"]["new name.go"], [(5, 5)])
        self.assertEqual(d["old"]["old name.go"], [(5, 5)])

    def test_in_diff_link_uses_the_sha256_path_anchor(self):
        d = prctl.parse_diff(DIFF)
        digest = hashlib.sha256(b"a.go").hexdigest()
        self.assertEqual(prctl.build_link(PR, "a.go", 2, None, "new", d),
                         f"https://github.com/o/r/pull/7/files#diff-{digest}R2")
        self.assertEqual(prctl.build_link(PR, "a.go", 2, 3, "new", d),
                         f"https://github.com/o/r/pull/7/files#diff-{digest}R2-R3")
        self.assertEqual(prctl.build_link(PR, "a.go", 2, None, "old", d),
                         f"https://github.com/o/r/pull/7/files#diff-{digest}L2")

    def test_a_range_leaving_its_hunk_links_the_start_line_only(self):
        d = prctl.parse_diff(DIFF)
        link = prctl.build_link(PR, "a.go", 3, 9, "new", d)
        self.assertTrue(link.endswith("R3"), link)

    def test_unchanged_code_links_the_file_at_the_head_or_base_commit(self):
        d = prctl.parse_diff(DIFF)
        self.assertEqual(prctl.build_link(PR, "a.go", 7, 9, "new", d), f"https://github.com/o/r/blob/{HEAD}/a.go#L7-L9")
        self.assertEqual(prctl.build_link(PR, "pkg/new file.go", 4, None, "new", d),
                         f"https://github.com/o/r/blob/{HEAD}/pkg/new%20file.go#L4")
        self.assertEqual(prctl.build_link(PR, "a.go", 7, None, "old", d), f"https://github.com/o/r/blob/{BASE}/a.go#L7")

    # ---- locations -------------------------------------------------------

    FILE = ["package a", "", "func New() {}", "  func   Extra() {}", "}", "var x = 1"]

    def test_source_in_the_claimed_window_is_verified_with_whitespace_normalized(self):
        self.assertEqual(prctl.check_location("func Extra() {}", self.FILE, 4, None), ("verified", 4, None))
        self.assertEqual(prctl.check_location("func New() {}\nfunc Extra() {}", self.FILE, 3, 4),
                         ("verified", 3, 4))

    def test_source_a_few_lines_off_is_adjusted_and_the_range_moves_with_it(self):
        self.assertEqual(prctl.check_location("var x = 1", self.FILE, 3, 4), ("adjusted", 6, 7))
        self.assertEqual(prctl.check_location("package a", self.FILE, 4, None), ("adjusted", 1, None))

    def test_source_nowhere_near_is_unverified_and_keeps_its_line(self):
        self.assertEqual(prctl.check_location("func Missing() {}", self.FILE, 3, None), ("unverified", 3, None))
        self.assertEqual(prctl.check_location("   ", self.FILE, 3, None), ("unverified", 3, None))
        self.assertEqual(prctl.check_location("x", self.FILE, 90, None), ("unverified", 90, None))

    def test_probe_skips_a_punctuation_only_first_line(self):
        self.assertEqual(prctl.probe_line("}\nreturn err"), "return err")
        self.assertEqual(prctl.probe_line("}\n)"), "}")

    # ---- envelopes -------------------------------------------------------

    def finding(self, **over):
        f = {"source": "func New() {}", "sourcefile": "a.go", "line": 2, "explanation": {"if": "this is bad", "then": "that breaks"},
             "why": "Fixture finding"}
        f.update(over)
        return f

    def envelope(self, findings, status="done", **over):
        e = {"agent": "security", "status": status, "summary": "looked", "findings": findings}
        e.update(over)
        return e

    def test_a_valid_envelope_passes_through_normalized(self):
        env, warns = prctl.normalize_envelope("security", self.envelope(
            [self.finding(source="\n  func New() {}  \n\n", details="a\n  b", line="2", lineEnd=3,
                          suggestion="Fix it.", evidence="x=1")]))
        self.assertEqual(warns, [])
        f = env["findings"][0]
        self.assertEqual((f["source"], f["details"], f["line"], f["lineEnd"], f["side"]),
                         ("  func New() {}", "a\n  b", 2, 3, "new"))
        self.assertEqual(f["explanation"], {"if": "this is bad", "then": "that breaks"})
        self.assertEqual((f["suggestion"], f["evidence"]), ("Fix it.", "x=1"))

    def test_unusable_envelopes_become_failed_not_clean(self):
        for raw in ("text", [], {"status": "ok"}, {"status": "done", "findings": "x"}):
            env, _ = prctl.normalize_envelope("security", raw)
            self.assertEqual((env["status"], env["findings"]), ("failed", []))
            self.assertTrue(env["summary"].startswith("invalid result"))

    def test_malformed_findings_are_dropped_and_counted_in_the_summary(self):
        env, warns = prctl.normalize_envelope("security", self.envelope([
            self.finding(), self.finding(line=0), self.finding(sourcefile="/etc/x"),
            self.finding(sourcefile="../x"), self.finding(side="both"), self.finding(explanation={"if": "x"}), "junk"]))
        self.assertEqual(len(env["findings"]), 1)
        self.assertEqual(len(warns), 6)
        self.assertIn("6 malformed findings dropped", env["summary"])

    def test_test_files_are_told_by_name_and_directory(self):
        for path in ("a_test.go", "pkg/x/store_test.go", "tests/helper.py", "src/test_util.py", "web/app.spec.ts",
                     "web/app.test.js", "internal/testdata/x.json", "src/main/FooTest.java", "e2e/run.go"):
            self.assertTrue(prctl.is_test_path(path), path)
        for path in ("a.go", "pkg/latest/x.go", "src/contest.py", "internal/attest/sign.go", "docs/testing.md"):
            self.assertFalse(prctl.is_test_path(path), path)

    def test_a_severity_from_a_reviewer_is_ignored(self):
        env, warns = prctl.normalize_envelope("security", self.envelope([self.finding(severity="broken")]))
        self.assertEqual(warns, [])
        self.assertNotIn("severity", env["findings"][0])

    def test_workspace_prefixes_are_stripped_from_sourcefile(self):
        env, _ = prctl.normalize_envelope("security", self.envelope([self.finding(sourcefile="/ws/pkg/a.go")]),
                                          ["/ws"])
        self.assertEqual(env["findings"][0]["sourcefile"], "pkg/a.go")

    def test_not_applicable_ignores_findings_and_a_bad_line_end_is_ignored(self):
        env, warns = prctl.normalize_envelope("security", self.envelope([self.finding()], status="not_applicable"))
        self.assertEqual((env["status"], env["findings"]), ("not_applicable", []))
        self.assertEqual(len(warns), 1)
        env, warns = prctl.normalize_envelope("security", self.envelope([self.finding(lineEnd=1)]))
        self.assertNotIn("lineEnd", env["findings"][0])
        self.assertEqual(len(warns), 1)

    def test_long_explanations_details_and_sources_warn_without_truncating(self):
        long_part = "One. Two."
        long_details = " ".join(f"Sentence {i}." for i in range(11))
        env, warns = prctl.normalize_envelope("security", self.envelope([self.finding(
            explanation={"if": long_part, "then": "Fine.", "was": long_part},
            details=long_details, source="a\nb\nc\nd\ne")]))
        f = env["findings"][0]
        self.assertEqual((f["explanation"]["if"], f["details"]), (long_part, long_details))
        self.assertEqual(len(warns), 4)

    def test_an_explanation_needs_if_and_then_and_allows_only_was_besides(self):
        for bad in (None, "text", {}, {"if": "x"}, {"then": "x"}, {"if": "x", "then": " "},
                    {"if": "x", "then": "y", "was": ""}, {"if": "x", "then": "y", "because": "z"}):
            env, warns = prctl.normalize_envelope("security", self.envelope([self.finding(explanation=bad)]))
            self.assertEqual(env["findings"], [], bad)
            self.assertEqual(len(warns), 1, bad)
        env, warns = prctl.normalize_envelope("security", self.envelope([self.finding(
            explanation={"if": "a", "then": "b", "was": "c"})]))
        self.assertEqual((warns, env["findings"][0]["explanation"]), ([], {"if": "a", "then": "b", "was": "c"}))

    def test_details_keeps_its_line_breaks_and_is_optional(self):
        table = "| a | b |\n|---|---|\n| 1 | 2 |"
        env, _ = prctl.normalize_envelope("security", self.envelope([self.finding(details=f"\n{table}  \n"),
                                                                       self.finding()]))
        self.assertEqual(env["findings"][0]["details"], table)
        self.assertNotIn("details", env["findings"][1])

    # ---- roster ----------------------------------------------------------

    def plugin_dir(self, keys):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        rules = os.path.join(tmp.name, "review-rules")
        os.makedirs(rules)
        for k in keys:
            open(os.path.join(rules, f"{k}.md"), "w").close()
        return tmp.name

    def test_roster_order_and_conventions_only_when_a_core_is_present(self):
        review = {"plugin": "/p", "conventions": []}
        keys = [a["key"] for a in prctl.agent_roster(review)]
        self.assertEqual(keys[:3], ["blast-radius", "concurrency", "correctness"])
        self.assertEqual(keys[9:], ["code-trim", "generic", "adversarial"])
        self.assertEqual(len(keys), 12)
        self.assertNotIn("decoherence", keys)
        with_core = prctl.agent_roster({"plugin": "/p", "conventions": ["/c/code.md"]})
        self.assertEqual([a["key"] for a in with_core][10:], ["conventions", "generic", "adversarial"])
        first = with_core[0]
        self.assertEqual((first["agent"], first["params"]), ("lens:pr-lens", {
            "lens": "blast-radius", "rules": "/p/review-rules/blast-radius.md"}))
        self.assertEqual(with_core[-1]["agent"], "lens:pr-adversarial")
        self.assertEqual(with_core[-2]["params"], {})

    def test_agents_command_refuses_a_missing_rules_file(self):
        keys = [k for k, _ in prctl.LENS_REVIEWERS]
        plugin = self.plugin_dir(keys[:-1])
        with self.assertRaises(prctl.PrError):
            prctl.agent_roster({"plugin": plugin}, check_rules=True)
        plugin = self.plugin_dir(keys)
        self.assertEqual(len(prctl.agent_roster({"plugin": plugin}, check_rules=True)), 12)

    # ---- summary ---------------------------------------------------------

    def agent(self, key, status="done", broken=0, conditional=0, ugly=0, nit=0):
        return {"key": key, "title": key.title(), "status": status, "summary": "s",
                "counts": {"broken": broken, "conditional": conditional, "ugly": ugly, "nit": nit}}

    def test_summary_never_exceeds_four_sentences_by_the_shells_rule(self):
        pr = dict(PR, number=12)
        findings = [{"severity": "broken"}, {"severity": "nit"}, {"severity": "nit"}]
        agents = [self.agent("a", broken=1), self.agent("b", nit=2), self.agent("c"),
                  self.agent("d", "failed"), self.agent("e", "not_applicable")]
        text = prctl.overview_summary(pr, agents, findings, refuted=1)
        self.assertLessEqual(len(SHELL_SENTENCE.split(text)), 4, text)
        self.assertIn("5 reviewers covered o/r#12 at hhhhhhh.", text)
        self.assertIn("3 findings: 1 broken, 0 conditional, 0 ugly and 2 nits, and triage refuted 1.", text)
        self.assertIn("1 reviewer failed and is missing from this review: D.", text)
        self.assertIn("1 found nothing and 1 did not apply.", text)
        clean = prctl.overview_summary(pr, [self.agent("a")], [])
        self.assertEqual(len(SHELL_SENTENCE.split(clean)), 3)
        self.assertIn("No reviewer reported an issue.", clean)


class ReviewFixture(unittest.TestCase):
    """A prepared review on disk (as `prepare` leaves it) and a runner that serves `jj file show`."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.rdir = os.path.join(self.tmp.name, "prs", "7-hhhhhhh")
        self.ws = os.path.join(self.tmp.name, "ws")
        os.makedirs(os.path.join(self.rdir, "findings"))
        self.pr = dict(PR, title="Add thing", author="al", base="main", head="feat", files=2, additions=3,
                       deletions=1, url="https://github.com/o/r/pull/7")
        self.review = {
            "pr": self.pr, "dir": self.rdir, "repo": os.path.join(self.tmp.name, "clone"),
            "repo_home": self.tmp.name, "slug": "gh-o-r", "workspace": {"path": self.ws, "name": "n"},
            "diff": os.path.join(self.rdir, "diff.patch"),
            "conventions": [], "findings_dir": os.path.join(self.rdir, "findings"), "plugin": "/p",
        }
        with open(self.review["diff"], "w") as f:
            f.write(DIFF)
        cores.write_json(os.path.join(self.rdir, "review.json"), self.review)
        self.files = {
            (HEAD, "a.go"): "package a\nfunc New() {}\nfunc Extra() {}\nvar x = 1\n",
            (BASE, "old.go"): "package old\nfunc Gone() {}\n",
        }
        self.real_runner = cores.runner
        cores.runner = self.fake_runner
        self.addCleanup(lambda: setattr(cores, "runner", self.real_runner))

    def fake_runner(self, cmd, cwd=None, env=None):
        if "file" in cmd and "show" in cmd:
            rev = cmd[cmd.index("-r") + 1]
            path = cmd[-1][len("root-file:"):].strip('"')
            if (rev, path) in self.files:
                return 0, self.files[(rev, path)], ""
        return 1, "", "not found"

    def write_envelope(self, key, body):
        with open(os.path.join(self.rdir, "findings", f"{key}.json"), "w") as f:
            f.write(body if isinstance(body, str) else json.dumps(body))

    @staticmethod
    def f(**over):
        base = {"source": "func New() {}", "sourcefile": "a.go", "line": 2, "explanation": {"if": "this is bad", "then": "that breaks"},
                "why": "Fixture finding"}
        base.update(over)
        return base


class HunkViewTest(unittest.TestCase):
    def setUp(self):
        self.hunks = prctl.parse_hunks(DIFF)

    def test_rows_carry_kind_and_numbers_on_each_side(self):
        rows = self.hunks["a.go"][0]["rows"]
        self.assertEqual([(r["kind"], r["old"], r["new"]) for r in rows],
                         [("ctx", 1, 1), ("del", 2, None), ("add", None, 2), ("add", None, 3), ("ctx", 3, 4)])
        self.assertEqual(rows[1]["text"], "func Old() {}")
        self.assertTrue(self.hunks["a.go"][0]["header"].startswith("@@ -1,3 +1,4 @@"))

    def test_a_deleted_line_that_looks_like_a_header_stays_a_row(self):
        rows = self.hunks["a.go"][1]["rows"]
        self.assertEqual([r["kind"] for r in rows], ["del", "add", "ctx"])
        self.assertEqual(rows[0]["text"], "-- a deleted line that starts with dashes")

    def test_a_deleted_file_is_keyed_by_its_old_path_and_a_rename_by_its_new_one(self):
        self.assertEqual([r["kind"] for r in self.hunks["gone.go"][0]["rows"]], ["del", "del"])
        self.assertIn("new name.go", self.hunks)

    def test_new_side_view_marks_only_the_target_rows(self):
        view = prctl.hunk_view(self.hunks, "a.go", 3, None, "new")
        self.assertTrue(view["in_diff"])
        self.assertEqual([r["target"] for r in view["rows"]], [False, False, False, True, False])

    def test_old_side_view_targets_the_removed_line(self):
        view = prctl.hunk_view(self.hunks, "a.go", 2, None, "old")
        self.assertEqual([r["text"] for r in view["rows"] if r["target"]], ["func Old() {}"])

    def test_the_view_is_clamped_to_the_hunk_and_a_line_range_marks_each_row(self):
        view = prctl.hunk_view(self.hunks, "a.go", 2, 3, "new")
        self.assertEqual([r["text"] for r in view["rows"] if r["target"]], ["func New() {}", "func Extra() {}"])

    def test_a_line_outside_the_diff_has_no_hunk_view(self):
        self.assertIsNone(prctl.hunk_view(self.hunks, "a.go", 6, None, "new"))
        self.assertIsNone(prctl.hunk_view(self.hunks, "other.go", 1, None, "new"))

    def test_unchanged_code_gets_numbered_context_rows(self):
        lines = [f"line {n}" for n in range(1, 21)]
        view = prctl.context_view(lines, 10, None, "new")
        self.assertFalse(view["in_diff"])
        self.assertIsNone(view["header"])
        self.assertEqual([r["new"] for r in view["rows"]], list(range(7, 13)))
        self.assertEqual([r["new"] for r in view["rows"] if r["target"]], [10])
        self.assertTrue(all(r["kind"] == "ctx" and r["old"] is None for r in view["rows"]))
        old = prctl.context_view(lines, 2, 3, "old")
        self.assertEqual([r["old"] for r in old["rows"]], [1, 2, 3, 4, 5])
        self.assertTrue(all(r["new"] is None for r in old["rows"]))


class WhyTest(unittest.TestCase):
    RAW = {"source": "x := 1", "sourcefile": "a.go", "line": 2, "explanation": {"if": "this is bad", "then": "that breaks"}}

    def validate(self, **over):
        warns = []
        out = prctl.validate_finding(dict(self.RAW, **over), (), warns.append)
        return out, warns

    def test_a_short_why_is_kept_and_a_missing_one_is_warned_about(self):
        out, warns = self.validate(why="  Unchecked   error on the write path  ")
        self.assertEqual(out["why"], "Unchecked error on the write path")
        self.assertEqual(warns, [])
        out, warns = self.validate()
        self.assertNotIn("why", out)
        self.assertEqual(len(warns), 1)
        self.assertIn("no why", warns[0])

    def test_a_why_over_ten_words_is_kept_and_warned_about(self):
        out, warns = self.validate(why="one two three four five six seven eight nine ten eleven")
        self.assertEqual(len(out["why"].split()), 11)
        self.assertTrue(any("over 10 words" in w for w in warns))


class CollectTest(ReviewFixture):
    def setUp(self):
        super().setUp()
        self.write_envelope("security", {"agent": "security", "status": "done", "summary": "two real ones", "findings": [
            self.f(),
            self.f(source="var x = 1", line=3),
            self.f(sourcefile="missing.go"),
            self.f(sourcefile=self.ws + "/a.go", source="func Extra() {}", line=3),
        ]})
        self.write_envelope("correctness", {"agent": "correctness", "status": "done", "summary": "clean", "findings": []})
        self.write_envelope("performance", "{not json")
        self.write_envelope("blast-radius", {"agent": "blast-radius", "status": "done", "summary": "caller", "findings": [
            self.f(sourcefile="old.go", source="func Gone() {}", line=2, side="old"),
            self.f(sourcefile="gone.go", source="package gone", line=1, side="old"),
            self.f(sourcefile="gone.go", source="package gone", line=1),
            self.f(sourcefile="ghost.go", source="package ghost", line=1),
        ]})
        self.write_envelope("code-trim", {"agent": "code-trim", "status": "not_applicable", "summary": "no helpers"})
        self.out = prctl.cmd_collect(self.rdir)
        self.collected = cores.read_json(os.path.join(self.rdir, "collected.json"))

    def agent(self, key):
        return next(a for a in self.collected["agents"] if a["key"] == key)

    def found(self, key):
        return [f for f in self.collected["findings"] if f["agent"] == key]

    def test_every_roster_agent_is_reported_with_failures_distinct_from_clean(self):
        self.assertEqual(len(self.collected["agents"]), 12)
        self.assertEqual(self.agent("correctness")["status"], "done")
        self.assertEqual(self.agent("code-trim")["status"], "not_applicable")
        self.assertEqual((self.agent("concurrency")["status"], self.agent("concurrency")["summary"]), ("failed", "no result"))
        self.assertTrue(self.agent("performance")["summary"].startswith("invalid result"))
        self.assertIn("performance", self.out["failed"])
        self.assertNotIn("correctness", self.out["failed"])

    def test_findings_carry_the_rows_around_them(self):
        first = self.found("security")[0]["hunk"]
        self.assertTrue(first["in_diff"])
        self.assertTrue(first["header"].startswith("@@"))
        self.assertTrue(any(r["target"] for r in first["rows"]))
        for f in self.collected["findings"]:
            if "hunk" in f:
                self.assertTrue(any(r["target"] for r in f["hunk"]["rows"]), f["id"])

    def test_ids_links_and_locations(self):
        sec = self.found("security")
        self.assertEqual([f["id"] for f in sec], ["security-1", "security-2", "security-3"])
        digest = hashlib.sha256(b"a.go").hexdigest()
        first = sec[0]
        self.assertEqual((first["location"], first["link"]),
                         ("verified", f"https://github.com/o/r/pull/7/files#diff-{digest}R2"))
        adjusted = sec[1]
        self.assertEqual((adjusted["location"], adjusted["line"]), ("adjusted", 4))
        self.assertTrue(adjusted["link"].endswith("R4"))
        self.assertEqual(sec[2]["sourcefile"], "a.go")

    def test_a_finding_in_a_file_missing_from_head_is_dropped_with_a_warning(self):
        self.assertEqual(len(self.found("security")), 3)
        self.assertTrue(any("missing.go is not in the PR head" in w for w in self.collected["warnings"]))

    def test_old_side_reads_the_base_and_deleted_files_are_kept_unverified(self):
        old, deleted_old, deleted_new = self.found("blast-radius")
        self.assertEqual((old["location"], old["side"]), ("verified", "old"))
        self.assertEqual(old["link"], f"https://github.com/o/r/blob/{BASE}/old.go#L2")
        self.assertEqual((deleted_old["sourcefile"], deleted_old["location"]), ("gone.go", "unverified"))
        self.assertTrue(deleted_old["link"].endswith("L1"))
        self.assertIn("#diff-", deleted_old["link"])
        self.assertEqual((deleted_new["side"], deleted_new["location"]), ("new", "unverified"))
        self.assertTrue(any("ghost.go is not in the PR head" in w for w in self.collected["warnings"]))

    def test_counts_and_output_carry_no_severity(self):
        self.assertEqual(self.agent("security")["count"], 3)
        self.assertEqual(self.agent("blast-radius")["count"], 3)
        self.assertNotIn("counts", self.agent("security"))
        self.assertTrue(all("severity" not in f for f in self.collected["findings"]))
        self.assertEqual(self.out["findings"], 6)
        self.assertEqual(self.out["unverified"], 2)
        self.assertEqual(self.out["agents"], 12)
        self.assertNotIn("by_severity", self.out)


class ComposeTest(ReviewFixture):
    # What triage rates each fixture finding, unless a test says otherwise.
    SEVERITY = {"security-1": "broken", "security-2": "nit", "correctness-1": "conditional", "performance-1": "nit"}

    def setUp(self):
        super().setUp()
        self.write_envelope("security", {"status": "done", "summary": "one broken", "findings": [
            self.f(), self.f(source="var x = 1", line=4)]})
        self.write_envelope("correctness", {"status": "done", "summary": "conditional", "findings": [
            self.f(details="Same thing.")]})
        self.write_envelope("performance", {"status": "done", "summary": "nit", "findings": [
            self.f(source="var x = 1", line=4)]})
        self.write_envelope("generic", {"status": "done", "summary": "nothing", "findings": []})
        prctl.cmd_collect(self.rdir)
        self.out_dir = tempfile.mkdtemp(dir="/tmp", prefix="prctl-test-")
        self.addCleanup(shutil.rmtree, self.out_dir, True)
        self.out = os.path.join(self.out_dir, "spec.json")
        self.triage()

    def triage(self, over=None, drop=()):
        """Write triaged.json: a confirmed, rated row per fixture finding, with `over` (id -> fields) applied.

        An id in `over` that is not a fixture finding gets a row of its own."""
        over = over or {}
        rows = []
        for fid in list(self.SEVERITY) + [i for i in over if i not in self.SEVERITY]:
            if fid in drop:
                continue
            row = {"id": fid, "verdict": "confirmed", "severity": self.SEVERITY.get(fid, "nit"),
                   "reason": "ok", "also_found_by": []}
            row.update(over.get(fid, {}))
            rows.append(row)
        cores.write_json(os.path.join(self.rdir, "triaged.json"), {"verdicts": rows})

    def compose(self):
        res = prctl.cmd_compose(self.rdir, self.out)
        with open(self.out) as f:
            return res, json.load(f)

    @staticmethod
    def top(spec, key):
        return next(t for t in spec["tabs"] if t["key"] == key)

    def under(self, spec, key):
        """{child key: its finding ids} for one top tab."""
        return {c["key"]: [f["id"] for f in c["blocks"][0]["findings"]] for c in self.top(spec, key).get("children", [])}

    def test_five_fixed_top_tabs_with_counts_and_only_populated_children(self):
        res, spec = self.compose()
        keys = ["broken", "conditional", "ugly", "nits", "refuted"]
        self.assertEqual([t["key"] for t in spec["tabs"]], keys)
        self.assertEqual([t["title"] for t in spec["tabs"]],
                         ["Broken 1", "Conditional 1", "Ugly 0", "Nits 2", "Refuted 0"])
        self.assertEqual(res["tabs"], keys)
        self.assertEqual(res["counts"], {"broken": 1, "conditional": 1, "ugly": 0, "nits": 2, "refuted": 0})
        self.assertEqual(self.under(spec, "broken"), {"security": ["security-1"]})
        self.assertEqual(self.under(spec, "conditional"), {"correctness": ["correctness-1"]})
        self.assertNotIn("children", self.top(spec, "ugly"))
        self.assertEqual(self.top(spec, "ugly")["blocks"][0]["empty"], "Nothing ugly.")
        for t in spec["tabs"]:
            self.assertTrue(t["lede"])
        child = self.top(spec, "broken")["children"][0]
        self.assertEqual((child["title"], child["blocks"][0]["type"]), ("Security 1", "findings"))
        self.assertNotIn("lede", child)
        self.assertNotIn("blocks", self.top(spec, "broken"))

    def test_children_follow_the_roster_order_and_sort_findings_by_severity(self):
        _, spec = self.compose()
        self.assertEqual(list(self.under(spec, "nits")), ["performance", "security"])
        self.assertEqual([c["title"] for c in self.top(spec, "nits")["children"]], ["Performance 1", "Security 1"])
        self.write_envelope("security", {"status": "done", "summary": "mixed", "findings": [
            self.f(source="var x = 1", line=4),
            self.f(),
            self.f(sourcefile="a.go", line=2, details="Earlier file order.")]})
        prctl.cmd_collect(self.rdir)
        self.triage({"security-1": {"severity": "nit"}, "security-2": {"severity": "conditional"},
                     "security-3": {"severity": "conditional"}})
        _, spec = self.compose()
        conditional = self.top(spec, "conditional")["children"]
        self.assertEqual([c["key"] for c in conditional], ["correctness", "security"])
        placed = [(f["sourcefile"], f["line"]) for f in conditional[1]["blocks"][0]["findings"]]
        self.assertEqual(len(placed), 2)
        self.assertEqual(placed, sorted(placed))

    def test_empty_categories_carry_their_text_and_no_children(self):
        _, spec = self.compose()
        refuted = self.top(spec, "refuted")
        self.assertNotIn("children", refuted)
        self.assertEqual(refuted["blocks"], [{"type": "findings", "findings": [], "empty": "Nothing was refuted."}])

    def test_a_refuted_finding_moves_to_refuted_with_its_severity_intact(self):
        self.triage({"security-1": {"verdict": "refuted", "cause": "incorrect", "reason": "guarded above"},
                     "correctness-1": {"verdict": "unproven", "reason": "cannot tell"}})
        res, spec = self.compose()
        self.assertEqual([t["title"] for t in spec["tabs"]],
                         ["Broken 0", "Conditional 1", "Ugly 0", "Nits 2", "Refuted 1"])
        self.assertEqual(self.under(spec, "refuted"), {"security": ["security-1"]})
        gone = self.top(spec, "refuted")["children"][0]["blocks"][0]["findings"][0]
        self.assertEqual((gone["severity"], gone["verdict"]), ("broken", "refuted"))
        self.assertEqual(self.under(spec, "conditional"), {"correctness": ["correctness-1"]})
        self.assertEqual(self.under(spec, "nits")["security"], ["security-2"])
        self.assertNotIn("security-1", sum(self.under(spec, "broken").values(), []))
        self.assertEqual(res["counts"], {"broken": 0, "conditional": 1, "ugly": 0, "nits": 2, "refuted": 1})

    def test_a_partly_confirmed_finding_stays_under_its_severity_tab(self):
        self.triage({"security-1": {"verdict": "partly", "cause": "incorrect",
                                    "reason": "Holds: unchecked input. Fails: the claimed caller."}})
        res, spec = self.compose()
        self.assertEqual(self.under(spec, "broken"), {"security": ["security-1"]})
        self.assertNotIn("security", self.under(spec, "refuted"))
        found = self.top(spec, "broken")["children"][0]["blocks"][0]["findings"][0]
        self.assertEqual(found["verdict"], "partly")
        self.assertNotIn("cause", found)
        self.assertEqual(res["warnings"], [])

    def test_a_refuted_finding_carries_its_cause_and_others_do_not(self):
        self.triage({"security-1": {"verdict": "refuted", "cause": "out_of_scope", "reason": "already at base"},
                     "security-2": {"verdict": "refuted", "cause": "made-up", "reason": "x"},
                     "correctness-1": {"verdict": "unproven", "cause": "incorrect", "reason": "cannot tell"}})
        res, spec = self.compose()
        refuted = {f["id"]: f for f in self.top(spec, "refuted")["children"][0]["blocks"][0]["findings"]}
        self.assertEqual(refuted["security-1"]["cause"], "out_of_scope")
        self.assertNotIn("cause", refuted["security-2"])
        self.assertTrue(any("security-2" in w and "cause" in w for w in res["warnings"]))
        unproven = self.top(spec, "conditional")["children"][0]["blocks"][0]["findings"][0]
        self.assertNotIn("cause", unproven)

    def test_a_reviewer_with_only_refuted_findings_has_no_child_under_the_severity_tabs(self):
        self.triage({"performance-1": {"verdict": "refuted", "cause": "incorrect", "reason": "not hot"}})
        _, spec = self.compose()
        for key in ("broken", "conditional", "ugly", "nits"):
            self.assertNotIn("performance", self.under(spec, key))
        self.assertEqual(self.under(spec, "refuted"), {"performance": ["performance-1"]})
        self.assertEqual(self.top(spec, "nits")["title"], "Nits 1")

    def test_roster_lists_every_agent_including_failed_and_clean(self):
        _, spec = self.compose()
        roster = spec["overview"]["blocks"][0]
        self.assertEqual(roster["type"], "roster")
        by_key = {a["key"]: a for a in roster["agents"]}
        self.assertEqual(len(by_key), 12)
        self.assertEqual(by_key["generic"]["status"], "done")
        self.assertEqual(by_key["concurrency"]["status"], "failed")
        self.assertEqual(set(by_key["security"]), {"key", "title", "status", "summary", "counts"})

    def test_header_fields(self):
        _, spec = self.compose()
        self.assertEqual(spec["title"], "PR Review")
        self.assertEqual(spec["eyebrow"], "o/r #7 · hhhhhhh · by al")
        self.assertEqual(spec["pr"]["head_sha"], HEAD)
        self.assertLessEqual(len(SHELL_SENTENCE.split(spec["overview"]["summary"])), 4)
        for line in spec["overview"]["summary"].splitlines():
            self.assertTrue(line)

    def test_a_stack_review_says_so_in_its_title_and_eyebrow(self):
        review = cores.read_json(os.path.join(self.rdir, "review.json"))
        review["pr"]["stack"] = [{"number": 5}, {"number": 7}]
        cores.write_json(os.path.join(self.rdir, "review.json"), review)
        _, spec = self.compose()
        self.assertEqual(spec["title"], "Stack Review")
        self.assertEqual(spec["eyebrow"], "o/r · stack #5 to #7 · hhhhhhh · by al")
        self.assertIn("o/r stack #5 to #7", spec["overview"]["summary"])

    def test_triage_verdicts_attach_and_bad_ones_are_ignored(self):
        self.triage({
            "security-1": {"reason": "reproduced", "also_found_by": ["correctness-1", "nope", "security-1"]},
            "correctness-1": {"verdict": "refuted", "cause": "incorrect", "reason": "guarded above"},
            "performance-1": {"verdict": "maybe"},
            "ghost-1": {},
        })
        res, spec = self.compose()
        first = self.top(spec, "broken")["children"][0]["blocks"][0]["findings"][0]
        self.assertEqual((first["verdict"], first["reason"]), ("confirmed", "reproduced"))
        self.assertEqual(first["also_found_by"], [{"key": "correctness", "title": "Correctness", "id": "correctness-1"}])
        gone = self.top(spec, "refuted")["children"][0]["blocks"][0]["findings"][0]
        self.assertEqual((gone["id"], gone["verdict"]), ("correctness-1", "refuted"))
        perf = self.top(spec, "conditional")["children"][0]["blocks"][0]["findings"][0]
        self.assertEqual(perf["id"], "performance-1")
        self.assertNotIn("verdict", perf)
        self.assertEqual(res["triaged"], 3)
        self.assertTrue(any("performance-1" in w and "no severity" in w for w in res["warnings"]))
        self.assertIn("triage refuted 1", spec["overview"]["summary"])

    def test_triage_owns_severity_and_an_unrated_finding_shows_as_a_conditional(self):
        self.triage(drop=("security-1",))
        res, spec = self.compose()
        self.assertEqual(self.under(spec, "conditional"),
                         {"correctness": ["correctness-1"], "security": ["security-1"]})
        self.assertEqual(res["counts"]["broken"], 0)
        self.assertTrue(any("security-1" in w and "conditional" in w for w in res["warnings"]))
        self.assertEqual([t["title"] for t in spec["tabs"]][1], "Conditional 2")

    def test_a_reviewers_own_severity_does_not_place_a_finding(self):
        self.write_envelope("performance", {"status": "done", "summary": "nit", "findings": [
            self.f(source="var x = 1", line=4, severity="broken")]})
        prctl.cmd_collect(self.rdir)
        _, spec = self.compose()
        self.assertEqual(self.under(spec, "nits")["performance"], ["performance-1"])
        self.assertNotIn("performance", self.under(spec, "broken"))

    def test_test_code_cards_are_flagged_and_follow_the_other_cards(self):
        self.files[(HEAD, "a_test.go")] = "package a\nfunc TestNew() {}\n"
        self.write_envelope("security", {"status": "done", "summary": "two", "findings": [
            self.f(sourcefile="a_test.go", source="func TestNew() {}", line=2), self.f()]})
        prctl.cmd_collect(self.rdir)
        self.triage({"security-1": {"severity": "broken"}, "security-2": {"severity": "nit"}})
        _, spec = self.compose()
        broken = self.top(spec, "broken")["children"][0]["blocks"][0]["findings"]
        self.assertEqual([(f["id"], f.get("test", False)) for f in broken], [("security-1", True)])
        self.triage({"security-1": {"severity": "nit"}, "security-2": {"severity": "nit"}})
        _, spec = self.compose()
        nits = {c["key"]: c["blocks"][0]["findings"] for c in self.top(spec, "nits")["children"]}
        self.assertEqual([(f["id"], f.get("test", False)) for f in nits["security"]],
                         [("security-2", False), ("security-1", True)])

    def test_triage_tags_a_finding_about_a_code_comment(self):
        self.triage({"security-1": {"severity": "nit", "about_comment": True}, "security-2": {"severity": "nit"}})
        _, spec = self.compose()
        nits = {c["key"]: c["blocks"][0]["findings"] for c in self.top(spec, "nits")["children"]}
        self.assertEqual([(f["id"], f.get("about_comment", False)) for f in nits["security"]],
                         [("security-1", True), ("security-2", False)])

    def test_roster_counts_come_from_triage_ratings(self):
        _, spec = self.compose()
        by_key = {a["key"]: a for a in spec["overview"]["blocks"][0]["agents"]}
        self.assertEqual(by_key["security"]["counts"], {"broken": 1, "conditional": 0, "ugly": 0, "nit": 1})
        self.assertEqual(by_key["correctness"]["counts"], {"broken": 0, "conditional": 1, "ugly": 0, "nit": 0})

    def test_a_broken_triage_file_costs_the_verdicts_not_the_page(self):
        with open(os.path.join(self.rdir, "triaged.json"), "w") as f:
            f.write("{oops")
        res, spec = self.compose()
        self.assertEqual(res["triaged"], 0)
        self.assertEqual(len(res["warnings"]), 2)
        self.assertEqual(res["counts"]["conditional"], 4)
        self.assertNotIn("verdict", self.top(spec, "conditional")["children"][0]["blocks"][0]["findings"][0])

    def test_no_findings_still_gives_the_five_tabs_with_zero_counts(self):
        for key in ("security", "correctness", "performance"):
            self.write_envelope(key, {"status": "done", "summary": "clean", "findings": []})
        prctl.cmd_collect(self.rdir)
        res, spec = self.compose()
        self.assertEqual([t["title"] for t in spec["tabs"]],
                         ["Broken 0", "Conditional 0", "Ugly 0", "Nits 0", "Refuted 0"])
        for t in spec["tabs"]:
            self.assertNotIn("children", t)
            self.assertEqual(t["blocks"][0]["findings"], [])
            self.assertTrue(t["blocks"][0]["empty"])
        self.assertEqual(res["counts"], {"broken": 0, "conditional": 0, "ugly": 0, "nits": 0, "refuted": 0})
        self.assertIn("No reviewer reported an issue.", spec["overview"]["summary"])

    def test_out_must_sit_under_tmp(self):
        with self.assertRaises(prctl.PrError):
            prctl.cmd_compose(self.rdir, os.path.join(os.path.expanduser("~"), "spec.json"))

    def test_compose_needs_collect_first(self):
        os.remove(os.path.join(self.rdir, "collected.json"))
        with self.assertRaises(prctl.PrError):
            prctl.cmd_compose(self.rdir, self.out)


class TriageMergeTest(ReviewFixture):
    def setUp(self):
        super().setUp()
        self.write_envelope("security", {"agent": "security", "status": "done", "summary": "s", "findings": [
            self.f(), self.f(source="var x = 1", line=3)]})
        self.write_envelope("correctness", {"agent": "correctness", "status": "done", "summary": "c", "findings": [
            self.f()]})
        self.out = prctl.cmd_collect(self.rdir)
        self.tdir = os.path.join(self.rdir, "triage")
        os.makedirs(self.tdir)

    def row(self, fid, **over):
        cores.write_json(os.path.join(self.tdir, f"{fid}.json"),
                         dict({"id": fid, "verdict": "confirmed", "severity": "conditional", "reason": "ok"}, **over))

    def merged(self):
        res = prctl.cmd_triage_merge(self.rdir)
        return res, {v["id"]: v for v in cores.read_json(os.path.join(self.rdir, "triaged.json"))["verdicts"]}

    def test_collect_lists_the_ids_to_triage(self):
        self.assertEqual(self.out["ids"], ["correctness-1", "security-1", "security-2"])

    def test_collect_clears_rows_from_an_earlier_run(self):
        self.row("security-1")
        prctl.cmd_collect(self.rdir)
        self.assertFalse(os.path.exists(self.tdir))

    def test_rows_merge_and_same_place_findings_from_other_reviewers_link(self):
        for fid in self.out["ids"]:
            self.row(fid)
        res, rows = self.merged()
        self.assertEqual((res["rows"], res["missing"]), (3, []))
        self.assertEqual(rows["security-1"]["also_found_by"], ["correctness-1"])
        self.assertEqual(rows["correctness-1"]["also_found_by"], ["security-1"])
        self.assertEqual(rows["security-2"]["also_found_by"], [])

    def test_a_finding_with_no_row_is_reported_missing_and_kept_out(self):
        self.row("security-1")
        res, rows = self.merged()
        self.assertEqual(set(rows), {"security-1"})
        self.assertEqual(res["missing"], ["correctness-1", "security-2"])
        self.assertEqual(res["warnings"], [])

    def test_a_broken_row_is_missing_with_a_warning(self):
        with open(os.path.join(self.tdir, "security-1.json"), "w") as f:
            f.write("{not json")
        res, rows = self.merged()
        self.assertEqual(rows, {})
        self.assertTrue(any("security-1" in w for w in res["warnings"]))

    def test_the_row_takes_its_id_from_the_file_not_its_content(self):
        self.row("security-1", id="correctness-1")
        _, rows = self.merged()
        self.assertEqual(set(rows), {"security-1"})

    def test_merge_needs_collect_first(self):
        os.remove(os.path.join(self.rdir, "collected.json"))
        with self.assertRaises(prctl.PrError):
            prctl.cmd_triage_merge(self.rdir)


class FakeRunner:
    """Answers jj/gh calls from a table of (matcher, reply) and records every call."""

    def __init__(self):
        self.calls = []
        self.rules = []

    def on(self, match, reply):
        self.rules.append((match, reply))

    def __call__(self, cmd, cwd=None, env=None):
        self.calls.append(list(cmd))
        for match, reply in self.rules:
            if match(cmd):
                return reply(cmd) if callable(reply) else reply
        return 0, "", ""

    def seen(self, *words):
        return [c for c in self.calls if all(w in c for w in words)]


@unittest.skipUnless(HAS_JJ, "jj not installed")
class PrepareTest(unittest.TestCase):
    """prepare against real local jj repos standing in for GitHub; gh is faked."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = os.path.realpath(self.tmp.name)
        self.home = os.path.join(root, "home")
        self.origin = os.path.join(root, "origin")
        self.make_repo(self.origin)
        self.write(self.origin, "a.go", "package a\nfunc A() {}\n")
        sh(self.origin, "jj", "commit", "-m", "base")
        sh(self.origin, "jj", "bookmark", "create", "main", "-r", "@-")
        self.base_id = self.rev(self.origin, "main")
        self.write(self.origin, "a.go", "package a\nfunc A() {}\nfunc B() {}\n")
        self.write(self.origin, "sp ace.go", "package a\n")
        sh(self.origin, "jj", "commit", "-m", "feat")
        sh(self.origin, "jj", "bookmark", "create", "feat/x", "-r", "@-")
        sh(self.origin, "jj", "git", "export")
        self.feat_id = self.rev(self.origin, "feat/x")
        self.urls = {"o": os.path.join(self.origin, ".git")}
        self.gh_calls = []
        self.metas = {}
        self.pr_list = []
        self.diff_reply = (1, "", "HTTP 406: diff too large")
        self.real = (cores.runner, prctl.clone_url, os.environ.get("LENS_HOME"))
        self.real_run = cores.run
        cores.runner = self.runner
        prctl.clone_url = lambda owner, repo: self.urls[owner]
        os.environ["LENS_HOME"] = self.home
        self.addCleanup(self.restore)

    def restore(self):
        cores.runner, prctl.clone_url, home = self.real
        if home is None:
            os.environ.pop("LENS_HOME", None)
        else:
            os.environ["LENS_HOME"] = home

    @staticmethod
    def make_repo(path):
        os.makedirs(path)
        sh(path, "jj", "git", "init", "--colocate")
        sh(path, "jj", "config", "set", "--repo", "user.name", "t")
        sh(path, "jj", "config", "set", "--repo", "user.email", "t@t")

    @staticmethod
    def write(repo, name, text):
        with open(os.path.join(repo, name), "w") as f:
            f.write(text)

    @staticmethod
    def rev(repo, revset):
        return out_of(repo, "jj", "--no-pager", "log", "--no-graph", "-r", revset, "-T", "commit_id")

    def meta(self, **over):
        m = {"number": 5, "title": "Add B", "author": {"login": "al"}, "baseRefName": "main",
             "headRefName": "feat/x", "headRefOid": self.feat_id, "headRepository": {"name": "r"},
             "headRepositoryOwner": {"login": "o"}, "isCrossRepository": False,
             "url": "https://github.com/o/r/pull/5", "additions": 2, "deletions": 0, "changedFiles": 2,
             "body": "why", "state": "OPEN"}
        m.update(over)
        return m

    def runner(self, cmd, cwd=None, env=None):
        if cmd[0] != "gh":
            return self.real_run(cmd, cwd=cwd, env=env)
        self.gh_calls.append(list(cmd))
        if cmd[1:3] == ["pr", "view"]:
            return 0, json.dumps(self.metas.get(cmd[3], getattr(self, "current_meta", None))), ""
        if cmd[1:3] == ["pr", "list"]:
            flag = "--head" if "--head" in cmd else "--base"
            key = "headRefName" if flag == "--head" else "baseRefName"
            return 0, json.dumps([p for p in self.pr_list if p.get(key) == cmd[cmd.index(flag) + 1]]), ""
        if cmd[1:3] == ["repo", "view"]:
            return 0, json.dumps({"defaultBranchRef": {"name": "main"}}), ""
        if cmd[1:3] == ["pr", "diff"]:
            return self.diff_reply
        return 1, "", "unexpected gh call"

    def prepare(self, **over):
        self.current_meta = self.meta(**over)
        return prctl.cmd_prepare("https://github.com/o/r/pull/5")

    def test_same_repo_pr_gets_a_clone_workspace_and_diff(self):
        review = self.prepare()
        pr = review["pr"]
        self.assertEqual((pr["head_sha"], pr["base_sha"]), (self.feat_id, self.base_id))
        self.assertEqual((pr["owner"], pr["repo"], pr["number"], pr["author"], pr["base"], pr["head"]),
                         ("o", "r", 5, "al", "main", "feat/x"))
        self.assertEqual(review["slug"], "gh-o-r")
        self.assertTrue(review["dir"].endswith(f"prs/5-{self.feat_id[:7]}"))
        with open(os.path.join(review["workspace"]["path"], "a.go")) as f:
            self.assertEqual(f.read().count("func B"), 1)
        with open(review["diff"]) as f:
            diff = f.read()
        self.assertIn("+func B() {}", diff)
        self.assertIn("sp ace.go", prctl.parse_diff(diff)["new"])
        self.assertNotIn("snapshot", review)
        self.assertFalse(os.path.exists(cores.graph_paths(self.home, "gh-o-r")["out"]))
        self.assertEqual(review["conventions"], [])
        self.assertEqual(cores.read_json(os.path.join(review["dir"], "review.json")), review)
        self.assertEqual(cores.read_text(os.path.join(review["repo_home"], "default-branch")), "main")

    def test_command_sequence(self):
        self.prepare()
        calls = self.gh_calls
        self.assertEqual(calls[0][:4], ["gh", "pr", "view", "https://github.com/o/r/pull/5"])
        self.assertEqual(calls[1][:3], ["gh", "repo", "view"])
        self.assertEqual(calls[-1][:3], ["gh", "pr", "diff"])

    def test_gh_diff_is_used_when_it_answers(self):
        self.diff_reply = (0, "diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b", "")
        review = self.prepare()
        with open(review["diff"]) as f:
            self.assertEqual(f.read(), self.diff_reply[1] + "\n")

    def test_prepare_twice_reuses_everything(self):
        first = self.prepare()
        second = self.prepare()
        self.assertEqual(first, second)

    def test_a_new_head_is_a_new_review_dir(self):
        first = self.prepare()
        self.write(self.origin, "a.go", "package a\nfunc A() {}\nfunc B() {}\nfunc C() {}\n")
        sh(self.origin, "jj", "commit", "-m", "more")
        sh(self.origin, "jj", "bookmark", "move", "feat/x", "--to", "@-")
        sh(self.origin, "jj", "git", "export")
        new_id = self.rev(self.origin, "feat/x")
        second = self.prepare(headRefOid=new_id)
        self.assertNotEqual(first["dir"], second["dir"])
        self.assertEqual(second["pr"]["head_sha"], new_id)
        self.assertEqual(second["pr"]["base_sha"], self.base_id)

    def test_stale_head_oid_falls_back_to_the_fetched_tip(self):
        review = self.prepare(headRefOid="f" * 40)
        self.assertEqual(review["pr"]["head_sha"], self.feat_id)
        self.assertEqual(review["pr"]["head_reported"], "f" * 40)

    def test_cross_repo_pr_fetches_the_head_from_a_fork_remote(self):
        fork = os.path.join(os.path.dirname(self.origin), "fork")
        shutil.copytree(self.origin, fork)
        self.write(fork, "a.go", "package a\nfunc A() {}\nfunc F() {}\n")
        sh(fork, "jj", "commit", "-m", "fork feat")
        sh(fork, "jj", "bookmark", "create", "feat/y", "-r", "@-")
        sh(fork, "jj", "git", "export")
        fork_id = self.rev(fork, "feat/y")
        self.urls["forker"] = os.path.join(fork, ".git")
        review = self.prepare(headRefName="feat/y", headRefOid=fork_id, isCrossRepository=True,
                              headRepositoryOwner={"login": "forker"}, headRepository={"name": "r"})
        self.assertEqual(review["pr"]["head_sha"], fork_id)
        self.assertEqual(review["pr"]["base_sha"], self.base_id)
        with open(review["diff"]) as f:
            self.assertIn("+func F() {}", f.read())
        remotes = prctl.remote_urls(review["repo"])
        self.assertEqual(remotes["pr-fork-forker"], self.urls["forker"])

    def test_missing_base_branch_is_an_error(self):
        with self.assertRaises(prctl.PrError):
            self.prepare(baseRefName="nope")

    def test_deleted_head_repository_is_an_error(self):
        with self.assertRaises(prctl.PrError):
            self.prepare(headRepository=None)

    def test_cleanup_forgets_the_workspace_and_keeps_the_review(self):
        review = self.prepare()
        out = prctl.cmd_cleanup(review["dir"])
        self.assertTrue(out["workspace_forgotten"])
        self.assertFalse(os.path.exists(review["workspace"]["path"]))
        self.assertTrue(os.path.isfile(os.path.join(review["dir"], "review.json")))
        prctl.cmd_cleanup(review["dir"])
        self.assertFalse(os.path.exists(review["workspace"]["path"]))

    def test_conventions_core_is_resolved_when_the_user_placed_one(self):
        conv = os.path.join(self.home, "gh-o-r", "conventions")
        os.makedirs(conv)
        for name in ("code.md", "tests.md"):
            self.write(conv, name, "x")
        review = self.prepare()
        self.assertEqual(sorted(os.path.basename(p) for p in review["conventions"]), ["code.md", "tests.md"])
        self.assertIn("conventions", [a["key"] for a in prctl.agent_roster(review)])

    def checkout_with_older_home(self, with_conventions=True):
        """A checkout of o/r and the lensctl-era <basename>-<hash> home that /lens:init built for it."""
        chk = os.path.join(self.tmp.name, "chk")
        self.make_repo(chk)
        sh(chk, "jj", "git", "remote", "add", "origin", "git@github.com:O/R.git")
        old = os.path.join(self.home, "chk-0123abcd")
        os.makedirs(os.path.join(old, "run1"))
        cores.write_json(os.path.join(old, "run1", "status.json"), {"repo": chk})
        if with_conventions:
            os.makedirs(os.path.join(old, "conventions"))
            for name in ("code.md", "tests.md"):
                self.write(os.path.join(old, "conventions"), name, "old")
        return old

    def test_conventions_core_built_by_init_under_an_older_home_is_still_read(self):
        old = self.checkout_with_older_home()
        review = self.prepare()
        self.assertEqual(review["slug"], "gh-o-r")
        self.assertEqual(sorted(review["conventions"]),
                         [os.path.join(old, "conventions", "code.md"), os.path.join(old, "conventions", "tests.md")])
        self.assertTrue(os.path.isdir(os.path.join(old, "conventions")))
        self.assertFalse(os.path.exists(os.path.join(self.home, "gh-o-r", "conventions")))

    def test_conventions_core_in_the_repos_own_home_wins_over_an_older_home(self):
        self.checkout_with_older_home()
        conv = os.path.join(self.home, "gh-o-r", "conventions")
        os.makedirs(conv)
        for name in ("code.md", "tests.md"):
            self.write(conv, name, "new")
        review = self.prepare()
        self.assertEqual(sorted(review["conventions"]), [os.path.join(conv, "code.md"), os.path.join(conv, "tests.md")])

    def test_an_older_home_of_another_repo_is_not_read(self):
        old = self.checkout_with_older_home()
        cores.write_json(os.path.join(old, "run1", "status.json"), {"repo": os.path.join(self.tmp.name, "gone")})
        self.assertEqual(self.prepare()["conventions"], [])

    def add_second_pr(self):
        """feat/y on top of feat/x: PR 6 sits on PR 5's branch."""
        self.write(self.origin, "b.go", "package b\n")
        sh(self.origin, "jj", "commit", "-m", "more")
        sh(self.origin, "jj", "bookmark", "create", "feat/y", "-r", "@-")
        sh(self.origin, "jj", "git", "export")
        self.top_id = self.rev(self.origin, "feat/y")
        self.metas = {
            "https://github.com/o/r/pull/5": self.meta(),
            "https://github.com/o/r/pull/6": self.meta(
                number=6, title="Add b.go", baseRefName="feat/x", headRefName="feat/y", headRefOid=self.top_id,
                url="https://github.com/o/r/pull/6", additions=1, deletions=0, changedFiles=1, body="more why"),
        }

    def test_two_stacked_prs_are_one_review_of_the_whole_range(self):
        self.add_second_pr()
        review = prctl.cmd_prepare(["https://github.com/o/r/pull/6", "https://github.com/o/r/pull/5"])
        pr = review["pr"]
        self.assertEqual(review["mode"], "stack")
        self.assertEqual((pr["head_sha"], pr["base_sha"]), (self.top_id, self.base_id))
        self.assertEqual((pr["base"], pr["head"], pr["number"]), ("main", "feat/y", 6))
        self.assertEqual([p["number"] for p in pr["stack"]], [5, 6])
        self.assertTrue(review["dir"].endswith(f"prs/5to6-{self.top_id[:7]}"))
        with open(review["diff"]) as f:
            files = prctl.parse_diff(f.read())["new"]
        self.assertEqual(sorted(files), ["a.go", "b.go", "sp ace.go"])
        self.assertEqual((pr["files"], pr["additions"], pr["deletions"]), (3, 3, 0))
        self.assertIn("## #5 Add B\nwhy", pr["body"])
        self.assertIn("## #6 Add b.go\nmore why", pr["body"])
        self.assertTrue(pr["title"].startswith("Stack of 2 PRs"))
        self.assertEqual(self.gh_calls_for("diff"), [])

    def gh_calls_for(self, sub):
        return [c for c in self.gh_calls if c[1:3] == ["pr", sub]]

    def test_prs_that_are_not_one_lineage_are_refused(self):
        self.add_second_pr()
        self.metas["https://github.com/o/r/pull/6"]["baseRefName"] = "main"
        with self.assertRaises(prctl.PrError):
            prctl.cmd_prepare(["https://github.com/o/r/pull/5", "https://github.com/o/r/pull/6"])

    def test_prs_in_different_repos_or_listed_twice_are_refused(self):
        with self.assertRaises(prctl.PrError):
            prctl.cmd_prepare(["https://github.com/o/r/pull/5", "https://github.com/o/other/pull/6"])
        with self.assertRaises(prctl.PrError):
            prctl.cmd_prepare(["https://github.com/o/r/pull/5", "https://github.com/o/r/pull/5"])

    def test_stack_walks_the_base_chain_to_trunk_and_lists_bottom_first(self):
        self.add_second_pr()
        self.pr_list = [{"number": 5, "url": "https://github.com/o/r/pull/5", "headRefName": "feat/x",
                         "isCrossRepository": False}]
        out = prctl.cmd_stack("https://github.com/o/r/pull/6")
        self.assertEqual([p["number"] for p in out["prs"]], [5, 6])
        self.assertEqual((out["owner"], out["repo"]), ("o", "r"))
        self.assertEqual(out["prs"][0]["base"], "main")

    def test_stack_from_the_bottom_pr_walks_up_to_the_top_and_names_the_given_pr(self):
        self.add_second_pr()
        self.pr_list = [{"number": 6, "url": "https://github.com/o/r/pull/6", "headRefName": "feat/y",
                         "baseRefName": "feat/x", "isCrossRepository": False}]
        out = prctl.cmd_stack("https://github.com/o/r/pull/5")
        self.assertEqual([p["number"] for p in out["prs"]], [5, 6])
        self.assertEqual(out["given"], 5)

    def test_stack_from_a_middle_pr_returns_both_sides(self):
        self.add_second_pr()
        self.metas["https://github.com/o/r/pull/7"] = self.meta(number=7, baseRefName="feat/y", headRefName="feat/z", url="https://github.com/o/r/pull/7")
        self.pr_list = [
            {"number": 5, "url": "https://github.com/o/r/pull/5", "headRefName": "feat/x",
             "baseRefName": "main", "isCrossRepository": False},
            {"number": 7, "url": "https://github.com/o/r/pull/7", "headRefName": "feat/z",
             "baseRefName": "feat/y", "isCrossRepository": False}]
        out = prctl.cmd_stack("https://github.com/o/r/pull/6")
        self.assertEqual([p["number"] for p in out["prs"]], [5, 6, 7])

    def test_stack_refuses_two_prs_on_top_of_one(self):
        self.add_second_pr()
        self.pr_list = [{"number": n, "url": f"https://github.com/o/r/pull/{n}", "headRefName": f"feat/{n}",
                         "baseRefName": "feat/y", "isCrossRepository": False} for n in (7, 8)]
        with self.assertRaises(prctl.PrError):
            prctl.cmd_stack("https://github.com/o/r/pull/6")

    def test_stack_of_a_lone_pr_is_that_pr_and_ignores_fork_prs_on_trunks_name(self):
        self.metas = {"https://github.com/o/r/pull/5": self.meta()}
        self.pr_list = [{"number": 9, "url": "https://github.com/o/r/pull/9", "headRefName": "main",
                         "isCrossRepository": True}]
        out = prctl.cmd_stack("https://github.com/o/r/pull/5")
        self.assertEqual([p["number"] for p in out["prs"]], [5])

    def test_stack_refuses_an_ambiguous_base(self):
        self.add_second_pr()
        self.pr_list = [{"number": n, "url": f"https://github.com/o/r/pull/{n}", "headRefName": "feat/x",
                         "isCrossRepository": False} for n in (5, 8)]
        with self.assertRaises(prctl.PrError):
            prctl.cmd_stack("https://github.com/o/r/pull/6")


class StackPureTest(unittest.TestCase):
    @staticmethod
    def m(number, base, head):
        return {"number": number, "baseRefName": base, "headRefName": head}

    def test_order_stack_puts_the_pr_on_trunk_first_whatever_the_input_order(self):
        a, b, c = self.m(1, "main", "a"), self.m(2, "a", "b"), self.m(3, "b", "c")
        self.assertEqual(prctl.order_stack([c, a, b]), [a, b, c])

    def test_order_stack_refuses_forks_gaps_and_shared_heads(self):
        a, b, c = self.m(1, "main", "a"), self.m(2, "a", "b"), self.m(3, "a", "c")
        for bad in ([a, b, c], [a, self.m(3, "zzz", "c")], [a, self.m(2, "main", "a")],
                    [self.m(1, "x", "a"), self.m(2, "a", "x")]):
            with self.assertRaises(prctl.PrError):
                prctl.order_stack(bad)

    def test_a_stack_review_never_links_to_one_prs_files_view(self):
        d = prctl.parse_diff(DIFF)
        pr = dict(PR, stack=[{"number": 5}, {"number": 7}])
        link = prctl.build_link(pr, "a.go", 2, None, "new", d)
        self.assertEqual(link, f"https://github.com/o/r/blob/{HEAD}/a.go#L2")
        self.assertEqual(prctl.pr_label(pr), "o/r stack #5 to #7")


class RosterOnlyTest(unittest.TestCase):
    def test_only_keeps_just_the_named_reviewers_in_dispatch_order(self):
        review = {"plugin": "/p", "conventions": ["/c/code.md"], "only": ["adversarial", "generic"]}
        roster = prctl.agent_roster(review, check_rules=True)
        self.assertEqual([(a["key"], a["agent"]) for a in roster],
                         [("generic", "lens:pr-generic"), ("adversarial", "lens:pr-adversarial")])

    def test_parse_only_rejects_unknown_reviewers_and_treats_blank_as_all(self):
        self.assertEqual(prctl.parse_only("generic, adversarial,generic"), ["generic", "adversarial"])
        self.assertIsNone(prctl.parse_only(""))
        self.assertIsNone(prctl.parse_only(None))
        with self.assertRaises(prctl.PrError):
            prctl.parse_only("generic,bogus")

    def test_only_accepts_lens_reviewers_and_leaves_the_rest_out_of_the_roster(self):
        self.assertEqual(prctl.parse_only("failure-modes,generic,correctness"), ["failure-modes", "generic", "correctness"])
        review = {"plugin": "/p", "conventions": ["/c/code.md"], "only": ["failure-modes", "correctness", "generic"]}
        roster = prctl.agent_roster(review)
        self.assertEqual([a["key"] for a in roster], ["correctness", "failure-modes", "generic"])
        review["only"].append("conventions")
        self.assertEqual([a["key"] for a in prctl.agent_roster(review)],
                         ["correctness", "failure-modes", "conventions", "generic"])


@unittest.skipUnless(HAS_JJ, "jj not installed")
class LocalPrepareTest(unittest.TestCase):
    """prepare-local against a real jj repo, which is the current directory."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = os.path.realpath(self.tmp.name)
        self.home = os.path.join(root, "home")
        self.repo = os.path.join(root, "my repo")
        PrepareTest.make_repo(self.repo)
        PrepareTest.write(self.repo, "a.go", "package a\nfunc A() {}\n")
        sh(self.repo, "jj", "commit", "-m", "base")
        PrepareTest.write(self.repo, "a.go", "package a\nfunc A() {}\nfunc B() {}\n")
        sh(self.repo, "jj", "commit", "-m", "Add B\n\nWhy B exists.")
        self.feat_id = PrepareTest.rev(self.repo, "@-")
        self.base_id = PrepareTest.rev(self.repo, "@--")
        self.prev = (os.getcwd(), os.environ.get("LENS_HOME"))
        os.chdir(self.repo)
        os.environ["LENS_HOME"] = self.home
        self.addCleanup(self.restore)

    def restore(self):
        cwd, home = self.prev
        os.chdir(cwd)
        if home is None:
            os.environ.pop("LENS_HOME", None)
        else:
            os.environ["LENS_HOME"] = home

    def test_a_revision_gets_a_workspace_and_diff(self):
        review = prctl.cmd_prepare_local("@-", focus="  the new B func ")
        pr = review["pr"]
        self.assertEqual((pr["head_sha"], pr["base_sha"]), (self.feat_id, self.base_id))
        self.assertEqual((pr["title"], pr["body"], pr["repo"], pr["local"]), ("Add B", "Add B\n\nWhy B exists.", "my repo", True))
        self.assertEqual(review["focus"], "the new B func")
        self.assertEqual(review["only"], ["generic", "adversarial"])
        self.assertTrue(review["slug"].startswith("local-my-repo-"))
        self.assertEqual(review["slug"], cores.repo_slug(self.repo))
        with open(os.path.join(review["workspace"]["path"], "a.go")) as f:
            self.assertEqual(f.read().count("func B"), 1)
        with open(review["diff"]) as f:
            self.assertIn("+func B() {}", f.read())
        self.assertEqual(cores.read_json(os.path.join(review["dir"], "review.json")), review)
        self.assertEqual([a["key"] for a in prctl.agent_roster(review)], ["generic", "adversarial"])

    def test_a_range_is_reviewed_from_where_it_branches(self):
        PrepareTest.write(self.repo, "b.go", "package a\n")
        sh(self.repo, "jj", "commit", "-m", "Add b.go")
        review = prctl.cmd_prepare_local("@---..@-")
        self.assertEqual(review["pr"]["base_sha"], self.base_id)
        self.assertEqual(review["pr"]["files"], 2)

    def test_full_runs_the_lens_reviewers_too(self):
        review = prctl.cmd_prepare_local("@-", full=True)
        self.assertIsNone(review["only"])
        keys = [a["key"] for a in prctl.agent_roster(review)]
        self.assertIn("security", keys)
        self.assertIn("generic", keys)
        self.assertEqual([a["key"] for a in prctl.agent_roster(prctl.cmd_prepare_local("@-"))],
                         ["generic", "adversarial"])

    def test_an_empty_revision_is_an_error_that_says_so(self):
        with self.assertRaises(prctl.PrError) as ctx:
            prctl.cmd_prepare_local("@")
        self.assertIn("no changes to review", str(ctx.exception))

    def test_two_reviews_of_one_head_do_not_share_a_directory(self):
        first = prctl.cmd_prepare_local("@-")
        second = prctl.cmd_prepare_local("@-")
        self.assertNotEqual(first["dir"], second["dir"])
        self.assertNotEqual(first["workspace"]["name"], second["workspace"]["name"])
        self.assertTrue(os.path.isdir(first["workspace"]["path"]))
        self.assertTrue(os.path.isdir(second["workspace"]["path"]))

    def test_collect_and_compose_give_a_page_spec_with_no_links(self):
        review = prctl.cmd_prepare_local("@-")
        with open(os.path.join(review["findings_dir"], "generic.json"), "w") as f:
            json.dump({"agent": "generic", "status": "done", "summary": "1 issue", "findings": [
                {"source": "func B() {}", "sourcefile": "a.go", "line": 3, "explanation": {"if": "this is bad", "then": "that breaks"}, "why": "Empty body"}]}, f)
        with open(os.path.join(review["findings_dir"], "adversarial.json"), "w") as f:
            json.dump({"agent": "adversarial", "status": "done", "summary": "crush: none", "findings": []}, f)
        out = prctl.cmd_collect(review["dir"])
        self.assertEqual((out["agents"], out["findings"], out["failed"]), (2, 1, []))
        collected = cores.read_json(os.path.join(review["dir"], "collected.json"))
        found = collected["findings"][0]
        self.assertNotIn("link", found)
        self.assertEqual(found["location"], "verified")
        self.assertTrue(found["hunk"]["in_diff"])
        spec_path = os.path.join(prctl.SPEC_BASE, "visualize-pr-review", "quick-review-test.json")
        self.addCleanup(lambda: os.path.exists(spec_path) and os.remove(spec_path))
        composed = prctl.cmd_compose(review["dir"], spec_path)
        spec = cores.read_json(spec_path)
        self.assertEqual(composed["roster"], 2)
        self.assertEqual(spec["title"], "Quick Review")
        self.assertIn("my repo", spec["eyebrow"])
        self.assertEqual(spec["pr"]["url"], "")
        self.assertEqual(spec["pr"]["title"], "Add B")
        self.assertNotIn("additions", spec["pr"])
        self.assertIn("covered my repo", spec["overview"]["summary"])

    def test_a_checkout_of_a_github_repo_reviews_in_the_same_home_as_a_pr_review(self):
        sh(self.repo, "jj", "git", "remote", "add", "origin", "https://github.com/Veeam-VDC/Foo.git")
        review = prctl.cmd_prepare_local("@-")
        self.assertEqual(review["slug"], cores.gh_slug("Veeam-VDC", "Foo"))
        self.assertEqual(review["repo_home"], os.path.join(self.home, "gh-veeam-vdc-foo"))
        self.assertTrue(review["dir"].startswith(os.path.join(review["repo_home"], "reviews")))

    def test_cleanup_forgets_the_workspace_in_the_users_repo_and_keeps_the_review(self):
        review = prctl.cmd_prepare_local("@-")
        self.assertIn(review["workspace"]["name"], out_of(self.repo, "jj", "--no-pager", "workspace", "list"))
        out = prctl.cmd_cleanup(review["dir"])
        self.assertTrue(out["workspace_forgotten"])
        self.assertFalse(os.path.exists(review["workspace"]["path"]))
        self.assertNotIn(review["workspace"]["name"], out_of(self.repo, "jj", "--no-pager", "workspace", "list"))
        self.assertTrue(os.path.isfile(os.path.join(review["dir"], "review.json")))

    def test_the_cli_prints_the_review(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = prctl.main(["prepare-local", "--rev", "@-", "--focus", "api"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(buf.getvalue())["focus"], "api")


class CliTest(unittest.TestCase):
    def run_main(self, *argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = prctl.main(list(argv))
        return code, json.loads(buf.getvalue())

    def test_errors_print_json_and_exit_one(self):
        code, out = self.run_main("collect", "--review", "/nonexistent/review")
        self.assertEqual(code, 1)
        self.assertIn("run `prepare` first", out["error"])
        code, out = self.run_main("prepare", "--pr", "https://example.com/x")
        self.assertEqual(code, 1)
        self.assertIn("not a GitHub PR url", out["error"])

    def test_agents_prints_the_roster(self):
        with tempfile.TemporaryDirectory() as d:
            rules = os.path.join(d, "review-rules")
            os.makedirs(rules)
            for key, _ in prctl.LENS_REVIEWERS:
                open(os.path.join(rules, f"{key}.md"), "w").close()
            rdir = os.path.join(d, "r")
            os.makedirs(rdir)
            cores.write_json(os.path.join(rdir, "review.json"), {"plugin": d, "conventions": []})
            code, out = self.run_main("agents", "--review", rdir)
        self.assertEqual(code, 0)
        self.assertEqual([a["key"] for a in out["agents"]][-2:], ["generic", "adversarial"])


if __name__ == "__main__":
    unittest.main()
