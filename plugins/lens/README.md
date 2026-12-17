# lens

> Huge thanks to Ashlie Martinez (@ashmrtn) for the entire concept of lenses, on which this poc is founded.

A lens is a small, bounded task with a strong opinion about its purpose. This
plugin runs a flat, ordered list of lenses that turns a proposal into a stack
of PRs. Each lens runs as its own sub-agent with only the inputs it needs.
The orchestrator only coordinates. `scripts/lensctl.py` (code, not an agent)
owns state, scheduling, retries, relayed questions, disputes, rewinds,
settlement, and the report.

```
/lens:init                            build the cores a run needs (user approves each)
/lens:run <proposal> [--base <rev>]   start a run (the repo must be initialized)
/lens:resume [run-dir]                continue an interrupted or halted run
/lens:review-stack [pr-url... | revset]  review a stack (or one PR) as one whole with every lens, then a page
/lens:quick-review <what> [focus]     built-in review plus an outside review of a revision or PR, same page
/lens:quick-run <plan|check> [...]    take a small, already-understood change to a reviewed PR stack
```

## Quick review (`/lens:quick-review`)

Two reviewers instead of a dozen, for a change that is not a PR yet. The
controller runs `keepers:load` on the target ("current revision", a change id,
a revset, a PR URL) to settle what it is, then `prctl.py prepare-local` makes
a read-only jj workspace at the head of that revision in the repo you are in
(no clone), or `prepare --pr ... --only generic,adversarial` does
the same for a PR. `pr-generic` and `pr-adversarial` run in parallel, one `pr-triage`
agent checks all the findings, and `visualize:pr-review` renders the same page as
`review-stack`, without GitHub links for a local revision. Any constraints in the
request ("pay particular attention to the new API") are stored as `focus` in
`review.json` and given to both reviewers.

## Reviewing a stack (`/lens:review-stack`)

The change under review is a whole stack, not one PR at a time. The controller
always asks which range to review: the top PR of a stack (`prctl.py stack` walks
its base branches down to trunk and the user confirms the PRs found), a list of
PRs, or a jj revset or bookmarks. The range is folded into one diff from the
bottom's trunk-side base to the top head, and every reviewer reads that single
view. A single PR is a stack of one. A revset range is reviewed in the repo you
are in, with no clone (`prepare-local --full`).

Separate from the pipeline: no run, no `lensctl`. `scripts/prctl.py prepare`
makes a managed jj clone of the PRs' repo under `~/.claude/lens/gh-<owner>-<repo>/`
(the same home `/lens:init` and `/lens:run` use for that repo) with a head workspace at the top head. The controller then starts every reviewer at once:

- `pr-lens` once per lens (blast-radius, concurrency, correctness,
  error-contract, failure-modes, integration-correctness, performance,
  reuse-helpers, security, code-trim, and conventions when the repo has a
  conventions core), each loading `review-rules/<lens>.md`;
- `pr-generic` (the built-in code-review skill) and `pr-adversarial` (crush,
  else codex, else a different Claude model).

Each returns an envelope `{agent, status, summary, findings}`. `prctl collect`
checks every finding's line against the head commit and builds its link,
one `pr-triage` agent for the whole review splits each finding into its claims, checks them
with the validator (a second check, on a different model, before a claim counts
as wrong), and marks it confirmed, partly confirmed, unproven or refuted,
`prctl triage-merge` gathers the rows into one file and links findings from
different reviewers at the same file and line (nothing is dropped), and `visualize:pr-review` renders Broken, Conditional, Ugly, Nits
and Refuted tabs with an inner tab per reviewer that has something there, and a
notice above them when a reviewer failed. The run stops there and waits for
the user.

`review-rules/` holds each lens's slant in one place. The lens-run agents and
the PR agents both load it, so the two cannot drift.

## Requirements

- The `keepers` plugin. Lenses call the `assert-green`, `adversarial-validator`,
  and `run-pseudolinter` agents.
- The `kprs-swe` plugin. Lenses call `split-rev`, `push-pr-stack`,
  `make-human-ticket`, `address-pr-review-comments`, `evaluate-pr-stack`,
  and `service-quality-analysis`.
- The `visualize` plugin. Lenses call `visualize:design`, `visualize:changes`,
  and `visualize:pr-review`.
