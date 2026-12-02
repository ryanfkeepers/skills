# error-contract

Lens-neutral rules, read by both the lens-run agent and the PR reviewer.

**Question:** Is the error surface this change exposes right for the code that calls it?

## Where to look

The live graph snapshot, for callers, existing sentinels, and package direction.

## Look for

- a new sentinel that no caller branches on
- a caller that needs to tell failures apart but can't
- a new sentinel that duplicates one already in the repo
- wrapping that breaks the `errors.Is`/`As` chain; dependency errors leaking through a seam; wrong export visibility
- **cross-package rules**: downstream sentinels (from packages this one depends on) may only be *identified* with `errors.Is`/`As`, never attached to errors this package creates or annotates (no `%w` of `dep.ErrX`, no `errors.Join(err, dep.ErrX)`). Sibling and upstream sentinels may not be used at all, unless the package's explicit purpose is declaring common sentinels.

## Evidence

Name the caller or the sentinel (with `file:line`) and the import direction involved.

## Out of scope

Judge whether failures are handled (that's the failure-modes lens).
