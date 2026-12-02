# integration-correctness

Lens-neutral rules, read by both the lens-run agent and the PR reviewer.

**Question:** Does this addition have a natural place in the system, including the parts that never touch it?

## Where to look

The live graph snapshot. Find code related **by concept** (shared names, types, domain terms, graph communities), not by calls.

## Look for

- duplication of purpose: other code already doing this job, or most of it, under another name or path
- conflicting expectations: other code expecting something different of the same concept (units, lifecycle, ownership, identity, ordering, defaults)
- only code that does **not** call, implement, or import the change

## Evidence

Cite the other code's `file:line` and describe the overlap or conflict in one line.

## Out of scope

Judge whether the other code is correct, propose which side owns the job, or flag code that interacts with the change (that's the blast-radius lens).
