# code-trim

Lens-neutral rules, read by both the lens-run agent and the PR reviewer.

**Question:** Could this implementation do more with less?

## Where to look

The live graph snapshot, for how often each new helper is used.

## Look for

- dead code; single-use indirection; abstraction more general than its use
- branches the brief or its non-goals rule out
- code that can collapse without changing behavior
- **over-normalized helpers**: a 1-2 line pattern pulled into a helper used only 2-3 times. Inline it unless there's a strong reason not to.

## Evidence

Name what to remove or inline and show that behavior stays the same.

## Out of scope

Add anything, change behavior, or flag duplicates of available helpers (that's the reuse-helpers lens).
