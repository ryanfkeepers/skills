# Skills Repo

Personal Claude Code skills distributed as a plugin (`keepers`).

## Installation

Run these as two separate commands:

```
/plugin marketplace add ryanfkeepers/skills
```
```
/plugin install keepers@keepers
```

Skills are namespaced: `/keepers:skill-name`

## Publishing

`pushskills "message"` pushes main, then updates the `keepers`, `lens`, and `visualize` plugins.

## Local testing

```bash
claude --plugin-dir ./
```
