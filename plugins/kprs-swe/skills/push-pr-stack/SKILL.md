---
name: push-pr-stack
description: >-
  Push a stack of jj changes to GitHub and open pull requests for
  each bookmarked revision. Walks through: selecting revisions,
  auto-generating bookmark names and PR descriptions, collecting
  reviewers, creating PRs, and returning URLs. Use when the
  user wants to push changes and open PRs, push a stacked PR series,
  or ship work to GitHub.
model: haiku
---

# Push PR Changes

When the user invoked `/push-pr-stack`, that invocation is prior
approval to describe, bookmark, push, and open PRs for the selected
revisions — don't ask for separate approval before those actions. If
you invoked this skill on your own initiative, confirm with the user
before Step 2.

## Inputs

- **mode**: `manual` (default) or `auto`. In `auto` the caller (e.g. the
  lens pipeline) has already been authorized to open the PRs and supplies
  every answer below, so the skill never asks anything. Each step notes
  what changes in `auto`.
- **revisions** (optional): the earliest and latest change ids of the
  stack.
- **base** (optional): the branch the stack builds on.
- **ticket** (optional): the ticket ID used in bookmark names. May be
  "none" when the user says there is no ticket.

## Step 1 — Select revisions

Count revisions since trunk:

```
jj log -r 'trunk()..@' --no-pager -T 'change_id.short() ++ "\n"'
```

- **If `revisions` was supplied:** use it. No selection step.
- **If exactly one revision:** auto-select it. No confirmation ask —
  go straight to Step 2.
- **Otherwise:** invoke `kprs-swe:select-revs`. Don't proceed until user
  confirms selection and you have the change IDs to work with.

## Script

`$S` below is short for `python3 ${CLAUDE_SKILL_DIR}/scripts/pps.py`.
Write it out in full every time, since shell variables don't survive
between calls. It prints compact JSON. On `{"status":"error"}` (exit 1),
halt and report the message. Don't hand-roll the `jj log` / `gh pr`
calls it replaces.

## Step 2 — Plan and assign bookmarks

1. **Ticket ID.** Use `ticket` when supplied. Otherwise, if not already
   established this session, ask once:
   "What ticket ID should be used for this stack's branch names? (e.g.
   `DP-1234`)." Reuse same ticket ID for every revision in the stack —
   don't ask again per revision. If the user says "no ticket", omit
   `--ticket` below; never pass a placeholder like `noticket`.
2. Run `$S plan <earliest> <latest> [--ticket <ticket>] --out <scratch dir>`.
   Trunk revisions are excluded. Each entry in `revisions` (oldest first)
   carries `change_id`, `bookmark`, `bookmark_exists`, `base`, `title`,
   `title_file`, `body_file`, `needs_description`, `plan_docs`, and, for an
   existing bookmark that doesn't start with `kprs/`, `rename_to`.
