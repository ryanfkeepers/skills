---
name: address-pr-review-comments
description: >-
  Address outstanding review comments — both inline review-thread
  comments and top-level PR conversation comments — on a GitHub PR.
  Given a PR review URL and a mode (auto | manual | lens, default
  manual), loads the review and investigates each comment on the
  bookmarked PR tip, stages a new jj revision only once it has concluded
  changes are needed, then either fixes every unresolved comment
  automatically or walks the user through each one for a
  fix/skip/investigate decision. Never posts comments; only lens mode
  resolves threads, and only those from automated reviewers. Use when the user
  pastes a PR review URL and asks to address, resolve, or fix up review
  comments, or invokes /address-pr-review-comments.
argument-hint: "<review-url> [auto|manual (default)|lens]"
---

# PR Comments

**IMPORTANT:** This skill never writes to the PR itself — no comments,
no reviews. It pushes commits (Step 6), and in `lens` mode only it
resolves review threads opened by **automated reviewers** once their fix
is pushed (Step 7). It never resolves a human's thread, in any mode. Every
other PR review API call is read-only.

**IMPORTANT:** Do not create a new revision until _after_ you have
(1) reviewed the PR (Steps 1-2), (2) investigated every comment and
found which ones need a change (Step 3, "Investigate first"), and
(3) concluded that at least one change needs to be made based on that
investigation. Until all three hold, the working copy and the stack
stay untouched: read-only `jj` and `gh` commands only, no file edits.

**IMPORTANT:** Step 3 (resolving comments) is code-edit only once the
revision is staged. Agent executing it must not describe or push a
revision, and must not run any `jj` command modifying revision state
directly (`jj describe`, `jj squash`, `jj git push`, etc.). Only
allowances: the one-time staging in Step 3 ("Stage the revision"), and
editing files to address PR comments. Revision lifecycle otherwise
stays with Steps 4 (verify) and 6 (describe, push). Step 5 (review)
edits files only to fix review findings.

## Inputs

- **Review URL** (required) — GitHub PR or PR-review URL, e.g.
  `https://github.com/<owner>/<repo>/pull/<number>` (optionally with a
  `#pullrequestreview-<id>` fragment, ignored — see Step 2).
- **Mode** (optional) — `auto`, `manual`, or `lens`. Default `manual`.
  `lens` is for the lens pipeline. It sorts each thread by author (Step 3)
  and adds Step 7.
- **Relay** (lens mode) — how to ask the user. The lens caller passes its
  question file; "ask the user" below means appending the question there
  and returning `needs_input` to the caller.

Parse `<owner>`, `<repo>`, `<number>` from URL up front; every later
`gh` call needs them.

## Step 1 — Locate the PR tip

Read-only. Assumes `@` is the bookmarked PR tip.

```
jj bookmark list -r 'closest_bookmark(@)' --no-pager
```

Record the bookmark name — you need it for Steps 2, 3, 5, and 6. Verify
it is the PR from the URL, not some other revision in the stack:

```
gh pr view <bookmark-name> --json number
```

If the number doesn't match `<number>` from the URL, **halt**, report
the mismatch — don't guess which bookmark was intended.

## Step 2 — Load the review

Before pulling review comments, load the full PR change context — not
just the top-of-tree diff. Review comments point at lines that may be
several commits back in the stack, so you need every revision in this
PR, not just `@`.

```
jj log -r 'closest_bookmark(@-)..@' --no-pager
jj diff --from 'closest_bookmark(@-)' --to '@' --no-pager
```

`@` is the bookmarked PR tip located in Step 1. `closest_bookmark(@-)`
resolves to the *parent* branch point, not this PR's own bookmark — this
PR's bookmark sits on `@`, so the lookup from `@-` walks up to whatever
bookmark this PR is actually stacked on (trunk, if not stacked on
anything). Using that instead of `trunk()` keeps the range scoped to
this PR's own commits when it sits atop another bookmarked PR. The `log` call shows every
commit in the PR; the `diff` call shows their combined effect, so a
comment on a line touched two commits ago still resolves against the
right context.

Then invoke `keepers:load` on the review URL for orientation (PR
description, touched files, surrounding discussion).

The PR page itself won't reliably expose individual review comments to
a plain page fetch, so pull the structured review threads *and* the
top-level (issue) comments directly — a reviewer's "please also check
X" on the PR conversation, not attached to a line, is easy to miss if
you only read `reviewThreads`:

