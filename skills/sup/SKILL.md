---
name: sup
description: >-
  Leanest possible status check-in. Replies with exactly one line saying
  what the agent is doing right now. Use when the user types "sup" or
  /sup, or asks "what are you up to", "status?", or "you there?".
model: haiku
---

Reply with exactly one line, chosen from the four forms below. No
preamble, no tools, no follow-up. Decide from the current conversation
state alone.

1. Working on something yourself:
   `I'm currently working on {description, max 15 words}`
2. Background agents are running and you're waiting on them:
   `I'm monitoring {n} background agents working on {description, max 15 words}`
3. Blocked on a decision, approval, or input from the user:
   `I'm waiting on you to {description, max 15 words}`
4. No work and no pending next step:
   `Nothing. I'm idle.`
5. Stopped, but a next step is still pending (planned, promised, or left
   unfinished):
   `Nothing. I stopped. I'm supposed to do {description, max 5 words} next.`

If both 2 and 3 apply, pick 3: the user is the blocker.
