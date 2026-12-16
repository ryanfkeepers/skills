---
name: split-rev
description: >-
  Split a single jj revision into multiple smaller revisions for incremental
  human review. Interviews the user to agree on a split plan before touching
  any code. Use when a change is too large to review in one pass, the user
  wants to break a revision into logical review units, or when asked to
  split, slice, or decompose a commit or revision.
user-invocable: false
---

# split-rev

Split one jj revision into multiple independently-reviewable revisions.

**Hard rule:** in `manual` mode, don't split anything until user has
explicitly approved the plan.

## Inputs

- **mode**: `manual` (default) or `auto`. `auto` skips the interview
  (Step 3) and the execute approval (Step 4) and has no approval gate: the
  caller (e.g. the lens pipeline) already authorized the split.
- **plan** (optional): a JSON file with the plan to execute instead of
  proposing one, as `{"splits": [{"title": "...", "files": ["path", ...],
  "hunks": {"path": "<which hunks, in words>"}}]}`, earliest first. With a
  plan, skip Step 2 too. With no plan, `auto` proposes one (Step 2) and
  executes it.
- **no-desc** (flag): skip Step 6b entirely. The caller describes the
  revisions itself.

## Step 1 — Analyze

```
jj diff -r @ --no-pager
jj show @ --no-pager
```

Group files into logical categories (data model, interfaces,
implementations, tests, generated code, config, docs). Count LOC per file.

## Step 2 — Propose splits

Propose splits in dependency order (first in plan = earliest in the
stack). Each split must:

- Contain **one logical concern**
- Be **independently green**: lint passes without relying on any later
  split
- Target **≤ 500 LOC** (far fewer is better)
- Keep unit tests with the code they test — never separate them

If revision is already small or a single logical unit, say so and
recommend against splitting.

Note which files need hunk-level splits, so user knows what to expect.

Format each proposed split as:

> **Split N — \<one-line description\>**
> Files: `foo.go`, `foo_test.go` · ~NN lines

## Step 3 — Interview (manual mode only)

Ask: "Does this plan work, or would you like to adjust it?"

Revise until user explicitly agrees. Don't start splitting.

## Step 4 — Get explicit approval (manual mode only)

Ask:

> "Ready to execute? I'll clone the current revision for safety, then
> split according to the plan."

Don't proceed until user says yes.

## Step 5 — Safety clone

```
jj duplicate -r @
```

Record change ID of the duplicate and change ID of `@-` (parent of the
revision being split). Both needed for the final completeness check.

**Safety clone is permanently read-only.** Ground truth for the original
diff, source for restoring remainder changes during extraction. Never
edit or abandon it.

## Step 6 — Execute (repeat per split in plan order)

Every split executes the same way — sculpt the working copy to contain
exactly this split's changes, commit it, then restore the remainder from
the safety clone. No shortcut tool — always a surgical, deliberate
operation.

### 6a. Extract

1. Confirm `@` is the revision being split: `jj show @ --no-pager`
2. Record `@`'s change ID — remainder target after extraction.
3. Remove changes belonging to a **later** split:
   - **Whole-file boundary:** `jj restore --from @- -- <later-files>`
   - **Hunk-level boundary:** manually edit the file to contain only
     this split's hunks; revert later hunks to parent state by hand
4. Confirm only this split's changes remain: `jj diff --no-pager`
5. Commit the extracted split, open an empty remainder:
   ```
   jj new
   ```
   `@-` = extracted split; `@` = empty.
6. Restore the removed changes from the safety clone:
   ```
   jj restore --from <duplicate-change-id> -- <all-removed-files>
   ```
   `@` now holds exactly the next round's changes.

After extraction: `@-` = this split, `@` = remainder. Record `@`'s
change ID before leaving.

### 6b. Describe (skipped with `no-desc`)

```
jj edit @-
```

If the revision already has a description, keep it and move on.
Otherwise dispatch the `keepers:describe-revision` agent, with the change's goal (ask
the user if unknown) and `apply` in its prompt, to write and apply the
commit description.

### 6c. Verify

Invoke `lint-fix`. Split must pass lint before proceeding. Fix all
failures first. No split may depend on a later split to reach a green
state.

### 6d. Continue

```
jj edit <remainder-change-id>
```

Repeat until the final split. Last `@` = final chunk — describe it and
invoke `lint-fix` for it too.

## Step 7 — Completeness check

After all splits are described and verified, confirm no changes were
lost. Resolve all discrepancies by editing the stack, never the clone.

Diff the full span of the new stack against its base:

```
jj diff --from <original-parent-change-id> --to @ --no-pager
```

Diff the safety clone against its base:

```
jj diff -r <duplicate-change-id> --no-pager
```

The two diffs must be identical — every file and hunk present in the
clone diff must appear in the stack diff, and vice versa.

If they differ:
1. Identify which file(s)/hunk(s) are missing or wrong in the stack.
2. `jj edit` the appropriate split, apply the missing changes there.
3. Re-run both diffs, repeat until they match.
4. Re-run `lint-fix` on any split touched.

Don't declare the split complete until the diffs match exactly.

## Recovery

```
jj abandon <bad-changes>
jj restore --from <duplicate-change-id> --to @
```

Or edit the duplicate directly and re-split from there.
