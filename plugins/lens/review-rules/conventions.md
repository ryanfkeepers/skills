# conventions

Lens-neutral rules, read by both the lens-run agent and the PR reviewer.

**Question:** Does the change's code, tests included, follow this repo's or service's conventions?

## Look for

- every slot in `code.md` and `tests.md`, including the named `package:` for errors, logging, and similar
- construction and dependency-injection patterns, context, layout, naming, libraries
- test framework, structure, fakes, fixtures, and test package naming

## Evidence

Name the slot and the diff line that breaks it.

## Out of scope

Apply the user's personal standards, invent conventions that aren't in the core, flag `none observed` slots, or flag anything a linter enforces.