3. **Description.** For any revision with `needs_description: true`,
   dispatch the `keepers:describe-revision` agent to generate one, with the change's
   goal and `apply` in its prompt (ask the user for the goal only if you
   don't have it) — don't ask user to write the description — then rerun
   `plan`. Run `jj edit` to that revision first. Bookmarks, bases, titles, and bodies all depend
   on descriptions.
4. **Base.** When `base` was supplied, use it as the first revision's
   base. Otherwise, `base_ambiguous` means two bookmarked branches sit
   directly below the stack. Ask which one the stack builds on, then use
   it as the first revision's base.
5. For each revision with `bookmark_exists: false`, create the proposed
   bookmark: `jj bookmark create <bookmark> -r <change_id>`. The script
   has already built the name (`kprs/<ticket>/<slug>`, or `kprs/<slug>`
   with no ticket; lowercased, slug ≤50 chars, ticket not repeated in
   the slug) and suffixed it if it collides — don't rename it.
6. For each revision with `rename_to`, run
   `jj bookmark rename <bookmark> <rename_to>` without asking the user,
   and use the new name from here on. Other existing bookmarks keep
   their names.

Show a table (change ID, bookmark, title) so the user sees what was
created, then continue to Step 3 — informational only, not a
confirmation gate.

## Step 3 — Reviewers

Assume CODEOWNERS are the only reviewers — don't pass `--reviewer`,
don't ask user to name reviewers. Add explicit reviewers only if user
already named them (this conversation or elsewhere) unprompted.

## Step 4 — PR descriptions

`plan` already built each PR's title and body from its revision's
description, verbatim: the first line is the title and the remainder is
the body, in `title_file` and `body_file`. Every revision gets its own
bookmark, so each PR covers exactly one revision. Don't read the body
files back, and don't ask the user to draft or approve them.

## Step 5 — Remove shipped plan docs

Plan docs are standalone `{plan-name}.md` files at the repo root, meant
to be deleted once the work they describe ships. `plan_docs` lists, per
revision, the root-level `.md` files it added that aren't standard
project files and still exist on disk. Delete each one and fold the
deletion into that revision:

```
rm <plan-name>.md
jj squash --into <change_id>
```

(If `<change_id>` is `@`, plain `jj squash` targets the parent
automatically — use `jj squash --into <change_id>` for any
non-working-copy revision in the stack.)

## Step 6 — Verify each bookmark

For each bookmarked revision (oldest first), before creating any PR,
dispatch the `keepers:assert-green` agent on the repo directory.

- Passes → proceed to Step 7.
- Fails for any bookmark → **halt immediately**. Report which bookmark
  failed and why. Don't proceed to Step 7 until user resolves it and
  verification passes for that bookmark. Re-dispatch `keepers:assert-green`
  after each fix attempt; continue only once it passes. In `auto`, stop
  and report the failure to the caller instead of waiting.

## Step 7 — Create PRs

For each revision (oldest first, so base PRs come before their
dependents), run:

```
$S pr <bookmark> <base> --title-file <title_file> --body-file <body_file> \
  [--reviewer <user> ...] [--draft] [--repo <owner>/<repo>]
```

It pushes the bookmark, then reuses the open PR for that branch if there
is one, moving its base when the base is wrong (`base_fixed`).
If it returns `{"status":"bad_prefix","bookmark":...,"suggested":...}`,
the bookmark doesn't start with `kprs/`: run
`jj bookmark rename <bookmark> <suggested>` without asking the user,
retry with the new name, and pass the new name as `<base>` for the
revisions above it.
Otherwise it creates the PR, assigned to you (`--assignee @me`). Reuse
makes re-running a stack safe. The result's `action` is `created` or
`reused`. Collect each `url`. A push or `gh` failure halts with the
error — PRs already handled stay as they are.

## Step 8 — Link PRs as a GitHub stack

Run `$S link <url-1> <url-2> ... <url-N>` with every URL from Step 7,
oldest first. It accepts only PR URLs: `gh stack link` treats any other
argument as a branch and creates a PR for it. It returns `linked`,
`skipped` (one PR), `not_installed` (don't install it for the user),
`not_enabled` (stacked PRs are off for the repo), or `failed` with a
`message`. None of these halt the run — the PRs are already open. Note
anything other than `linked` or `skipped` in Step 9.

## Step 9 — Report

Print a table of all PRs, with Step 7's `action`:

| Bookmark | PR URL | Action |
|----------|--------|--------|
| `kprs/dp-1234/add-auth-handler` | https://github.com/org/repo/pull/42 | created |
| `kprs/dp-1234/add-auth-tests` | https://github.com/org/repo/pull/43 | reused (base fixed) |
| `kprs/add-auth-docs` (no ticket) | https://github.com/org/repo/pull/44 | created |

## Step 10 — Delayed readiness check

Offer to score the stack in 10 minutes with `kprs-swe:evaluate-pr-stack`,
giving it the first PR URL from Step 7. The delay gives automated
reviewers time to comment.

- **`manual`:** ask once: "⚠️ Check this stack with evaluate-pr-stack in
  10 minutes?" On yes, schedule it with `CronCreate` as a one-shot, 10
  minutes out, with the prompt `/kprs-swe:evaluate-pr-stack <first-pr-url>`.
  On no, stop.
- **`auto`:** the caller's go-ahead already covers it, so accept without
  asking. Don't schedule it: add
  `"evaluate": {"after_seconds": 600, "url": "<first-pr-url>"}` to the
  result, and the caller runs it.