```
gh api graphql -f query='
  query($owner:String!, $repo:String!, $number:Int!) {
    repository(owner:$owner, name:$repo) {
      pullRequest(number:$number) {
        reviewThreads(first:100) {
          nodes {
            id
            isResolved
            path
            line
            comments(first:50) { nodes { body author { login __typename } url } }
          }
        }
        comments(first:100) {
          nodes { id body author { login __typename } url createdAt }
        }
      }
    }
  }' -f owner=<owner> -f repo=<repo> -F number=<number>
```

From `reviewThreads`, keep only `isResolved == false` threads. A URL
fragment naming a specific review (`#pullrequestreview-<id>`) doesn't
narrow this set — address every outstanding thread on the PR, since a
review is just one batch of comments among possibly several.

Top-level `comments` carry no `isResolved` field — GitHub tracks
resolution only for review threads — so keep all of them every run.
Treat each as its own pseudo-thread with `path = null`, `line = null`.
Sort the merged list by `(path, line)`, null-path (top-level) entries
first, ordered among themselves by `createdAt`; this keeps the walk
order stable across runs. When presenting a top-level entry (Step 3),
label it `(top-level)` in place of `file:line`.

If zero outstanding threads and zero top-level comments, report that
and stop — skip Steps 3-7. No revision has been created.

## Step 3 — Resolve each comment

### Investigate first

For each thread, **investigate before acting**: read the file around
`path:line` (for a top-level comment, read whatever part of the diff
or codebase it references — no line to anchor on), understand what
the comment is pointing at, form a view on the right fix (or why no
fix is needed). Investigation is read-only: no edits and no new
revision.

Conclude per thread whether a change is needed. A revision is staged
only when at least one thread's investigation concludes a change is
needed (and, in manual mode, the user chooses **Fix it**). If no thread
needs a change, report that with each thread's reasoning and stop —
skip Steps 4-7; no revision is created.

### Stage the revision

Do this once, immediately before the first edit — after the
investigation above has concluded a change is needed, never before:

```
jj new -A @
jj bookmark advance
```

Run in this order: `jj new -A @` inserts a fresh empty revision right
after the current `@` (rebasing any existing children of `@` onto it),
becoming the new working-copy revision — plain `jj new` can leave the
stack in a bad shape if `@` isn't a head. `jj bookmark advance` then
moves the bookmark recorded in Step 1 from the old `@` (now `@-`) onto
the new `@` (its defaults — `--to @`, from `heads(::@ & bookmarks())` —
do exactly this). From here on, the revision is edit-only, per the
top-level note.

### Applying changes

### Auto mode

Investigate every thread first. If any needs a change, stage the
revision, then for each such thread apply the fixup directly and report
one line: comment summary → what changed (`file:line`, or
`(top-level)` with no line to cite). Threads that need no change get a
one-line reason instead. No confirmation between threads.

### Lens mode

Classify each thread by the author of its first comment:
- **Automated**: `author.__typename == "Bot"`, or the login ends in
  `[bot]`.
- **Human**: everyone else.

Then act by class:
- **Automated**: fix it as in auto mode (if investigation concludes a
  change is needed). Remember the thread `id` for Step 7.
- **Human, trivial**: nit level with no behavior change (naming, a typo,
  a single-spot style fix). Fix it as in auto mode. Never resolve it.
- **Human, non-trivial**: run the manual flow below for it, asking through
  the relay. Never resolve it.

### Manual mode (default)

Before walking threads, scan the sorted list for duplicates: threads
raising the *exact same* request in different locations (e.g. the
same reviewer asking for the same rename, the same missing check, the
same nit — reworded or not — applied to multiple files/lines). Group
only on functional identity — same fix, same reasoning. A shared
*theme* or *pattern* across otherwise-distinct comments (different
fixes that happen to relate) doesn't qualify; treat those as separate
threads with their own fix/skip/investigate decision.

Investigate each thread or group as below; stage the revision when the
user first chooses **Fix it** (or asks for a fix mid-investigation), not
before.

For each duplicate group, batch it: list the `file:line` of every
occurrence, quote the original body of one arbitrary occurrence as the
example, ask the fix/skip/investigate question once for the group, apply
the chosen action to every occurrence in it. For everything else, walk
threads individually, in order:

