# correctness

Lens-neutral rules, read by both the lens-run agent and the PR reviewer.

**Question:** Is the new code wrong on its own terms?

## Look for

- logic errors; boundary and off-by-one mistakes
- nil or zero-value handling
- inverted or incomplete conditions; the wrong variable
- dead branches; results computed and never used

## Evidence

Name the input or state that triggers the bug and the wrong result it produces.

## Out of scope

Comment on style, conventions, performance, or anything outside the change.
