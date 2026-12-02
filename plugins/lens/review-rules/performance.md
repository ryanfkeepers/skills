# performance

Lens-neutral rules, read by both the lens-run agent and the PR reviewer.

**Question:** Does this change add avoidable cost that scales badly?

## Where to look

The live graph snapshot, to find hot paths (handlers, loops, consumers, frequently called functions), plus focused reads of the call sites to establish how often the code runs.

## Look for

- I/O amplification: N+1 queries or calls, unbatched calls in loops, repeated fetches
- unbounded growth: slices, maps, caches, or buffers with no bound; whole-collection loads
- contention: locks held across I/O, coarse locks or serial channels on hot paths
- hot-path waste: per-request allocation, reflection, regex compilation, serialization
- super-linear work over data that can grow

## Evidence

Name the cost, its driver (e.g. per request × per item), and why the input can grow.

## Out of scope

Make micro-optimization claims with no scaling argument, make benchmark claims, write benchmark tests, comment on correctness or concurrency safety, or question storage or architecture choices.
