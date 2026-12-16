---
name: fix-comments
description: >-
  Apply comment standards to the current working-copy change (@): no
  TODO/FIXME, no header comments on unexported constructs, godoc headers
  only in shared (non-internal) Go packages, remaining comments placed
  beside the code they explain and kept only when they state a constraint
  the code cannot show. Reads the diff — scoped to just @, to the stack
  since the last bookmark, or to the stack since trunk — and edits only
  comments on @. A targeted run-pseudolinter variant with no standards
  file to read; the rule is fixed. Use when asked to fix comments, clean
  up comment noise, or trim over-explained comments. Invoke as
  /fix-comments.
argument-hint: "[current|bookmark (default)|stack]"
---

# Fix Comments

Apply the fixed comment standard as a final refinement to current change
(`@`). Same shape as `run-pseudolinter`, narrowed to comments — no
standards file to load; the rules below are the whole standard.

## Inputs

- **Scope** (optional) — `current` | `bookmark` | `stack`. Default
  `bookmark`.
  - `current` — read only `@`'s own diff.
  - `bookmark` — read every revision since the last bookmark
    (`closest_bookmark(@)..@`).
  - `stack` — read every revision since trunk (`trunk()..@`).

Widening scope only widens what gets *read*. Every fix still lands on
`@` only — editing a file always changes whatever is checked out, which
is `@`, regardless of scope. Never use `jj edit` or otherwise switch
working copy to another revision in this skill.

## The rules

The default for every comment is omit. It survives only by passing every
rule.

### Placement and value

1. No `TODO` or `FIXME` comments.
2. Unexported constructs get no header comment.
3. Exported constructs, and the package comment, get a header comment
   only in a **shared package**. Elsewhere, remove it.
   - Go only. A package is shared when its import path has no
     `internal/` segment and it is not `package main`.
   - Outside Go, treat every header as unexported: remove it.
   - Never add a missing header; only trim or keep an existing one.
4. Every remaining comment sits as close to its target as possible:
   comment the code, not the header.
5. Keep a comment only if both hold:
   1. the constraint it explains is not visible in the code, and
   2. if the next change broke that constraint, the process or system
      would misbehave.

### Quality

1. One line preferred. Three lines maximum.
2. Never restate what the code already shows.
3. Never reference tickets, documents, other constructs, or anything
   outside the commented construct. A comment may name only its own
   construct (the godoc leading name) and that construct's parameters
   and fields. No sentinel errors, other types, functions, or callers.
4. Exported comments (Go, shared packages) follow godoc: open with the
   construct's name and read as a full sentence.

Examples (kept):
```go
// Server dedupes on Key; without it a retry double-charges.
if req.Key == "" {
	return err
}
```
```go
// Split returns non-overlapping ranges in ascending order.   (shared pkg)
func Split(r Range, n int) []Range {
```

Examples (removed):
```go
// maxAttempts is the maximum number of attempts.
const maxAttempts = 3

// Retry is called by worker.Run and returns ErrGiveUp.   (references others)
func Retry(ctx context.Context, fn func() error) error {

// TODO: handle the empty case
```

### Unit tests

Unit test files hold to a stricter version of the same rules. In
`_test.go` files, no construct gets a header comment, including `Test`
funcs, which are exported by name but are not API. Keep only an in-body
comment when the test's outcome depends on a runtime condition the code
cannot express (a race, a platform quirk, an external service's
behavior, a flaky timing window), and state the condition, not what the
test does.

Kept:
```go
func TestRetry_GivesUpOnPersistentError(t *testing.T) {
	// Skips under TestMain overrides; assumes default global config.
```

Removed:
```go
// Tests that Retry gives up after maxAttempts and returns the last error.
func TestRetry_GivesUpAfterMaxAttempts(t *testing.T) {
```

## Step 1 — Get the diff

Run the command matching requested scope (default `bookmark`):

```bash
# current
jj diff --no-pager

# bookmark
jj diff --from 'closest_bookmark(@)' --to '@' --no-pager

# stack
jj diff --from 'trunk()' --to '@' --no-pager
```

`closest_bookmark(@)` resolves to whatever bookmark this stack sits on
(trunk, if not stacked on anything).

## Step 2 — Apply the rules

Spawn one sub-agent with this brief (fill in the scoped diff command):

> You are a nit-fixing agent focused exclusively on comment content.
>
> 1. Get the diff: `[scoped diff command from Step 1]`
> 2. Apply these rules to every comment on a changed line, and to any
>    comment directly attached to a changed declaration/function/block:
>
>    [paste the full "The rules" section above verbatim, including
>    its subsections]
>
> **Your task:**
> - For each file touched in the diff, read the full file so you have
>   the construct's real context, not just the diff hunk. For Go files,
>   decide shared vs. not from the file's import path.
> - For each comment in scope, decide: omit, trim, move, or leave
>   as-is. Only touch comments — do not edit code logic, formatting, or
>   non-comment lines. Moving a header comment to the line it explains
>   is a comment edit.
> - A comment already in the file is not evidence it is correct. The
>   default is omit; a failed or uncertain rule means omit.
> - Nits are refinements — do not refactor or restructure code.
> - Apply every fix by editing the files as currently checked out. Do
>   not run `jj edit` or otherwise switch the working copy — even
>   though the diff may span multiple revisions, every fix must land
>   on `@`.
>
> **Report back**, as your final output, one entry per file in the
> diff's changed scope: the file path and whether you `changed` or left
> it `unchanged`. No per-comment detail.

Record the sub-agent's report — source for the summary table in Step 4.

## Step 3 — Verify

Invoke the `lint-fix` skill. Don't claim work done until it passes.

## Step 4 — Summary table

After verification passes, render a single Markdown table:

| File | Status |
|---|---|
| [file] | changed / unchanged |

- One row per file reported back in Step 2.
- No per-comment rows, counts, or diff stats.
