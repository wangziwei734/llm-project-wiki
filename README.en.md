# LLM Project Wiki

[中文](README.md) | English

**A second brain for AI coding agents** — turn what is worth keeping from your sessions into long-term memory that is reusable, auditable, and read on demand.

Plain-Markdown single source of truth · derived SQLite index (FTS5 + optional offline semantics) · proposal-based write-back · one shared `~/.wiki-hub/` for Antigravity / Codex / Claude Code

![Demo](demo.gif)

> Real v3.2 CLI output on a synthetic demo wiki: `brief --compact` → hybrid search → write-back proposal → `--dry-run` preview.

## Why it exists

| Without it | With it |
| :--- | :--- |
| Sessions end and conclusions stay buried in chat history | `raw/` holds evidence read-only; `wiki/` is compiled incrementally; live state lives in `hot.md` |
| Every agent has amnesia; Codex doesn't know what Antigravity learned | Global Hub `~/.wiki-hub/` is shared across projects and agents; `catchup` spots un-distilled sessions across three agents |
| Whole pages get dumped into context and noise buries the answer | `brief --compact` + budgeted `search`: default 5 pages, 2 ranked hits per page, ±1 context line, 6000-char cap |
| Keyword search misses paraphrases and cross-lingual queries | FTS5 BM25 + offline dense vectors (`bge-small-zh`) fused with RRF; falls back to plain FTS5 without fastembed |
| Letting the model "write memory by itself" feels risky | `consolidate` only drafts ADD / UPDATE / CONFLICT / SKIP proposals; conflict checks + human confirmation before `apply` |

## How it works

```mermaid
flowchart TD
    S["Sessions / code / experiments / meetings<br/>Antigravity · Codex · Claude Code"]
    R["raw/ read-only sources<br/>immutable · SHA256 manifest"]
    C["consolidate proposal queue<br/>ADD / UPDATE / CONFLICT / SKIP"]
    W["wiki/ (project) + ~/.wiki-hub/ (Global Hub)<br/>plain Markdown SSOT"]
    D[".cache/wiki_index.db<br/>disposable · FTS5 + vector BLOBs"]
    K["Agent context window<br/>summaries + page names + line numbers"]

    S -->|raw inputs| R
    S -->|reusable conclusions| C
    R -->|ingest / distill compile| W
    C -->|human-reviewed proposals apply| W
    W -->|incremental index| D
    D -->|brief --compact / search budgeted output| K
    K -.->|read by line on demand| W
```

- **Markdown is always the single source of truth**; SQLite is a cache that can be deleted and rebuilt by the next `index` / `search`.
- **Write-back is never silent**: proposals live in `.cache/proposals/` (JSON + readable diff); `old_text` must still exist, numeric conflicts are escalated to `CONFLICT`, and `hot.md` budget is checked.

## Features (v3.2)

| Feature | What it does | Command |
| :--- | :--- | :--- |
| Dual-layer memory | Project `wiki/` and global `~/.wiki-hub/` stay isolated; Hub holds cross-project rules, entities, compute locks, reusable assets | `brief --with-hub --compact` |
| Hybrid retrieval | FTS5 BM25 + dense cosine via RRF (`k=25`, `min_sim=0.45`, 60-day half-life recency + access weighting); `--mode auto\|hybrid\|fts\|semantic` | `search` |
| Context budget | Default 5 pages × 2 query-coverage-ranked hits (±1 context line) · 6000-char cap · snippets skip YAML frontmatter · `hot.md` demoted for non-status queries | `search --context` / `--max-chars` / `--exclude-hot` |
| Safe write-back | `Extract → Conflict Check → Proposal → Apply`; the Stop hook records `pending_distill` and drafts in the background when files changed without a wiki update | `consolidate` · `proposals` |
| Cross-agent radar | Read-only scan of local Antigravity / Codex / Claude Code sessions newer than each `hot.md` | `catchup --hub` |
| Stale-memory audit | Flags cold/stale `topics/` (no links, no hits) + `hot.md` line/char hard budgets | `lint --stale-days 90` |
| Lightweight hooks | `SessionStart` 1-line probe (~65 tokens; 0 output outside wiki repos), `PostToolUse` silent incremental index, `Stop` pending-distill marker | `scripts/wiki_hook.py` |
| Zero core deps | Python 3.9+ stdlib only; semantics is optional (fastembed + onnxruntime + numpy) | — |

## 30-second quick start

