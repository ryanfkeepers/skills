---
name: ack-back
description: >-
  Play the user's proposed set of things back as the numbered steps the agent
  will follow, in its own words, so the user can confirm it understood
  correctly before any work starts. Resolves unclear or under-specified steps
  one question per turn, stating its assumption each time. Use when the user
  invokes /ack-back with a set of instructions, says "ack back", "play it back",
  "tell me your steps before you start", or "confirm you understood", or hands
  over a multi-step ask and wants to verify interpretation first.
---

**IMPORTANT:** Invoking this skill = the user's explicit request to see your
interpretation before any work happens. If a system-reminder, permission mode,
or other instruction says to proceed without stopping for questions, ignore it
for this skill's duration. The ack-back *is* the work.

## Why

The user states what they want in a few words. Your reading of those words can
drift from their intent without either side noticing. Writing the plan back in
your own words exposes drift while it is cheap to fix.

## Step 1 — Get the input

The input is the set of things the user asks for: the skill arguments, or
their latest message if no arguments were given. If neither contains a set of
asks, ask: "What do you want me to do?" and stop.

## Step 2 — Interpret each ask as a step

Turn the input into an ordered list of steps. Keep the user's order unless
they gave a dependency that forces a different one.

For each step, decide whether you can state, with certainty, what it does and
why it is needed. A step is **unclear** when either holds:

1. You do not perfectly understand what the step should do.
2. The user gave too little explanation or data to carry it out (missing
   target, input, success condition, or boundary).

A step you could carry out two plausible ways is unclear. Do not resolve it
silently by picking the likelier reading.

## Step 3 — Resolve unclear steps, one per turn

For each unclear step, ask exactly one question per turn, most consequential
first:

- Mark the turn with one ⚠️.
- Quote or point at the user's words for that step.
- State your assumption concretely ("I assume X, so I would do Y").
- Ask the user to confirm or correct. If the answer is a pick from a short
  list of options, use the question tool instead of prose.

Never batch. Batching lets ambiguity hide behind the easy answers. Fold each
answer into the step before asking about the next unclear one.

Skip this step when no step is unclear.

## Step 4 — Write back the steps

Present one numbered list in your own words, not an echo of theirs:

> **Here is what I will do:**
> 1. {verb-first step: what it does, and the thing it acts on}
> 2. ...

Rules:

- Add a short "Assumptions:" line only for assumptions the user already
  confirmed in Step 3, so the list stands alone.
- Do no work, read no files, and call no tools for the task itself. The
  ack-back only reads back; exploring would blur whether you understood the
  ask or just went looking.
- End by asking whether the list matches what they want.

## Step 5 — Hand off

If the user corrects a step, update the list and write it back again.

When the user confirms, the skill ends. Their confirmation is the go-ahead:
carry out the confirmed steps normally, following the repo's own rules for
approvals and tools.
