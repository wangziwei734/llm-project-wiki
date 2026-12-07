# LLM Project Wiki (v2.1)

[中文](README.md) | English

A **dual-engine, pure-Markdown project memory & knowledge compilation system** combining **dynamic code/experiment distillation** with **Andrej Karpathy's LLM Wiki (`raw/` read-only layer → incrementally compiled `wiki/`)**, so every AI tool and new chat session shares one verifiable source of truth.

![Demo](demo.gif)

## 💡 Dual-Engine Architecture (v2.1)

1. **Engine A · Dynamic Code & Experiment Distillation**: `purpose.md` (mission anchor) + `hot.md` (exclusive SSOT for live metrics, active routes, and pitfalls) + `decisions/` + `log.md`, with silent write-through (`📝 Distilled → [[page]]`).
2. **Engine B · Karpathy `raw/` Incremental Compilation**: Drop screenshots, meeting transcripts, annotated `.docx`, or PDFs into strictly read-only `raw/`. Use `check-raw` SHA256/MD5 delta tracking to compile them into linked `sources/`, `entities/`, and `topics/`, plus grounded `query` write-back.
3. **Genuine Cold-Start Loading**: Because Agent IDEs lazy-load skills, `init --inject-rules auto` idempotently injects a compact cold-start pointer into project `AGENTS.md` / `CLAUDE.md` so every fresh session truly loads `purpose.md`, `hot.md`, and `index.md`.
4. **Zero-Dependency Deterministic CLI**: Pure Python 3.9+ stdlib; auto-detects both `wiki/` (recommended) and `.ai_wiki/wiki/` (v1 legacy) by walking upward from cwd.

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

# One-shot cold-start context pack (purpose + hot + compact index + raw sync summary)
python3 "$HELPER" brief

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

# Multi-term AND or regex search with page-kind ranking (--type / --exclude-log / --json)
python3 "$HELPER" search "ablation baseline" --exclude-log
python3 "$HELPER" search "mAP.*0\.\d+" --regex --json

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