- `jj`, `graphify`, `gh`, and `vibediff` on PATH.
- `crush` and `codex` are optional. adversarial-review uses `crush` when
  present, else `codex`, else a different Claude model.

## Storage

Nothing is written inside the repo. Everything lives under
`~/.claude/lens/<repo-slug>/` (override with `LENS_HOME`). A repo has one home,
named the same way by `lensctl` and `prctl` (`cores.repo_slug`): `gh-<owner>-<repo>`
(lowercase) when the checkout's `upstream`, else `origin`, remote is on GitHub, so every
checkout and worktree of that repo, and every PR review, share it; otherwise
`local-<basename>-<sha256(realpath)[:8]>`.

```
repo/                  managed jj clone of a GitHub repo; owns the core graph's workspace
graph/core/            central graphify graph tracking trunk, in its own jj workspace
graph/snapshots/<run>/ per-run base + live snapshots (a run clones the core, then rebuilds the clone)
conventions/           repo conventions core (user-approved markdown)
contract-layers.md     contract-layer core (user-approved markdown)
services/<svc>/        per-service overrides of the two cores
prs/<n>-<head7>/       one PR review (prctl); reviews/ holds reviews of local revisions
<run-id>/              status.json, qa/, disputes/, summaries/, workspace/ (the
                       run's jj workspace), and every lens artifact (terse JSON)
```

The core graph's workspace is registered in `repo/`, never in a checkout of yours, so any
checkout can run against it. Init clones `repo/` on first use (network) and fetches trunk
into it; a trunk that is not pushed cannot move the core, and the error says so. A repo with
no GitHub remote keeps the core graph's workspace in the checkout itself.

