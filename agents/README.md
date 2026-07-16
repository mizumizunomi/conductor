# Conductor agents

Agents created in Conductor's UI land here as `<id>.md` — Markdown with YAML frontmatter, the same
shape Claude Code uses under `.claude/agents/`.

Conductor **reads** agents from three places: this directory, the Workbench's `.claude/agents/`, and
`.codex/agents/`. It **writes** only here. The Workbench directories hold Roman's real working
agents, so the create/edit form is not allowed to touch them — they show up read-only (`editable:
false`) and a delete against one is refused.

These files are versioned on purpose: an agent definition is worth keeping and diffing.

```markdown
---
name: Code Reviewer
description: Independent read-only pass over a bounded diff
engine: claude          # claude | codex
model: sonnet           # claude: sonnet | opus
effort: high            # low | medium | high | ultracode
---

The system prompt goes here.
```

`id` is the filename and cannot be renamed from the form — a rename would orphan the old file.