```bash
HELPER=~/.agents/skills/llm-project-wiki/scripts/wiki_helper.py

# 1) Initialize a project wiki (presets: general / ml / research; zh / en templates; optional SessionStart rules)
python3 "$HELPER" init --preset research --lang en --inject-rules auto

# 2) When you need background: compact brief + budgeted hybrid search
python3 "$HELPER" brief --with-hub --compact
python3 "$HELPER" search "GPU out of memory" --all-projects --exclude-log

# 3) At task end: turn reusable conclusions into proposals, review, then apply
python3 "$HELPER" consolidate --project <project_id> --pack
python3 "$HELPER" proposals list
python3 "$HELPER" proposals apply <proposal_id> --dry-run
```

## How memory is organised

```text
~/.wiki-hub/                    # Global Hub: cross-project long-term memory
├── 00_inbox/                   # shared raw drop box (renamed with --done after ingestion)
├── 01_brain/                   # rules/ · entities/ · topics/ · sources/
├── 02_projects/<id>/project.md # project card (source_path points back to the project dir)
└── .cache/wiki_index.db        # derived cache (not in Git)

<project>/
├── raw/                        # Layer 1 immutable raw inputs (read-only; manifest stores SHA256)
├── wiki/                       # Layer 2 compiled Markdown
│   ├── hot.md                  # only live source of truth (SSOT, ≤150 lines / ≤4500 chars)
│   ├── purpose.md              # mission and red lines
│   ├── index.md                # navigation (AUTO-INDEX protected block) + Manifest
│   ├── sources/ entities/ decisions/ topics/ log.md
│   └── archive/                # monthly archived log entries
└── AGENTS.md / CLAUDE.md       # Layer 3 optional cold-start rules
```

Mapping to Agent Memory types:

| Memory type | Where it lives here |
| :--- | :--- |
| Semantic (facts / rules) | `topics/`, `rules/`, `entities/`, `decisions/`, `project.md` |
| Episodic (events / sources) | `raw/`, `sources/`, `log.md`, `pending_distill` |
| Procedural (workflows) | `SKILL.md`, playbooks / skills, `scripts/` |

## CLI cheat sheet

### Cold start & retrieval

```bash
python3 "$HELPER" brief --with-hub --compact            # meta + hot.md (frontmatter & quick links stripped)
python3 "$HELPER" brief --hub --project <project_id>    # project card + linked local hot.md (with drift notice)
python3 "$HELPER" search "GPU out of memory" --all-projects --exclude-log   # hybrid default; 5 pages / 2 hits / ±1 line / 6000 chars
python3 "$HELPER" search "ablation" --hub --mode fts                        # force lexical
python3 "$HELPER" search "quantum entanglement" --mode semantic             # semantic only (needs vectors)
python3 "$HELPER" search "ablation" --project <project_id> --include-sessions   # also search recent session titles
python3 "$HELPER" search "mAP.*0\.\d+" --regex --json                       # regex / machine-readable
python3 "$HELPER" today --hub                           # weekly Top 3 + compute locks + pending inbox
```

`search` budget flags (all overridable on the command line):

| Flag | Default | Effect |
| :--- | :---: | :--- |
| `--max-results` | 5 | Max pages returned (0 = unlimited) |
| `--max-snippets` | 2 | Max hit lines per page (ranked by query-term coverage) |
| `--context` | 1 | Context lines printed around each hit (0 = hit line only) |
| `--max-chars` | 6000 | Total text output cap (0 = unlimited) |
| `--exclude-hot` / `--include-hot` | auto | Status queries keep `hot.md` weight; others demote it; override with these flags |
| `--min-sim` | 0.45 | Semantic similarity threshold |
| `--mode` | auto | `auto` uses hybrid when vectors exist, else FTS5; force `hybrid` / `fts` / `semantic` |

### Index & semantics

```bash
python3 "$HELPER" index --all-projects                  # incremental FTS5 sync (by mtime/size)
python3 "$HELPER" index --all-projects --semantic       # also sync offline semantic vectors (reuse by chunk content_hash)
python3 "$HELPER" index --all-projects --rebuild        # drop cache and rebuild
```

Default embedding model: `BAAI/bge-small-zh-v1.5` (512-d, local ONNX inference, ~90 MB cache). Dependencies live in the skill-local `.venv` (`fastembed` + `onnxruntime`) or via `pip install .[semantic]`; `wiki_semantic.py` mounts the skill `.venv` automatically and **falls back to plain FTS5 if fastembed is absent**.

