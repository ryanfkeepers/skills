---
name: quick-run
description: >-
  Coordinator that runs a small, already-understood change from request to
  reviewed PR stack: (diagnose) → plan-goal → add-code → self review →
  adversarial review → run-pseudolinter → fix-comments →
  vibediff → re-review → split and describe-revision → push-pr-stack → address-pr-review-comments
  → notify. Takes one input, `plan` (new addition or user-specified change)
  or `check` (bug, cleanup, targeted fixup), plus an optional URL, paste, or
  short explanation. Use when the user invokes /lens:quick-run, or says
  "quick run", or has a clear idea or spec for a small change and wants
  it taken all the way to PRs without hand-holding each step.
argument-hint: "<plan|check> [url | pasted text | short explanation]"
---

# Quick Run

Run a fixed sequence of other skills on a small change. This skill only
sequences; each step's own skill does the work and owns its own rules.

Invoking this skill is the user's prior approval to describe revisions,
create bookmarks, push, and open PRs. It is not approval to skip a gate
(Steps 1, 3 and 8) or to push past a failed step.

## Input

- **Mode** (required) — `plan` or `check`.
  - `plan`: a new addition or a user-specified change.
  - `check`: a bug, cleanup, or other targeted fixup.
  - Missing or unclear → ask with `AskUserQuestion` (⚠️), nothing else.
- **Material** (optional) — a URL, a paste, or a short explanation.
  Load it before Step 1: `gh` for GitHub links, the Atlassian MCP tools
  for Jira/Confluence, `web-fetch` for other URLs. Pasted text and
  explanations are used as given. Keep a one-paragraph **goal statement**
  from it; Steps 2, 4, 5 and 10 reuse it.

With no material, the first skill that needs a goal (`diagnose` or
`kprs-swe:plan-goal`) asks for one.

## Flow

Carry straight from each step to the next. Stop only for (a) an inner
skill waiting on the user, which is that skill's pause and not this
flow's, (b) the Step 1, Step 3 and Step 8 gates, or (c) a failure.

On any failure (a skill errors, a build or test breaks and the step can't
fix it, a push is rejected), stop, mark it with 🛑, report the step and
the error, and do not run later steps. Later steps push code, so a
failed earlier step must never be skipped past.

### 1. Diagnose (`check` only)

Skip for `plan`. Invoke `diagnose` on the material. Run it through
Phase 4 (feedback loop, reproduce, hypothesise, instrument) and stop
before Phase 5: the fix is written in Step 3 from the plan, not here.
Remove any `[DEBUG-…]` instrumentation it added. Fold the repro loop, the
confirmed root cause, and the regression-test seam (or its absence) into
the goal statement so the plan covers them.

Then halt. Present the diagnosis (repro, root cause, proposed fix
direction) and ask with `AskUserQuestion` (⚠️) whether to proceed to
planning on it. Options: "Approve diagnosis", and "Revise" (the user
types corrections via Other). On revise, redo the affected part of the
diagnosis and ask again. Do not start Step 2 until approved.

### 2. Plan

Invoke `kprs-swe:plan-goal` with the goal statement as its Phase 0 answer. It
asks its own questions and writes the plan document.

### 3. Gate — go ahead, then implement

`kprs-swe:plan-goal` ends by waiting for the user to direct implementation. That
direction is the go-ahead. Silence is not a go-ahead. Once given,
invoke `kprs-swe:add-code` with the plan.

### 4. Self review

Invoke `code-review` on the `@` diff (`jj diff --no-pager`). Fix every
finding that is a correctness, security, or error-handling defect, and
stay inside the plan's scope. Leave style and preference items to Steps 6
and 7. Keep the unfixed findings for the Step 13 summary.

### 5. Adversarial review

Give the reviewer only the goal statement and the `@` diff, so its read is
independent of this session's design.

1. Write the prompt and diff to a temp file. Prompt: "Review this change
   for bugs, risky behavior, and anything a senior engineer would block.
   Do not edit any files. Goal: <goal>. For each issue give file, line, the problem in one line,
   and the concrete evidence. Say 'no issues' if there are none."
