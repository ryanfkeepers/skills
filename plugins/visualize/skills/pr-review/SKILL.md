---
name: pr-review
description: >-
  Build a tabbed HTML page of an automated review of a pull request, for the
  human who has to review that PR themselves: five tabs (Broken, Conditional,
  Ugly, Nits, Refuted) with an inner tab per reviewer that found something, each
  finding as a card with the diff around it, the problem, a suggestion, a
  verdict, and a link to the line on GitHub. It renders the spec that
  review-stack's compose step writes; it is never written by hand. Uses the same
  page shell as visualize:changes, visualize:design and visualize:bug (same
  look, settings, links, hotkeys). Publishes a claude.ai Artifact link and
  writes a standalone .html. Use when lens:review-stack reaches its page step, or
  when the user invokes /visualize:pr-review with a compose spec. Not for
  explaining a design (use visualize:changes) and not for explaining a bug
  (use visualize:bug).
user_invocable: true
---

# visualize:pr-review

The reader is an engineer who has been handed a pull request to review and has
the findings of about a dozen automated reviewers in front of them. The page
answers one question: **"What did the reviewers find, and which of it do I
believe?"** It is an aid to that person's own review. They still read the PR;
the page tells them where to look first and how far each claim was checked.

That sets what belongs on the page:
- **Yes:** a notice above the tabs when a reviewer failed, so a missing review
  is not mistaken for a clean pass; the PR's title as a link; every finding with
  its location, the diff rows around it, its explanation, its suggestion, and the
  verdict from the check against the code; reviewers that agreed with each other.
- **No:** anything the reviewers did not say. Don't add findings, merge or drop
  them, re-rank severity, or write commentary. The page shows what compose gives
  it. Refuted findings stay on the page, in the Refuted tab, so the reader
  sees what a reviewer claimed and why it was rejected.

The shell is shared and fixed. `${CLAUDE_SKILL_DIR}/../../shared/viz-shell/`
owns layout, theming, settings, tabs, links and hotkeys. Don't hand-write page
HTML or CSS, and don't hand-write the spec: `review-stack`'s compose step builds
it from the reviewers' results, and hand-edited findings would break the
promise that every card is something a reviewer reported.

## Steps

### 1. Get the spec

The input is the JSON spec written by `prctl compose` (see `lens:review-stack`),
under `/tmp`. If the user invokes this skill directly, ask for that path. Don't
construct one. `${CLAUDE_SKILL_DIR}/references/example-spec.json` shows the
shape.

### 2. Build

`build.py` reads and writes only under `/tmp`:

```
python3 ${CLAUDE_SKILL_DIR}/scripts/build.py --spec <spec.json> --verify
```

Fix the cause of every error and warning in the spec's producer rather than
editing the spec. If Chrome is blocked by the sandbox, rerun with the sandbox
disabled. `--verify` checks rendering and page overflow, not whether the
findings are right.

It writes two files beside the spec:
- `<slug>.html`: standalone document.
- `<slug>.artifact.html`: the same page for the Artifact tool.

### 3. Publish and stop

Publish `<slug>.artifact.html` with the Artifact tool, `icon: "code"` on the
first publish, and a one-sentence `description` naming the PR. Republish the
same file path to keep the URL.

The page keeps each card's discard flag and comment history in the artifact's
`db`, and answers comments with `sample`, so it needs both capabilities declared
once, after the first publish (republishing keeps them):

```
declare_capabilities capabilities={"db":{"rules":[{"path":"discards","read":"view","write":"interact"},{"path":"threads","read":"view","write":"interact"}]},"sample":{}}
```

Contributors and up can discard and comment; Viewers and Commenters see the
flags and the history and get disabled controls. The standalone `.html` has no
`db` or `sample`, so there the discard flag and comments are kept in that
browser's localStorage only and the "Ask agent" button stays hidden.

Then tell the user, in at most four lines:
- the Artifact link;
- the standalone `.html` path;
- the roster in one line: how many reviewers found something, found nothing,
  did not apply, or failed (name the failed ones);
- the counts: broken, conditional, ugly, nits.

Then stop and wait. The page is for the user to read. Don't start fixing, post
comments to the PR, or summarize findings in chat beyond those lines.

## Spec

Top level and tab fields follow
`${CLAUDE_SKILL_DIR}/../../shared/viz-shell/blocks.md`, with these differences:

- **No Overview tab.** The page opens on the first tab. The spec still carries
  `overview` (a `summary` of at most four sentences and exactly one `roster`
  block), and the build checks it, but nothing from it is drawn except a
  notice above the tabs naming any reviewer whose `status` is `failed`.
- **Required:** `title`, `pr`, `overview`, `tabs`.
- **`pr`:** `title`, `url`, `number` required; `title`, `number` and `url` form
  the link under the header. `author`, `base`, `head`, `head_sha`, `files`,
  `additions`, `deletions` are accepted and not drawn.
- **Leave out:** `owners`, `landed`, `areas`, `boundaries`, `diagram`, and a
  tab's `decisions` and `failures`. The build rejects diagrams, decisions and
  failures.
- **Tabs are two layers.** The top layer is always `broken`, `conditional`,
  `ugly`, `nits`, `refuted`, titled with their count (`Broken 0`). A top tab with findings has
  `children`, one per reviewer that has a finding in that category, titled
  with the reviewer's count; a top tab with none has no children, and a
  `findings` block with `empty` text instead. A reviewer with no finding in a
  category gets no inner tab there. `refuted` holds findings whose verdict is
  `refuted` at any severity; the other four hold findings by severity whose
  verdict is not `refuted`. Child keys are reviewer keys, so a reviewer's tab
  is linked as `#<category>--<reviewer>`.