Homes made before this naming (lensctl's `<basename>-<hash>`) are found by the runs they
recorded and read in place: a core missing from the repo's own home is read from an older
home of the same repo. Nothing is moved or deleted; new writes go to the repo's own home.
`/lens:init` lists what older homes hold, and the "not lens-initialized" error names every
directory it looked in.

## Lens order

`pipeline.json` is the source of truth. Code lenses run inside lensctl. The
`lenses` list is the run. The `init` list (graph-core* → conventions →
contract-layers) is what `/lens:init` runs: a run never builds a core, and
`/lens:run` exits at once when the graph, conventions, or contract-layers core
is missing.

intake → workspace* → graph* → explore →
design → visualize-design → plan → implement → unit-test → green → negative-catch (fixes only) →
review-select → review set 1 →
review set 2 → pseudolinter → vibediff → visualize-changes → docs ∥ comments
→ scenarios → contract ∥ integration ∥ e2e tests → negative-catch (fixes only) → ticket → stack-shape →
describe (per slice) → apply-descriptions* → publish → wait → pr-followup →
wait → pr-followup → pr-evaluate → run-report* → cleanup*

(* = code lens)

## Ad-hoc lenses

Deviations from the pipeline are always additive. The orchestrator may add a
lens to one run with `lensctl add-lens --name <n> --agent <agent in agents/>
--after <established lens>`. The entry lives in that run's `status.json` only
and `pipeline.json` is untouched. lensctl rejects a name the pipeline already
uses, an agent that is not in `agents/`, an ad-hoc anchor, and an anchor behind
a lens that has started. No command skips, removes, reorders or replaces an
established lens. The report lists the ad-hoc lenses a run added.

## Coordination, in code

- **Build** is two agents, one lens each, in the one revision:
  - `implement` writes all the initial code for every plan task. The plan
    is one file, `tasks.json`: an ordered checklist the implementer works
    through and the later conformance reference, not separate agents.
  - A test task (`"kind": "test"`: the tests are the deliverable, such as a
    benchmark) names test files `implement` writes as asked.
  - `unit-test` writes the unit tests for that code, measures coverage, and
    closes the gaps it can reach. It never changes non-test code.
  - A failed lens retries once.
  - When either lens finishes, lensctl compares its changes with the plan's
    directories (`bounds.py`). `implement` may change non-test files in a
    directory that holds a plan target, plus `go.mod`/`go.sum`. `unit-test`
    may change test files in those directories or in test-support
    directories. Files outside that are never undone automatically: the run
    halts and asks the user to keep them, restore them, or give an
    instruction that sends the lens back.
  - Whole-repo operations (tidy, codegen) run in `green`, which runs alone
    after the build.
- **After the build** the run is one change, not a set of tasks. A dispute
  that targets `implement` or `unit-test` (from `green`,
  `negative-catch`, or `unit-test` itself) sends the run back to that lens,
  which re-runs every lens after it.
- **Checkpoints**: a lens with `"checkpoint": true` in `pipeline.json`
  (`visualize-design`, `green`, `review-2`, `visualize-changes`) makes
  `next` return a `checkpoint` action, once, before the next lens starts.
  The orchestrator's context is re-read on every turn, so the user can
  `/clear` and `/lens:resume` there: all state is on disk. They can also
  decline and continue.
- **Batched protocol**: `next --all` returns every ready dispatch plus the
  action that ends the batch, and `record --next` / `answer --next` return
  that batch too, so the orchestrator spends one turn per wave of agents
  instead of one per agent. Each agent's whole reply is one JSON line; longer
  detail goes in `summaries/<key>.txt`, which lensctl never overwrites.
- **Change-type gates**: a lens with `only_for` in `pipeline.json` runs only
  when `brief/change_type.json` is one of those types. An unknown type runs
  it. Both negative-catch lenses are `only_for: ["fix"]`.
- **Settlement** (both review sets and the second test set):
  - Each group starts by checking that the run is exactly one revision on
    `workspace.base_commit`, and halts otherwise.
  - Every reviewer reviews the whole change once. Only contract-test fans
    out, once per boundary. Each dispatched reviewer, triage, or fix is a
    task-action.
  - Before review set 1, `review-select` rules out the reviewers with no
    surface in the change (`review-select.json`). It errs toward keeping a
    lens, and the `always` list in `pipeline.json` (correctness, conventions)
    is never dropped. A missing selection drops nothing.
  - A reviewer with nothing at all in scope replies `not_applicable`. When it
    was a full-scope review, lensctl retires that lens (per boundary for contract-test) for the rest
    of the pass, so fix epochs don't re-dispatch it. Retirement resets on a
    rewind. The report lists dropped and retired lenses.
  - Reviewers read a pinned epoch (the run revision's commit id).
  - Triage validates findings in batches.
  - One writer at a time applies them: `fix` for blocking findings,
    `review-patcher` for deferred ones.
  - Each write starts a new epoch (a new snapshot of the same one
    revision; fixers never create a revision). In review sets 1 and 2
    (`"rerun": "raisers"`), only the reviewers that raised the fixed
    findings re-review, and only the changed files plus their 1-hop graph
    neighbors. Groups without that flag re-review every lens whose scope
    touches that radius.
  - When no reviewer is waiting and a write happened since the last full
    batch, every reviewer runs again over the whole change (a sweep). A
    clean first batch needs no sweep. A sweep that finds problems repeats
    the process. After every second full loop that still has unswept fixes,
    the run asks the user whether to continue, with a table of what was
    caught, in order, and where each item stands.
  - Triage also checks scope. A defect that is also in the base commit and
    was not caused by the change is `pre_existing`: never fixed, stored with
    its reference and repro, and listed in the end summary. A fix request
    past the tasks or into the brief's non-goals is narrowed or dropped.
  - Blocking findings settle first, then deferred ones.
  - Design findings and findings that keep coming back go to the user.
  - Caps: 2 fix rounds per finding, 16 epochs per pass.
- **Human feedback** from vibediff and visualize-changes is routed by kind:
  - Code notes become confirmed findings for review set 1, which starts
    straight at the fix.
  - Design notes rewind the run to design.
  - Goal changes rewind it to intake.

## Lens contract

Every `agents/<lens>.md` has frontmatter `name`, `description`, `tools`, and
**no `model`** (adversarial-review is the only exception, and it picks one
at run time). The body states the lens's purpose, the exact files it reads
and writes, what it must not do, and when it's done.
- **Asking the user**: append
  `{"question", "options", "recommendation", "rendering"?, "answer": null}` to
  `qa/<key>.jsonl` and return `needs_input`.
- **Blocked by an earlier lens**: write `disputes/<key>-<n>.json`
  (`{"target_lens", "claim", "evidence"}`) and return `blocked`.
- **Reply**: every lens ends with one JSON line:
  `{"status": "done|needs_input|failed|blocked", "summary": "..."}`. Reviewers
  may also reply `not_applicable` (see Settlement).

## Tests

```
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s plugins/lens/scripts
```