2. Use the first reviewer that is available and runs successfully:
   1. `crush`: `crush run --quiet --cwd <repo root> < <prompt file> > <out file>`,
      then read `<out file>`.
   2. `codex`: `codex exec -s read-only -C <repo root> --skip-git-repo-check --ephemeral -o <out file> - < <prompt file>`,
      then read `<out file>`.
   3. Claude: a `general-purpose` agent on a Claude model different from
      this session's (`opus` if this is Sonnet, else `sonnet`), given the
      same prompt and diff, prefixed with "You are an adversarial
      reviewer. Assume the change is wrong and try to break it."
3. Check each reported issue against the code with
   `keepers:adversarial-validator`. Fix the confirmed ones, drop the rest.

### 6. Personal standards

Dispatch the `keepers:run-pseudolinter` agent with scope `current`. It runs
the repo's own `pseudolinter` skill when there is one, else the user's
personal standards.

### 7. Comments

Invoke `kprs-swe:fix-comments`.

### 8. Gate — vibediff

1. Find a running instance: `pgrep -fl vibediff`. If one has its working
   directory at the repo root (`lsof -a -p <pid> -d cwd`), reuse it: take
   its port from `-port` (default 8888) and `open http://localhost:<port>`.
2. Otherwise pick a free port
   (`python3 -c "import socket;s=socket.socket();s.bind(('localhost',0));print(s.getsockname()[1])"`)
   and start it from the repo root so it outlives this step:
   `nohup vibediff -port <port> > <log> 2>&1 &`. It opens the browser
   itself. Record that this run started it.
3. Ask with `AskUserQuestion` (⚠️): "vibediff is open at
   http://localhost:<port>. Review the change." Options: "Go ahead",
   and "Changes needed" (the user types the requests via Other).
4. Stay on this step until the user says "go ahead" (the "Go ahead"
   option, or those words typed). Any other reply (code review notes,
   change requests, questions, comments, or anything else) is not a
   go-ahead:
   - Change requests and review notes: apply them as given (the user has
     approved them by asking). Don't add changes the user didn't ask for.
   - Questions and comments: answer them.
   Then re-ask the Step 3 question. Repeat until "go ahead". Never
   continue to Step 9 on any other signal.
5. Stop vibediff only if this run started it, and only after the user's
   go-ahead.

### 9. Re-review

Run only if Step 8 led to edits (across all of its rounds); otherwise skip. Repeat Step 4 once. Do
not loop back to vibediff: report any Step 9 fixes in Step 13 so the user
knows the code moved after their review.

### 10. Split and describe

1. Split only when the change holds more than one separable logical
   change or is too large for one reviewable PR. Then invoke
   `kprs-swe:split-rev` in `auto` mode with `no-desc`. Otherwise leave
   it as one revision.
2. For each revision in `trunk()..@`, oldest first: `jj edit <rev>`,
   then dispatch the `keepers:describe-revision` agent with the goal statement and
   `apply`. When done,
   `jj edit` back to the stack tip.

### 11. Push

Invoke `kprs-swe:push-pr-stack` with `revisions` set to the earliest and
latest change ids, and `ticket` when the material names one. It asks for
whatever else it needs, and that pause is its own. Decline its Step 10
offer to schedule a readiness check, because Step 12 covers the wait.
Keep the PR URLs it reports, oldest first.

### 12. Follow up on review comments

1. Wait 10 minutes: run `sleep 600` with `run_in_background: true` and do
   nothing else until its completion notice arrives. Automated reviewers
   need that time to comment.
2. For each PR, oldest first: `jj edit <bookmark>`, then invoke
   `kprs-swe:address-pr-review-comments` with the PR URL and mode `auto`. It
   stages its fix revision on the PR tip, which rebases the PRs above it.
3. After the last PR, push every stack bookmark that moved:
   `jj git push --bookmark <name>` for each.

### 13. Notify

Print a short summary, nothing more: PR URLs, then anything the user
should still look at (unfixed Step 4 findings, Step 9 post-review fixes,
which Step 5 reviewer ran if it was not crush, comments `address-pr-review-comments` skipped).
Also send a push notification if the `PushNotification` tool is
available (load it with `ToolSearch` `select:PushNotification`).
