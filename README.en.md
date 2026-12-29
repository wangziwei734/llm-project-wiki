# LLM Project Wiki (v3.1)

[中文](README.md) | English

A **dual-layer pure-Markdown SSOT + derived SQLite FTS5 index memory engine** combining **dynamic code/experiment distillation**, **Andrej Karpathy's LLM Wiki (`raw/` read-only layer → compiled `wiki/`)**, and a **cross-project Global Hub (`~/.wiki-hub/`)**, with built-in cross-agent session catchup radar (Antigravity / Codex / Claude Code) and optional ultra-light lifecycle hooks.

![Demo](demo.gif)

## 💡 Architecture (v3.1 Dual-Layer + Derived SQLite Index)

1. **Markdown SSOT + Disposable Derived SQLite FTS5 Index**: All knowledge stays in plain Git-friendly Markdown (human-auditable, Obsidian-native). A disposable derived index (`~/.wiki-hub/.cache/wiki_index.db` or `<project>/.wiki_cache/wiki_index.db`, gitignored) provides sub-100ms incremental sync, SQLite FTS5 `trigram` + BM25 ranking, and CN/EN stopword-aware fuzzy fallback.
2. **Dual-Layer Memory (Global Hub + Project Wiki)**: Global Hub (`~/.wiki-hub/`) stores cross-project rules, entity profiles, compute locks, playbooks, and reusable portfolio highlights; per-project `wiki/` stays strictly isolated. `brief --hub --project <id>` dynamically links local `wiki/hot.md` and flags staleness drift.
3. **Cross-Agent Session Catchup Radar (`catchup`) & Lifecycle Hook**: Read-only scan across Antigravity, Codex, and Claude Code session histories to surface sessions newer than each project's `hot.md`. Optional `scripts/wiki_hook.py` adds a 1-line `SessionStart` probe (0 tokens outside wiki repos), silent background `PostToolUse` re-indexing, and silent `Stop` pending-distill tracking.
4. **Context-Guard First & Zero Dependencies**: Pure Python 3.9+ stdlib with L0/L1/L2 retrieval routing, `brief --compact`, `search` defaults of 5 pages × 2 ranked hits (±1 context line, 6000-char cap), and `hot.md` line/character budgets.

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

Runs with zero external packages (Python 3.9+ stdlib) directly from any project subdirectory, or install globally as `llm-wiki` via `uv tool install .` / `pipx install .`:

```bash
HELPER=~/.agents/skills/llm-project-wiki/scripts/wiki_helper.py

# Initialize (presets: general / ml / research; lang: zh / en; layout: visible / hidden)
python3 "$HELPER" init --preset ml --lang en --inject-rules auto

# One-shot cold-start brief (--compact saves ~50% tokens; --project links local hot.md & flags drift)
python3 "$HELPER" brief --with-hub --compact
python3 "$HELPER" brief --hub --compact --project <project_id>

# Incrementally sync derived SQLite FTS5 (trigram) index across Hub + all linked project wikis
python3 "$HELPER" index --all-projects

# Derived SQLite FTS5 search with CN/EN fuzzy fallback, cross-project scope & optional session search
python3 "$HELPER" search "ablation baseline" --all-projects --exclude-log --max-results 5
python3 "$HELPER" search "ablation" --project <project_id> --include-sessions
python3 "$HELPER" search "mAP.*0\.\d+" --regex --json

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
