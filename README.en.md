# LLM Project Wiki (v3.2)

[中文](README.md) | English

A **dual-layer pure-Markdown SSOT + SQLite FTS5 / optional offline-semantic hybrid retrieval memory engine** combining **dynamic code/experiment distillation**, **Andrej Karpathy's LLM Wiki (`raw/` read-only layer → compiled `wiki/`)**, a **cross-project Global Hub (`~/.wiki-hub/`)**, and a **safe write-back / consolidation proposal queue**, with built-in cross-agent session catchup radar (Antigravity / Codex / Claude Code) and optional ultra-light lifecycle hooks.

![Demo](demo.gif)

## 💡 Architecture (v3.2 Dual-Layer Hybrid Memory + Derived Index)

1. **Markdown SSOT + Disposable Derived SQLite FTS5 Index**: All knowledge stays in plain Git-friendly Markdown (human-auditable, Obsidian-native). A disposable derived index (`~/.wiki-hub/.cache/wiki_index.db` or `<project>/.wiki_cache/wiki_index.db`, gitignored) provides sub-100ms incremental sync, SQLite FTS5 `trigram` + BM25 ranking, and CN/EN stopword-aware fuzzy fallback.
2. **Dual-Layer Memory (Global Hub + Project Wiki)**: Global Hub (`~/.wiki-hub/`) stores cross-project rules, entity profiles, compute locks, playbooks, and reusable portfolio highlights; per-project `wiki/` stays strictly isolated. `brief --hub --project <id>` dynamically links local `wiki/hot.md` and flags staleness drift.
3. **Hybrid Retrieval (FTS5 + Optional Offline Semantics)**: `scripts/wiki_semantic.py` splits pages into H1–H4 heading-aware chunks (`page_chunks`) and embeds them locally with `fastembed` + `BAAI/bge-small-zh-v1.5` (512-d, stored as float32 BLOBs in SQLite); `search` fuses FTS5 BM25 and dense-cosine ranks via RRF with recency decay and access weighting. Semantic deps live in the skill-local `.venv` (`fastembed` + `onnxruntime`) and gracefully fall back to plain FTS5 when absent.
4. **Safe Write-back & Background Consolidation (Proposals)**: `scripts/wiki_consolidate.py` implements `Extract → Conflict Check → Proposal → Apply`: the Stop hook records `pending_distill` and drafts proposals when project files changed without a wiki update; `ADD / UPDATE / CONFLICT / SKIP` proposals live in `.cache/proposals/` (JSON + readable diff) and pass `old_text`, numeric-conflict and `hot.md` budget validation plus human confirmation before `proposals apply` — evergreen pages are never silently rewritten. `SKILL.md` also defines a task/phase-end write-back protocol (`consolidate --pack` → proposal → review).
5. **Cross-Agent Session Catchup Radar (`catchup`) & Lifecycle Hook**: Read-only scan across Antigravity, Codex, and Claude Code session histories to surface sessions newer than each project's `hot.md`. Optional `scripts/wiki_hook.py` adds a 1-line `SessionStart` probe (0 tokens outside wiki repos), silent background `PostToolUse` re-indexing, and silent `Stop` pending-distill tracking.
6. **Context-Budgeted Retrieval (L0/L1/L2) & Zero Core Dependencies**: Core runs on Python 3.9+ stdlib only; `search` defaults to 5 pages × 2 query-coverage-ranked hits (±1 context line, 6000-char cap; `--context` / `--max-chars` / `--exclude-hot` / `--include-hot` adjustable), demotes `hot.md` for non-status queries; `brief --compact` strips frontmatter and quick-link sections; `hot.md` line/character budgets stay enforced.

## Directory Structure

```text
<project>/
├── raw/                      # Layer 1: Immutable raw inputs (STRICTLY READ-ONLY)
├── wiki/                     # Layer 2: AI-compiled Markdown knowledge base
│   ├── purpose.md            # Project mission & red lines
│   ├── hot.md                # Exclusive SSOT for live state (NO snapshot table in overview.md)
│   ├── overview.md           # Low-frequency human-readable summary
│   ├── index.md              # Navigation (protected AUTO-INDEX block) + Ingested Raw Manifest
│   ├── log.md                # Newest-first append-only operation log
│   ├── sources/              # 1-to-1 summaries/transcripts tracing to raw/
│   ├── entities/             # Stable entities (people, datasets, systems)
│   ├── decisions/            # Architecture & experiment trade-off records
│   ├── topics/               # Cross-source rules, specs, and workflows
│   └── archive/              # Monthly archived log entries (excluded from lint/index)
└── AGENTS.md / CLAUDE.md     # Layer 3: Cold-start hook
```