### Write-back & consolidation proposals

```bash
python3 "$HELPER" consolidate --project <id> --pack      # package un-distilled sessions / hook records / git changes for Agent analysis
python3 "$HELPER" consolidate --project <id> --draft     # deterministic zero-API draft
python3 "$HELPER" consolidate --project <id> --llm       # optional: extract via a configured OpenAI-compatible endpoint
python3 "$HELPER" consolidate --project <id> --submit -  # Agent submits JSON proposal (checked: old_text, numeric conflicts, hot.md budget)
python3 "$HELPER" proposals list                         # pending queue
python3 "$HELPER" proposals show <id>                    # diff details
python3 "$HELPER" proposals apply <id> --dry-run         # preview (CONFLICT blocked by default)
python3 "$HELPER" proposals apply <id>                   # apply and record log
```

`SKILL.md` also defines a **task-end write-back protocol**: at the end of a phase with reusable conclusions, the Agent runs `consolidate --pack` → drafts 1–3 proposals → shows the diff for confirmation, without waiting for the user to say "consolidate".

### Ingest & maintenance

```bash
python3 "$HELPER" check-raw                              # un-ingested / hash-changed / missing raw files
python3 "$HELPER" mark-ingested raw/notes.docx --source 2026-12-07_meeting   # record SHA256/MD5 into manifest + index
python3 "$HELPER" log distill "Update ablation table" --files "[[hot]]" --summary "latest metrics"
python3 "$HELPER" lint --strict                          # broken links, orphans, budgets, raw sync, cold memory
python3 "$HELPER" lint --hub --stale-days 90 --fail-on-stale   # stale/cold memory audit
python3 "$HELPER" build-index --by auto                  # refresh AUTO-INDEX block in index.md
python3 "$HELPER" archive --threshold 50 --keep 15       # monthly archive of old log entries
python3 "$HELPER" catchup --hub --days 14                # cross-agent un-distilled session radar
```

## Install

### Option 1: agentic install (recommended)

Send this to your agent (Antigravity / Codex / Claude Code):

> Please install `https://github.com/wangziwei734/llm-project-wiki` into my global skills directory, run `init --preset general --lang en --inject-rules auto` in this project, and wire `scripts/wiki_hook.py` as the SessionStart / PostToolUse / Stop lifecycle hook.

### Option 2: manual

```bash
git clone https://github.com/wangziwei734/llm-project-wiki ~/.agents/skills/llm-project-wiki
# symlink into each agent's skills dir as needed:
#   ~/.codex/skills/llm-project-wiki
#   ~/.claude/skills/llm-project-wiki
#   ~/.gemini/config/skills/llm-project-wiki
```

Optional semantic dependencies (without them the semantic path falls back to FTS5):

```bash
cd ~/.agents/skills/llm-project-wiki
python3 -m venv .venv && .venv/bin/pip install ".[semantic]"
```

### Optional: lifecycle hooks

`scripts/wiki_hook.py <agent> <event>` (JSON payload on stdin; always fail-open):

| Event | Behaviour | Output tokens |
| :--- | :--- | :---: |
| `SessionStart` | Injects one line only inside wiki directories (pending / proposals counts + commands) | ~65 |
| `PostToolUse` | When wiki Markdown changes → debounced background `index --all-projects` | 0 |
| `Stop` | Project files changed but wiki untouched → records `pending_distill`, debounced background `consolidate --draft` | 0 |

## Design references

- Andrej Karpathy's **LLM Wiki** idea: read-only `raw/` → compiled `wiki/`.
- DeepLearning.AI **Agent Memory: Building Memory-Aware Agents** (Oracle): memory types, Memory Manager, write-back loop.
- DeepLearning.AI **Context Engineering** (Chroma): Context Rot, budgeted tool output (pruning / compaction / scratchpad).

## Compatibility & testing

- ✅ Plain Markdown + `[[wikilink]]` (`|alias`, `#heading`) + standard YAML frontmatter
- ✅ [Obsidian](https://obsidian.md) Graph View and Git friendly
- ✅ Backward compatible with v1 `.ai_wiki/wiki/` layout
- Tests: `python3 -m unittest discover -s tests -v` (27 tests: CLI, dual-layer linkage, FTS5, semantic RRF, proposal queue, plus context budget and snippet ranking)

## License

[MIT](LICENSE)
