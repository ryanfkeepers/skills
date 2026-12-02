# blast-radius

Lens-neutral rules, read by both the lens-run agent and the PR reviewer.

**Question:** Does this change cause problematic side effects in code that interacts with it?

## Where to look

The live graph snapshot, queried with `graphify affected "<symbol>" --graph <graph.json>`, for callers, implementers, importers, and readers or writers of the same state, config, or persisted data. Then focused reads of those sites.

## Look for

- changed contracts: existing callers now getting different results, errors, nil handling, ordering, or timing
- shared state: globals, caches, config, or environment changed under existing readers
- persisted and wire formats: schema, serialization, or API changes that break existing data or clients, or rule out a rollback
- implementers: interface changes that break, or quietly change the meaning of, existing implementations or mocks
- resource behavior: new locks, connections, goroutines, or I/O on paths existing callers rely on

## Evidence

Give the affected site's `file:line`, what it expected before, and what it gets now.

## Out of scope

Flag code that doesn't interact with the change, judge the change's own correctness, or flag cost alone.
