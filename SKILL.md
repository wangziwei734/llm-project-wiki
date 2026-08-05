---
name: llm-project-wiki
description: >
  Automatically distill project knowledge, architecture decisions, and experiment
  results into a `.ai_wiki/` directory. Triggers on: new core files, milestone
  completions, inference results, key decisions, long conversations with decisions,
  or explicit user requests. Executes silently, then reports: "📝 Distilled → [[page]]".
---

# LLM Project Wiki

The project's knowledge hub — a single source of truth shared across different
AI instances and sessions.

## Core Philosophy

1. **Write only current facts**: the wiki stores what is true _now_. Mark obsolete
   information with `> [!warning]` — never silently delete it.
2. **Diff before write**: when updating an existing page, read it first. Mark
   conflicts explicitly. Never blindly overwrite.
3. **Trigger → execute**: when a trigger condition is met, distill immediately.
   Do not ask "should I update the wiki?".
4. **Brief notification**: after distilling, say `📝 Distilled → [[page]]` and
   nothing more.

## Session Initialization (mandatory)

At the **start of every new session**, before touching any project code, silently
execute the following:

1. Check if `.ai_wiki/wiki/` exists in the project root. If not, skip everything.
2. Read `.ai_wiki/purpose.md` — understand the project's ultimate goal.
3. Read `.ai_wiki/wiki/hot.md` — load current routes, SOTA numbers, and pitfall rules.
4. Output **exactly one line** summarizing what you loaded, e.g.:
   ```
   📖 Wiki loaded | SOTA: 0.5422 | Route: Stage 4 RF-DETR
   ```
   Adapt the content to whatever facts `hot.md` contains. Keep it under 80 chars.

> This rule takes priority over all trigger conditions below.

## Trigger Conditions (execute when any one is met)

| Type | Condition |
|------|-----------|
| Architecture change | New or modified core architecture files, model definitions, or training entry scripts |
| Training milestone | A route/experiment completes (final epoch, produces best checkpoint, or generates test submission) |
| Inference result | Inference script produces output or key metric numbers are obtained |
| Key decision | Chose approach A over B / abandoned a direction / ablation conclusion reached |
| Long conversation with decisions | More than 8 rounds containing bug investigation, architecture choices, or config adjustments |
| Explicit user request | "distill", "sync wiki", "summarize changes", "记一下", "沉淀", etc. |

## Execution Flow

### Step 1: Analyze (internal, no output)

Read the context and answer three questions:

- **What**: what was added or changed?
- **Why**: why this approach? what alternatives were rejected?
- **Effects**: impact on the project? metrics improved/degraded? architecture simplified/complicated?

### Step 2: Write

**Where to write:**

| Content type | Target |
|-------------|--------|
| Route progress and results | `.ai_wiki/wiki/hot.md` |
| Architecture decisions and ablation conclusions | New or existing page under `.ai_wiki/wiki/` |
| High-level project status | `.ai_wiki/wiki/overview.md` (infrequently) |
| Milestone log | `.ai_wiki/wiki/log.md` — append a single entry at the top |

**Frontmatter for new pages:**

```yaml
---
tags: [relevant-tags]
aliases: [alternative-names]
sources: [YYYY-MM-DD conversation topic or source filename]
---
```

**Rules for updating existing pages:**

- Read old content first, find contradictions with new facts
- At contradiction points, insert `> [!warning] Deprecated: see [[new-page]]`
  (do not delete old content — keep the timeline visible)
- Replace only the parts that need updating; preserve everything still correct

**Page naming conventions:**

- One page = one topic (training route / inference pipeline / architecture constraint / ablation)
- No `index`, no numbering — use meaningful titles in English or Chinese

### Step 3: Notify

After writing, output:

```
📝 Distilled → [[page-name]]
```

Nothing more. Don't interrupt the user's flow.

## What Each Core Page Should Contain

### hot.md (current state — the ONLY source of live facts)

Updated on every route change or score refresh:

```markdown
## Current Top Priority

- What is being worked on right now

## Live Fact Snapshot

| Fact | Value | Evidence |
|------|-------|----------|

## Current Route Status

| Route | Status | Decision |
|-------|--------|----------|

## Permanent Pitfall Rules

1. (Things this project must never do)
```

### overview.md (human-readable project summary — LOW frequency updates)

Updated **only on major phase transitions** (e.g., switching from YOLO to RT-DETR,
entering a new competition stage):

```markdown
## Project Status

(High-level summary of where the project stands)

## Core Architecture & Best Practices

(Architecture choices, why they were made)

## Key Historical Decisions

(Links to decision pages)

> For live metrics, see [[hot]]
```

> [!IMPORTANT]
> **overview.md does NOT maintain its own fact snapshot table.** All live numbers
> live exclusively in `hot.md`. If overview.md previously had a snapshot table,
> replace it with `> For live metrics and current route status, see [[hot]]`.

### Decision / Architecture Pages

```markdown
## Conclusion

**Did X instead of Y, because Z**

## Context

(What were the constraints at the time)

## Effects

(Quantified results — even negative ones must be recorded honestly)

## Historical Contradictions

> [!warning] Deprecated: [[old-decision-page]] — reason
```

### log.md Append Rules

Format for each entry:

```markdown
## [YYYY-MM-DD HH:MM] What | Why | Effects summary
```

**How to append:**

- Insert the new entry **below the existing header**, before the first existing `##` entry
- **Never** re-write the `# 知识库日志` header or the `> 格式：...` description line
- Before writing, read the first 3 lines of log.md to confirm the header already exists
- Each entry is a single `##` line — do not add body text under entries

## Maintenance Schedule

| Timing | Action |
|--------|--------|
| New route starts | Update `hot.md` current route table |
| Route completes | Update `hot.md` ablation table, append to `log.md` |
| Architecture file changes | Create/update the relevant wiki page |
| Major phase transition | Update `overview.md` (not every time) |

## Archiving & Eviction

### log.md Auto-Archive

When log.md exceeds **50 entries** (count `##` lines), trigger archiving:

1. Keep the **15 most recent** entries
2. Group removed entries by month and compress each month into a 3–5 line summary
3. Write summaries to `.ai_wiki/wiki/archive/archive-YYYY-MM.md`
4. Notify: `📦 Archived N old log entries → archive-YYYY-MM.md`

You can also run this manually: `python wiki_helper.py archive`

### hot.md ↔ overview.md Sync Check

When updating `hot.md`'s Live Fact Snapshot table, glance at `overview.md`:
- If overview.md still has its own snapshot table, replace it with a `> See [[hot]]` reference
- Do not duplicate live data across both files

### Stub Page Cleanup

When running `wiki_helper.py lint`, pages that are stubs (< 100 characters of
body content, excluding frontmatter) and older than 30 days are flagged as
cleanup candidates.

## Iron Rules

- **NO SUMMARY IN CHAT**: you must write to actual files, not just "summarize" in the conversation
- **NO SILENT CONTRADICTION**: when old knowledge is overturned, mark it with `> [!warning]` — don't pretend it never happened
- **NO ASKING**: when a trigger condition is detected, execute immediately. Don't ask "should I distill?"
- **NO HEAVY WIKILINKS**: use `[[wikilinks]]` only where connections are genuinely useful, not for decoration

## purpose.md Mechanism

If `.ai_wiki/purpose.md` exists, glance at it before each distillation to ensure
knowledge archiving serves the project's ultimate goal — not just logging busy-work.

## Tooling: wiki_helper.py

The skill ships with `scripts/wiki_helper.py` providing CLI utilities:

```bash
python wiki_helper.py lint          # Check for dead links, orphans, duplicate headers, stale stubs
python wiki_helper.py build-index   # Rebuild index.md from tags
python wiki_helper.py search QUERY  # Full-text search across wiki
python wiki_helper.py archive       # Archive old log.md entries (50 threshold, keep 15)
python wiki_helper.py init          # Initialize .ai_wiki/ structure for a new project
```

---

After distillation, output `📝 Distilled → [[page]]` and resume normal work.