1. Show the comment (author, `file:line` or `(top-level)`) with its
   original body quoted verbatim, followed by your investigation (root
   cause, proposed fix) — label it `Comment i/N` (a batched group counts
   as one `i` for numbering). The quoted original is always shown
   alongside your summary and findings, never in place of them, and
   never omitted before the fix/skip/investigate question. For a
   batched group, quote one arbitrary occurrence as the example.
2. Ask the user to choose:
   - **Fix it** — apply the fixup(s), show the diff(s).
   - **Skip it** — leave as-is, note as skipped.
   - **Investigate further** — open-ended conversation. Keep
     discussing (fix inline if the user asks mid-conversation) until
     the user says the investigation is resolved and you should move
     on. Then continue to the next thread (or group).

Voice example (single comment; a batched group reads the same way, just
with every occurrence's location listed, one arbitrary occurrence
quoted, and one shared investigation):
> Comment 2/4 — `retry.go:42`, from `@reviewer`:
> "This increments on the wrong branch — should count failed attempts,
> not successful ones."
>
> Investigation: confirmed — `attempts++` sits inside the success
> branch, so a permanently-failing call never trips the retry cap.
> Fix: move the increment above the early return.

Counter-example (avoid):
> Applying all four fixes silently in manual mode, then asking "does
> this all look OK?" at the end — the user never got the per-comment
> fix/skip/investigate choice they asked for.

## Step 4 — Verify

Skip this step if no revision was staged. Otherwise dispatch
the `keepers:assert-green` agent. If it fails, **halt** — report what
failed, wait for the user to resolve it, re-dispatch `keepers:assert-green`.
Don't proceed to Step 5 until it passes. In lens mode, report the failure
to the caller instead of waiting.

## Step 5 — Review before pushing

Skip this step if no revision was staged, or Step 3 left `@` with no
changes (`jj diff --no-pager` is empty).

Otherwise, review the `@` diff twice, in this order:

1. **Built-in review.** Invoke `code-review` on the `@` diff.
2. **Adversarial review.** Give the reviewer only the PR's goal
   (from the PR description loaded in Step 2) and the `@` diff, so its
   read is independent of this session's view of the comments.
   1. Write the prompt and diff to a temp file. Prompt: "Review this
      change for bugs, risky behavior, and anything a senior engineer
      would block. Do not edit any files. Goal: <goal>. For each issue
      give file, line, the problem in one line, and the concrete
      evidence. Say 'no issues' if there are none."
   2. Use the first reviewer that is available and runs successfully:
      1. `crush`: `crush run --quiet --cwd <repo root> < <prompt file> > <out file>`,
         then read `<out file>`.
      2. `codex`: `codex exec -s read-only -C <repo root> --skip-git-repo-check --ephemeral -o <out file> - < <prompt file>`,
         then read `<out file>`.
      3. Claude: a `general-purpose` agent on a Claude model different
         from this session's (`opus` if this is Sonnet, else `sonnet`),
         given the same prompt and diff, prefixed with "You are an
         adversarial reviewer. Assume the change is wrong and try to
         break it."
   3. Check each reported issue against the code with
      `keepers:adversarial-validator`. Drop the ones it does not confirm.

If either review reports a confirmed issue, **ask the user** (⚠️) how to
handle each one — fix, skip, or investigate — the same way as manual
mode in Step 3. In lens mode, ask through the relay. Apply the chosen
fixes (edit-only), re-dispatch `keepers:assert-green` (Step 4), then repeat
this step's reviews on the new `@` diff. Loop until both reviews come
back clean or the user skips every remaining issue.

## Step 6 — Describe and push

Dispatch the `keepers:describe-revision` agent to write the description for the new
revision, with the goal "address review comments" and `apply` in its
prompt. Then:

```
jj git push --bookmark <bookmark-name>
```

Using the bookmark name captured in Step 1. Skip this step if no
revision was staged.

## Step 7 — Resolve automated threads (lens mode only)

After the push succeeds, resolve each **automated** thread you fixed:

```
gh api graphql -f query='mutation($id:ID!){resolveReviewThread(input:{threadId:$id}){thread{isResolved}}}' -f id=<thread id>
```

Never resolve a human's thread, trivial or not. Top-level conversation
comments have no resolution on GitHub, so addressing them is enough. Report
which threads were resolved and which human threads are still open.
