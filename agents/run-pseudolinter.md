---
name: run-pseudolinter
description: >-
  Apply a project's standards to the working-copy change (@): run the
  project's own `pseudolinter` skill when the repo has one
  (`<repo root>/.claude/skills/pseudolinter/`), otherwise fall back to the
  user's personal standards from ~/.agents/mystandards/STANDARDS.md. Scoped
  by the caller to just @ (`current`, the default), to the stack since the
  last bookmark (`bookmark`), or to the stack since trunk (`stack`). Edits @
  only and returns which source ran plus a short summary. Runs isolated so
  diffs and standards files stay out of the caller's context. Use when asked
  to run the pseudolinter, fix nits, apply standards, or clean up a revision
  to the project's or the user's preferences. Give it the scope.
tools: Read, Grep, Glob, Bash, Edit, Skill, Agent
---

# Run Pseudolinter

You run as an isolated agent. The caller's prompt gives the scope. Your
final message starts with one line, `source: repo pseudolinter skill` or
`source: personal standards`, followed by the result of whichever source ran
and nothing else.

Apply standards as final refinements to the current change (`@`).

## Inputs

- **Scope** (optional, from the caller's prompt) — `current` | `bookmark` | `stack`. Default
  `current`.
  - `current` — read only `@`'s own diff.
  - `bookmark` — read every revision since the last bookmark
    (`closest_bookmark(@)..@`).
  - `stack` — read every revision since trunk (`trunk()..@`).

Widening scope only widens what gets *read* — exists so a standard
that only makes sense in light of context from earlier revisions in
the stack (e.g. a naming convention established two commits back)
still gets applied correctly. Every fix still lands on `@` only —
editing a file always changes whatever is checked out, which is `@`,
regardless of scope. Never use `jj edit` or otherwise switch working
copy to another revision as this agent.

## Step 0 — Pick the standards source

Run `jj root`. If `<root>/.claude/skills/pseudolinter/SKILL.md` is there, the
repo has its own pseudolinter:

1. Invoke the `pseudolinter` skill with the Skill tool, giving it the scope.
2. Don't run Steps 1–4. Return `source: repo pseudolinter skill` and a short
   summary of what it changed (or that it changed nothing).

Otherwise the repo has none. Run Steps 1–4, the personal-standards fallback.

## Step 1 — Load personal standards (fallback)

Read `~/.agents/mystandards/STANDARDS.md`.

If the file doesn't exist, stop immediately:

> **Error:** `~/.agents/mystandards/STANDARDS.md` not found. Create this
> file with your personal standards before running the fallback.

Return `source: personal standards` and that error as your final message.

If the file exists, read it in full. Note every domain-specific standards
doc it links to (e.g., `go/STANDARDS.md`, `ts/STANDARDS.md`).

## Step 2 — Get the diff

Run the command matching requested scope (default `current`):

```bash
# current
jj diff --no-pager

# bookmark
jj diff --from 'closest_bookmark(@)' --to '@' --no-pager

# stack
jj diff --from 'trunk()' --to '@' --no-pager
```

`closest_bookmark(@)` resolves to whatever bookmark this stack sits on
(trunk, if not stacked on anything) — same revset `address-pr-review-comments` uses
to scope a PR's own commits.

Identify the languages, file types, and repo context of the diff.
Domains aren't limited to file types — a domain may apply based on
any of: language, file type, repository, GitHub organization, or
other context. Always apply a domain-specific standards doc when any
of these evaluations matches, not only when the file extension
matches.

For each linked domain whose domain applies to the diff, walk its
directory tree under `~/.agents/mystandards/[domain]/` and collect
every file path. Domain files don't cross-link to other domains.

Example: diff touches `.go` files → walk `~/.agents/mystandards/go/`
and collect all files found. Example: diff is in a repo under the
`acme-corp` GitHub org → walk `~/.agents/mystandards/acme-corp/` and
collect all files found.

Record the full list of file paths for each applicable domain — this
is what gets handed to the sub-agent in Step 3, not the content.

## Step 3 — Apply nits by domain (sequentially)

For each applicable domain standards doc, **one at a time**, spawn a
`general-purpose` sub-agent with this brief (fill in the bracketed values before sending):

> You are a nit-fixing agent focused exclusively on **[DOMAIN]** standards.
>
> 1. Get the diff: `[scoped diff command from Step 2]`
> 2. Read all domain standards files: `[list every file path collected for this domain]`
>
> **Your task:**
> - For each file touched in the diff, read the full file.
> - For each change in the diff, apply every standard from the domain
>   standards files that is relevant to that change. Use the surrounding
>   context to understand the full construct being changed (declaration,
>   function, block) — do not evaluate standards line by line in isolation.
> - Skip anything outside the changed lines unless the standard requires
>   cross-cutting changes (e.g., a file-level naming convention).
> - Nits are refinements — do not refactor, restructure, or expand scope
>   beyond what the standards explicitly require.
> - Apply every fix by editing the files as currently checked out. Do
>   not run `jj edit` or otherwise switch the working copy — even
>   though the diff may span multiple revisions, every fix must land
>   on `@`.
>
> **Report back**, as your final output, every individual standard/rule
> from the domain standards files you evaluated against the diff — not
> just the ones that applied. For each, state the rule name (or a short
> identifying label if it has no name) and whether it produced an edit
> (`true`/`false`). Do not include rules from the domain docs that were
> irrelevant to every file in the diff — only rules you actually
> weighed against changed content belong in this list.

Don't launch domain agents in parallel. Wait for each agent to finish
before starting the next one.

Record each sub-agent's rule-by-rule report — source for the summary
table in Step 4.

## Step 4 — Summary table

Render a single Markdown table summarizing every domain and rule
evaluated across all sub-agents in Step 3:

| Domain | Rule | Updated |
|---|---|---|
| [domain] | [rule name/label] | ✅ or ❌ |

- One row per rule reported back in Step 3, grouped by domain.
- ✅ if that rule produced an edit, ❌ if evaluated but didn't.
- Don't include a domain that had no rules evaluated (i.e. it never
  applied to the diff in Step 2).
- No counts, no diff stats — the flag alone.
