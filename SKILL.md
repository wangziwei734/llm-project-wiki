---
name: llm-project-wiki
description: >
  Dual-engine project memory and Karpathy-style LLM Wiki manager (`wiki/` + read-only `raw/`,
  backward-compatible with `.ai_wiki/wiki/`). Automatically distills code/architecture decisions
  and experiment metrics into `hot.md` and topic pages, incrementally compiles raw sources
  (screenshots, transcripts, annotated docx, PDFs) via Manifest deduplication (`ingest`),
  answers project questions with write-back (`query`), and runs deterministic health checks (`lint`).
  Triggers on: new/modified core code, experiment milestones, key decisions, new files in `raw/`,
  or requests like "distill", "ingest", "sync wiki", "lint wiki", "沉淀", "记一下", "处理 raw".
---

# LLM Project Wiki (v2.0)

A dual-engine, pure-Markdown knowledge hub shared across AI tools and sessions:

- **Engine A — Dynamic Code & Experiment Distillation**: Tracks live state (`hot.md`), architectural trade-offs (`decisions/`), and chronological milestones (`log.md`) as code and experiments evolve.
- **Engine B — Karpathy Raw-to-Wiki Compilation**: Compiles immutable external materials under `raw/` (chat screenshots, meeting transcripts, annotated `.docx`, papers, specs) into linked `sources/`, `entities/`, and `topics/` pages with Manifest deduplication.

## Directory Layout (Auto-Detected)

`scripts/wiki_helper.py` searches upward from cwd and supports both layouts automatically (or explicit `--root <path>`):

- **Recommended (visible)**: `<project>/wiki/` + `<project>/raw/`
- **Legacy (compatible)**: `<project>/.ai_wiki/wiki/` + `<project>/.ai_wiki/purpose.md`

```text
<project>/
├── raw/                      # Layer 1: Immutable raw inputs (STRICTLY READ-ONLY)
├── wiki/                     # Layer 2: AI-compiled Markdown knowledge base
│   ├── purpose.md            # Ultimate mission & red lines
│   ├── hot.md                # Exclusive SSOT for live metrics, active routes & pitfalls
│   ├── overview.md           # Low-frequency human summary (links to [[hot]], NO snapshot table)
│   ├── index.md              # Navigation index (AUTO-INDEX block) + Ingested Raw Manifest
│   ├── log.md                # Newest-first append-only operation log
│   ├── sources/              # 1-to-1 summaries/transcripts tracing back to raw/
│   ├── entities/             # Stable entities (people, datasets, external systems)
│   ├── decisions/            # Architecture & experiment trade-off records (ADR style)
│   ├── topics/               # Cross-source specifications, workflows & domain rules
│   └── archive/              # Monthly archived log entries (excluded from lint/index)
└── AGENTS.md / CLAUDE.md     # Layer 3: Cold-start hook (injected by `init --inject-rules`)
```

> [!IMPORTANT]
> **Cold-start honesty**: Skills are lazy-loaded by most Agent IDEs, so rules written only inside `SKILL.md` do NOT execute automatically on a blank session. Always run `init --inject-rules` (or add a 3-line pointer in project `AGENTS.md` / `CLAUDE.md`) so every new session genuinely starts by reading `purpose.md`, `hot.md`, and `index.md`.

## Core Iron Rules

1. **`raw/` is strictly read-only**: Never modify, rename, move, or delete any file under `raw/`.
2. **Single Source of Truth (`hot.md`)**: Live metrics, active routes, and open blockers live **only** in `hot.md`. `overview.md` must never maintain its own snapshot table.
3. **Diff before write; never silently erase history**: Read the target page before editing. When new facts overturn old claims, annotate the old claim with `> [!warning] Deprecated (YYYY-MM-DD): see [[new-page]]` instead of deleting it silently.
4. **Incremental & verifiable**: Use `check-raw` and Manifest hashes to avoid re-reading/re-OCR'ing ingested files. Record real paths, configs, and numbers — never fabricate metrics.
5. **Minimal chat interruption**: For background distillation (`distill`), write directly to files and report one line: `📝 Distilled → [[page]]`.

---

## CLI Helper Path

Resolve `<helper>` relative to this skill directory (commonly `~/.agents/skills/llm-project-wiki/scripts/wiki_helper.py` or `<this-skill-dir>/scripts/wiki_helper.py`):

```bash
HELPER=~/.agents/skills/llm-project-wiki/scripts/wiki_helper.py

python3 "$HELPER" init --preset general|ml|research --lang zh|en --inject-rules auto
python3 "$HELPER" check-raw                     # List new / modified / missing files in raw/
python3 "$HELPER" lint [--strict]               # Dead links, orphans, unindexed, stubs, raw drift
python3 "$HELPER" build-index [--by auto|dir|tag] [--stdout]
python3 "$HELPER" search "term1 term2" [-r]     # Multi-term AND or regex search with line snippets
python3 "$HELPER" archive [--threshold 50 --keep 15 --dry-run]
```

Always use the absolute or skill-relative path to `wiki_helper.py` — do not assume it exists inside the target project's working directory.

---

