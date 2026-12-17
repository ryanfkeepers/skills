---
name: make-human-ticket
description: Draft or rewrite a Jira ticket description in the user's human-first pattern -- a plain-words What and Why, a functional Requirements table (id, name, condition, outcome), and, only when the user asks for it, an "Agent Dump Section" with prose Background, tabular Scope and bulleted Non-Goals -- and create the ticket with team, story points, epic, labels and issue links through a bundled script. Use when the user invokes /make-human-ticket, asks to write, rewrite, restructure or tighten a ticket or story description, asks to create a ticket in the DP project, wants a ticket "in my format" or "in the human pattern", or hands over a ticket key or URL to rework, even if they never name the pattern. Drafts only; creates or edits a Jira issue solely when the user says to.
model: haiku
---

# make-human-ticket

Produce a ticket description a human skims in ten seconds: what, why,
testable requirements. The Agent Dump Section (the detail an implementing
agent needs) is never added on the skill's own judgment. Include it only
when the user specifically asks for it, in the request or in a later
revision. The pattern, section rules and a worked example are in
[TEMPLATE.md](TEMPLATE.md). Read it before drafting; the rules there are
the standard, so do not work from memory.

Default output is a draft shown to the user. Nothing is written to Jira
unless the user explicitly asks (Step 5).

## Step 1 -- Identify the source

- **Ticket key or URL:** read it with the Atlassian MCP `getJiraIssue`
  (`responseContentFormat: markdown`) with summary, description, status,
  issuetype, labels, parent, issuelinks and comment. Read the comments:
  later ones often revise the scope, and the description may not reflect
  them. Note the status of linked issues; a canceled or finished link
  changes what a reference means.
- **Conversation or pasted text:** use it as the source.
- **Ambiguous:** pick the most probable reading, state the assumption in
  one line, and proceed. Do not ask.

Two Atlassian MCP servers can be connected, and the grant is per server.
When a call fails with "isn't explicitly granted", call
`getAccessibleAtlassianResources` on the other server and use the one
that lists the site with Jira scopes.

While reading, collect the **linked work items**: tickets the source says
block this one, are blocked by it, or relate to it. Reading an existing
ticket's `issuelinks` entry for a Blocks link, `inwardIssue: X` means this
ticket is blocked by X, and `outwardIssue: X` means this ticket blocks X.
Any other link type (clones, splits) is reported in Step 4, not linked.

## Step 2 -- Sort the source

Before writing, sort what the source says into: goal, reason, observable
behaviors (a condition and its outcome), current-state facts, decisions
and where they are recorded, constraints, preconditions, exclusions,
references. Use only what the source states. A gap stays a gap; it is
reported in Step 4, never filled with a guess. This keeps the ticket
trustworthy: a reader cannot tell an invented detail from a sourced one.

## Step 3 -- Draft from the template

Follow TEMPLATE.md section by section. Draft What, Why and Requirements
only. Add the Agent Dump Section solely when the user asked for it; when
they did not, source material that would have gone in it (background,
constraints, preconditions, exclusions) stays out of the ticket and is
listed in Step 4 so the user can ask for the dump. The rules most often
broken:

- What and Why are two sentences or fewer, in plain words. They are the
  part a human reads, so identifiers and permission strings belong lower
  down.
- Requirements are functional only. Performance, test coverage and reuse
  rules go in Scope as Constraint or Verification rows, because a
  requirement must be observable by running the system.
- If the dump is requested: Background is prose. Leave out status that goes stale (who is working
  on it, whether a PR is open) and link long rationale instead of copying
  it.
- If the dump is requested: Scope is a table. Every requirement id appears in it, and every
  behavior row cites its ids.
- Linked tickets stay out of the description. They are Jira links,
  attached in Step 5, so the relationship is queryable and cannot drift.

## Step 4 -- Present

Show the whole draft in one fenced `markdown` block so it copies cleanly.
Follow it with:

- **Metadata** as it will be sent: summary, team, story points, priority,
  labels, epic, assignee (me or unassigned; unresolved until the user
  answers), whether the Agent Dump Section is included (only when
  requested) and where it goes (description or comment), and each link as "blocks DP-1", "blocked by DP-2" or
  "relates to DP-3". Mark anything still unknown (story points, epic).
- **Judgment calls and gaps**, a short list:
  - what the draft infers rather than takes from the source (Non-Goals
    especially, when the dump is requested)
  - source detail left out because the dump was not requested, and an
    offer to add it
  - what the source leaves unstated and how the draft words it
  - signs the source is stale or contradictory (a comment that revises
    the description, a canceled linked issue)
  - links not attached because the script cannot express their type
  - content dropped from the source and why

State facts only. Stop there.

## Step 5 -- Write to Jira (only when asked)

Skip this step unless the user explicitly says to create or update.

