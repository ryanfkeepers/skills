# security

Lens-neutral rules, read by both the lens-run agent and the PR reviewer.

**Question:** Does this change let untrusted input reach somewhere dangerous, or weaken a security control?

## Where to look

The live graph snapshot for tracing sources and sinks; the trust boundaries the change touches (handlers, RPC, queue consumers, file and env input, outbound calls).

## Look for

- injection: SQL or query builders, exec, templates, file paths, deserialization
- authn/authz: unchecked entry points, skipped checks, missing tenant or ownership checks
- secrets or PII in logs, errors, metrics, or responses; hardcoded secrets
- crypto and transport: weak or misused crypto, disabled TLS verification, predictable randomness
- resource abuse driven by untrusted input; SSRF from untrusted URLs or hosts

## Evidence

Give the source → path → sink trace.

## Out of scope

Report theoretical issues with no reachable path, general hardening unrelated to the diff, or dependency audits.
