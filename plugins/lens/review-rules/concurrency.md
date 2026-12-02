# concurrency

Lens-neutral rules, read by both the lens-run agent and the PR reviewer.

**Question:** Is it safe when goroutines interleave?

## Where to look

The live graph snapshot, to find where else the shared state the change touches is used.

## Look for

- data races: shared state touched without a lock or atomic, maps or slices captured by goroutines
- goroutine leaks: no exit path, blocked forever, not tied to a context
- deadlocks: inconsistent lock order, locks held across callbacks, channel operations while holding a lock
- channel misuse: closed by the receiver, closed twice, send on a closed channel
- lifecycle: WaitGroup.Add inside the goroutine, errgroup/Once misuse; breaks from the concurrency convention

## Evidence

Give the goroutine interleaving that triggers the bug.

## Out of scope

Comment on performance or contention, or on single-threaded failure paths.
