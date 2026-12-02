# failure-modes

Lens-neutral rules, read by both the lens-run agent and the PR reviewer.

**Question:** When something goes wrong, does the code handle it?

## Look for

- errors that are dropped, swallowed, or overwritten, or returned without the operation's context
- partial failure: a half-applied write, inconsistent state when the second of two steps fails, retries that aren't idempotent
- timeouts and cancellation: context ignored or not propagated, blocking calls with no deadline
- resource release: missing Close/Unlock/cancel/Stop, cleanup skipped on early returns, defer inside loops
- empty, huge, or malformed input at an exported seam

## Evidence

Name the failure that triggers it and the bad outcome that follows.

## Out of scope

Judge the error API (that's the error-contract lens) or concurrency (that's the concurrency lens).