## CLI Tool (`scripts/wiki_helper.py` or `llm-wiki`)

Core runs with zero external packages (Python 3.9+ stdlib); optional semantic retrieval needs `fastembed` + `numpy` (`pip install .[semantic]`, or the skill-local `.venv`; falls back to FTS5 when absent). Run directly from any project subdirectory, or install globally as `llm-wiki` via `uv tool install .` / `pipx install .`:

```bash
HELPER=~/.agents/skills/llm-project-wiki/scripts/wiki_helper.py

# Initialize (presets: general / ml / research; lang: zh / en; layout: visible / hidden)
python3 "$HELPER" init --preset ml --lang en --inject-rules auto

# One-shot cold-start brief (--compact saves ~50% tokens; --project links local hot.md & flags drift)
python3 "$HELPER" brief --with-hub --compact
python3 "$HELPER" brief --hub --compact --project <project_id>

# Incrementally sync derived SQLite FTS5 (trigram) index across Hub + all linked project wikis
python3 "$HELPER" index --all-projects
python3 "$HELPER" index --all-projects --semantic     # also sync local offline semantic vectors

# Hybrid search (FTS5 + offline semantic RRF; defaults: 5 pages, 2 hits/page, ±1 context line, 6000-char cap)
python3 "$HELPER" search "ablation baseline" --all-projects --exclude-log --max-results 5
python3 "$HELPER" search "GPU out of memory" --all-projects --exclude-log --mode fts   # force lexical
python3 "$HELPER" search "ablation" --project <project_id> --include-sessions
python3 "$HELPER" search "mAP.*0\.\d+" --regex --json

# Task-end write-back / background consolidation proposals (only writes .cache/proposals/, apply after review)
python3 "$HELPER" consolidate --project <project_id> --pack
python3 "$HELPER" proposals list
python3 "$HELPER" proposals apply <proposal_id> --dry-run

# Cross-agent session catchup radar (Antigravity / Codex / Claude Code sessions newer than hot.md)
python3 "$HELPER" catchup --hub --days 14

# Check raw/ for un-ingested, hash-modified, or missing source files (supports raw/.wikiignore, --json, --strict)
python3 "$HELPER" check-raw

# Atomically compute SHA256/MD5 for ingested raw files into wiki/.manifest.json + index.md Manifest table
python3 "$HELPER" mark-ingested raw/chat1.png raw/notes.docx --source 2026-12-07_meeting

# Atomically prepend a timestamped entry to log.md (no duplicate H1 headers)
python3 "$HELPER" log distill "Refresh ablation table" --files "[[hot]], [[decisions/ablation]]"

# Full health check: broken links, duplicate names, true orphans, unindexed pages, log headers,
# overview SSOT violations, hot.md bloat, knowledge debt, raw integrity (--strict / --fail-on-new-raw / --json)
python3 "$HELPER" lint --strict

# Safely refresh AUTO-INDEX block in index.md with auto-extracted summaries (preserves Manifest)
python3 "$HELPER" build-index --by auto

# Archive old log.md entries by month (deduplicated, newest-first; supports --dry-run)
python3 "$HELPER" archive --threshold 50 --keep 15
```

## Install

### Option 1: Agentic Install (Recommended)

Send this prompt to your AI coding assistant (Antigravity / Claude Code / Codex / Cursor):

> Please install the `llm-project-wiki` skill from `https://github.com/wangziwei734/llm-project-wiki` into my global skills directory, then run `init --preset general --lang en --inject-rules auto` in this project.

### Option 2: Manual Install

Clone into a shared global skills directory and symlink across agents:

- Shared root: `~/.agents/skills/llm-project-wiki/`
- Antigravity: `~/.gemini/config/skills/llm-project-wiki/`
- Claude Code: `~/.claude/skills/llm-project-wiki/`
- Codex: `~/.codex/skills/llm-project-wiki/`

## Compatibility & Testing

- ✅ Pure Markdown + `[[wikilink]]` (with `|alias` and `#heading` anchors) + single-line & multi-line YAML frontmatter
- ✅ Native [Obsidian](https://obsidian.md) Graph View & Git support
- ✅ Backward-compatible with v1 `.ai_wiki/wiki/` layout
- Run unit tests: `python3 -m unittest discover -s tests -v`

## License

[MIT](LICENSE)