- **Block types:** `roster` (overview only), `findings` (tabs only; optional
  `empty` is the line shown when `findings` is empty).

### roster

`{ "type": "roster", "agents": [ {key, title, status, summary, counts} ] }`.
One entry per reviewer, all of them. `status` is `done`, `failed` or
`not_applicable`; `counts` is `{broken, conditional, ugly, nit}`. It is checked, not
drawn: its only effect on the page is the failed-reviewer notice.

### findings

`{ "type": "findings", "findings": [ ... ], "empty": "Nothing broken." }`. Each finding
is its own card, with 32px between cards, in the order given. A card shows the
why heading with the pills (severity, `test`, `comment`) inline at its end, then
the file and line link, then the diff rows, then the finding's `explanation`
(open), then four collapsible blocks, all collapsed, in this order: Suggestion,
Details, Evidence and Check (its verdict and cause badges stay in the summary
line). The blocks line up with the explanation's text. A finding has `id`, `source`, `sourcefile`,
`line`, `explanation`, `severity` (`broken`, `conditional`, `ugly` or `nit`, set by
triage, never by the reviewer) and these optional fields: `details`, `lineEnd`,
`side` (`new` or `old`), `suggestion`, `evidence`, `link`, `location`
(`verified`, `adjusted`, `unverified`), `verdict` (`confirmed`, `partly`,
`unproven`, `refuted`; `partly` means part of the finding held and part did
not, and shows as "partly confirmed" under its severity tab), `reason`, `cause`, `why`, `agent`, `hunk` and `also_found_by` (a list of
`{key, title, id}`).

- `hunk` is the code the finding is shown against: `{in_diff, header, rows}`,
  each row `{kind, old, new, text, target}` with `kind` `add`, `del` or `ctx`.
  The card shows the rows above the explanation as a GitHub review does: the file
  and line link, the `@@` header, old and new line numbers, a `+`/`-` sign,
  and the finding's own lines marked. `in_diff: false` is unchanged code the PR
  did not touch, labeled as such and numbered on one side. `prctl collect`
  builds it from the PR diff, so the page never invents code. A finding with no
  `hunk` falls back to its `source` snippet.
- Every card has a discard icon at the top right of its heading. Discarding
  collapses the card to its heading plus a `discarded` pill; clicking a collapsed
  card expands it without clearing the flag, and clicking the icon again
  restores it. The flag is stored per finding under a key built from its `id`,
  `sourcefile`, `line` and `explanation.if`, so a finding that changed between
  builds starts un-discarded. Expanding is per viewer and not stored.
- Every card has a comment icon at the top right, left of the discard icon, with
  a count of its messages. Clicking it opens a textarea and a Comment button at
  the bottom of the card; the history shows above them once there is a message.
  A comment is saved as pending. The "Ask agent" button under the
  PR title counts the pending comments across all cards; pressing it sends each
  card's unanswered comments, with the whole history, to Claude through the
  page's `sample` capability (one call per finding) and stores the answer as an
  agent message. The viewer who presses it consents to the first call and spends
  their own sampling limits. The agent sees only the finding's own text, its
  diff rows and its check, never the repository, and says so when the finding
  does not settle a question. Comments are keyed like discards, so a finding
  that changed between builds starts with an empty history.
- `verdict` and `reason` render as a collapsed "Check" block under the
  reviewer's explanation on the card, like a reply. Refuted cards look like any
  other card.
- `test` is `true` when the finding is in a test file (compose sets it from the
  path). A `test` pill joins the pills after the heading, and,
  within a reviewer's tab, it sorts after every non-test card.
- `about_comment` is `true` when the finding is about a code comment rather than
  the code (the triage agent tags it; compose carries it). It adds a `comment`
  pill after the heading.
- `explanation` is the one standard way a finding is described, in the
  `if`/`then` shape of a failure model on the changes page: `{if, then, was}`.
  `if` is the cause and `then` is the consequence; both are required and each
  is one sentence. `was` says what the changed or removed code used to do, and
  is present only when the `if` does not already explain the change. It shows
  as IF and THEN lines with a `was` rule under them. Triage checks these parts
  against the code and nothing else the reviewer wrote. The build warns when a
  part is over one sentence.
- `details` is the reviewer's optional supporting prose, 10 sentences at most,
  collapsed on the card and not checked by triage. It takes a small markdown
  subset: paragraphs, `-` and `1.` lists, pipe tables, fenced code, and a
  ```` ```mermaid ```` fence, which the page draws itself like the changes page
  does (the diagram needs network access to the pinned script; offline it shows
  its source). The build warns above 10 sentences of prose.
- `why` is a shorthand of 10 words or fewer on why the reviewer raised the
  finding. It is the card's heading, above the diff. The build warns above 10
  words.
- `explanation`, `suggestion`, `evidence` and `reason` render two kinds of inline
  markup and nothing else, and so do the prose, list and table cells of
  `details`: backticks make a code span, and `**double stars**`
  make bold, including around a code span. Reviewers use them for resources,
  paths and identifiers, and for the one phrase the reader must not miss. All
  text is escaped before the markup is applied, so no HTML gets through.
- `cause` goes only with verdict `refuted` and says why: `incorrect`,
  `incomplete`, `out_of_scope`, `by_design` or `other`. It shows as a second
  badge in the Check comment.
- `source` is the quoted code, a couple of lines, kept for the fallback. Free
  multi-line text is allowed only here, in `details`, and in `hunk` rows (one
  line each, at most 24 rows). All are escaped and shown as text.
- `link` is shown as a link only when it starts with `https://`; otherwise the
  location is plain text and the build warns.
- Colors mean the same thing everywhere. Never name a color in text; say
  "broken", "conditional", "confirmed". The Legend button in the page header shows
  the key.