## Operation 1: `distill` (Dynamic Code & Experiment Distillation)

**Triggers** (execute immediately without asking "should I update the wiki?"):
- Core architecture files, model modules, or training/pipeline entry scripts added or changed
- Experiment milestone completed, best metric refreshed, or route abandoned/switched
- Key technical decision made (chose A over B) or non-trivial bug root-cause resolved
- Long troubleshooting/design session (> 8 turns) producing reusable conclusions
- Explicit user cue: `"distill"`, `"sync wiki"`, `"记一下"`, `"沉淀"`

**Procedure**:
1. Glance at `purpose.md` (if present) to ensure the note serves the project mission.
2. Determine **What** changed, **Why** (including rejected alternatives), and **Effects** (quantified metrics or constraints).
3. Update the right target(s) after reading them first:
   - Live metrics / active routes / pitfalls → `hot.md`
   - Architectural or ablation trade-off → `decisions/<topic>.md`
   - Reusable specification or workflow → `topics/<topic>.md`
   - Major phase transition only → `overview.md` (ensure no snapshot table exists)
   - Prepend a single timestamped `## [YYYY-MM-DD HH:MM] distill | ...` entry directly under the header of `log.md`.
4. Refresh `index.md` if a new page was created (using `build-index` when `AUTO-INDEX` markers exist, or manually updating `index.md`).
5. Report only: `📝 Distilled → [[page-name]]`.

**Standard frontmatter for new pages**:
```yaml
---
type: decision # source | entity | decision | topic
summary: One-line description so agents can judge relevance from index.md alone.
tags: [relevant-tag]
aliases: [optional-alias]
sources: [YYYY-MM-DD context or file path]
updated: YYYY-MM-DD
---
```

---

## Operation 2: `ingest` (Incremental Compilation from `raw/`)

**Triggers**: User drops files into `raw/`, asks to `"ingest"` / `"处理 raw"` / `"同步新资料"`, or `check-raw` reports un-ingested files.

**Procedure**:
1. **Scan delta**: Run `python3 "$HELPER" check-raw` to obtain new files with sizes and `sha256` prefixes. Skip already-tracked files unless hash mismatch is reported.
2. **Extract by modality**:
   - **Images / chat screenshots (`.jpg`/`.png`/`.webp`)**: Inspect directly with vision; transcribe chronologically, fixing obvious ASR homophone typos in parentheses while preserving original intent; extract embedded diagrams or file lists.
   - **Text / transcripts (`.txt`/`.md`)**: Read in ranged chunks; strip filler words; preserve all substantive claims, constraints, examples, and action items.
   - **Word documents (`.docx`)**: Inspect ZIP XML (`word/document.xml`, `word/comments.xml`, tracked changes `w:ins`/`w:del`, highlights/strikethroughs) via Python rather than plain text dump so reviewer annotations are never lost.
   - **PDFs (`.pdf`)**: Extract methods, experimental setup, numbers, and direct relevance to the project.
3. **Compile into `wiki/`**:
   - Create `sources/YYYY-MM-DD_<concise-title>.md` with `raw_files:` (YAML block list of project-relative `raw/...` paths) and `summary:`.
   - Read and incrementally merge extracted knowledge into affected `entities/` and `topics/` pages (and `hot.md` if priorities/blockers changed). Annotate superseded statements with `> [!warning]`.
4. **Update index & log**:
   - Append newly processed files (path + `sha256:<12-hex>` + date + `[[source-page]]`) to the **Ingested Raw Manifest** table in `index.md`.
   - Update `index.md` links (via `build-index` if markers exist, otherwise edit cleanly).
   - Prepend `## [YYYY-MM-DD HH:MM] ingest | <topic>` to `log.md`.

---

## Operation 3: `query` (Grounded Retrieval & Write-Back)

1. Read `hot.md` and `index.md` first; use `python3 "$HELPER" search "<terms>"` when the wiki grows large.
2. Open only the 1–4 most relevant pages. Fall back to `raw/` **only** when verbatim wording or uncompiled details are required.
3. Cite exact wiki pages / raw paths in your answer.
4. If the query synthesizes a new design decision, comparative analysis, or reusable checklist, write it back into `topics/` or `decisions/` and prepend a `query` entry to `log.md`.

---

## Operation 4: `lint` & `archive` (Maintenance)

1. Run `python3 "$HELPER" lint` (and `check-raw` if `raw/` exists) to detect:
   - Broken wikilinks (code blocks, `#heading` anchors, and binary assets are already excluded)
   - Duplicate page basenames across subdirectories
   - True orphan pages (semantic incoming links only; `index.md`, `log.md`, and self-links excluded; alias links counted)
   - Unindexed content pages, duplicate `log.md` H1 headers, `overview.md` snapshot violations, and stale stubs
2. Fix reported issues directly or summarize actionable items, then log `lint` in `log.md`.
3. When `log.md` exceeds 50 entries, run:
   ```bash
   python3 "$HELPER" archive
   ```
   The script moves entries beyond the newest 15 into `archive/archive-YYYY-MM.md` with deduplication and newest-first ordering. Optionally add a 3–5 line monthly summary at the top of each archive file.