**`mode: auto`** (e.g. the lens pipeline): the caller has already been
told to create the ticket and supplies the metadata (story points, epic,
and optionally labels and links). Apply the defaults for everything else,
skip "Confirm, then run" (step 3 below), and run the script directly.
Still never guess story points, an epic or the assignee (`me` or
`null`): if the caller didn't supply them, stop and say what's missing. There is no user to verify labels in
this mode, so send only the labels the caller supplied.

**Update an existing ticket:** `editJiraIssue` with the new description
and `contentFormat: markdown`. Leave summary, labels, status, links and
every other field alone unless the user names them. The script below only
creates. If the ticket keeps its Agent Dump Section in a comment, the edit
reaches the description only. No tool here edits an existing comment, so
say the comment is unchanged and offer to post the revised dump as a new
comment with `addCommentToJiraIssue`.

**Create a ticket:** `scripts/create_ticket.py` in this skill's directory
(resolve it from the base directory shown when the skill loaded) creates
the ticket and attaches the links in one run. Feed it only a spec file.

1. **Settle the metadata.** Ask for what is missing, as questions in one
   AskUserQuestion call (points, epic, assignee, labels):
   - *Story points*: the user states them. Never guess.
   - *Epic*: use the source's parent if it has one or the user named one.
     Otherwise ask whether the ticket has an epic parent. Send `null` only
     after the user says there is none.
   - *Assignee*: always ask, on every ticket, whether it is assigned to
     the user or left unassigned. Never assume either, and do not carry
     an earlier answer over to a new ticket. The spec takes `"me"` or
     `null`; the script resolves `"me"` to the credentialed Jira user.
   - Defaults, applied unless the user says otherwise: team "UE - Data
     Pipelines", priority Medium, project DP, type Story.
   - *Labels*: the standard set is `earn` (EARN work), `clues`, `tech-debt`
     (cleanup, refactor), `ops` (operational or on-call work), `blocked`,
     `bug` and `performance`.
     If the user did not name labels, propose the ones the source supports
     and ask them to verify before running; do not send labels unconfirmed.
     If the user names a label outside the set, send it as `extra_labels`
     for this ticket only. Never put it in `labels`, which the script
     restricts to the standard set, and never invent an extra label the
     user did not name.
   - *Agent dump*: the body has no Agent Dump Section unless the user
     asked for it. When it is requested, the whole body goes in the
     description unless the user asks for the dump in a comment. Tools
     that read only the description, such as the automated reviewer, do
     not see a comment, so state that when the user chooses it.
2. **Write two files** to a scratch directory: the description as
   markdown, and the spec as JSON.

   ```json
   {
     "summary": "Short ticket title",
     "description_file": "/path/to/body.md",
     "points": 3,
     "epic": "DP-3013",
     "assignee": "me",
     "labels": ["earn"],
     "extra_labels": [],
     "links": [
       {"type": "blocked-by", "key": "DP-2321"},
       {"type": "relates", "key": "DP-2930"}
     ]
   }
   ```

   `links[].type` is `blocks` (this ticket blocks the key), `blocked-by`,
   or `relates`. Add every linked work item known from Step 1 and the
   conversation. Optional keys `priority`, `team`, `project` and `type`
   override the defaults. Add `"agent_dump": "comment"` to post everything
   from `# Agent Dump Section` down as a comment on the new ticket, and
   keep the rest of the body in the description. Keep the body in one
   file; the script does the split.
3. **Confirm, then run.** Approval is three separate questions, asked
   together in one AskUserQuestion call: *approve what*, *approve why* and
   *approve requirements*. A question dialog can hide the chat above it,
   so each question's text carries the content being approved:
   - *Approve what*: the ticket summary and the What section verbatim.
   - *Approve why*: the Why section verbatim.
   - *Approve requirements*: every requirement as `R<n> name: condition
     -> outcome`, one per line. Do not shorten them; the user is
     approving the exact wording.

   Each offers approve or revise. Also state the final metadata and links
   (team, points, epic, assignee, labels, priority, agent dump inclusion and placement, links) in
   the chat before the call. Run only after all three are approved. A
   revise answer means edit that section, re-ask only the revised
   question, and rewrite the body file. Then run `python3 <skill
   dir>/scripts/create_ticket.py <spec.json>`. `--dry-run` prints the
   requests without credentials or network, for checking a spec.
4. **Report the result.** Give the new key and URL from the output. Exit
   code 3 means the ticket was created but the comment or a link failed;
   name what failed and do not rerun the spec, which would create a second
   ticket. For a failed comment, retry it alone with `python3 <skill
   dir>/scripts/create_ticket.py <body.md> --comment-only <KEY>`, which
   posts the Agent Dump half of the same body file.
   Exit code 1 prints every spec or credential problem; fix them and
   rerun. Exit code 2 means Jira refused the ticket; show its message.

The script reads credentials from `JIRA_EMAIL` and `JIRA_API_TOKEN`, or
from the jira-cli config and keychain item. When neither is present it
says so and stops. Tell the user what to set; do not fall back to creating
the ticket through the MCP, which would skip the team, points and links.

The script's tests run offline: `python3 -m unittest discover -s
<skill dir>/scripts`.
