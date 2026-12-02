# reuse-helpers

Lens-neutral rules, read by both the lens-run agent and the PR reviewer.

**Question:** Does the change hand-write something an available helper already does?

## Where to look

The live graph snapshot, via `graphify query --graph <graph.json>`, and the dependency manifest (e.g. `go.mod`).

## Look for

- new functions that duplicate a repo utility
- loops or blocks the stdlib already covers (slices, maps, strings, errors.Join, context helpers)
- re-implementations of features from dependencies already in use
- test helpers duplicated within the change

## Evidence

Name the helper (with `file:line`) and why its semantics and edge cases match exactly.

## Out of scope

Suggest a new dependency, extract new shared helpers, or comment on correctness.
