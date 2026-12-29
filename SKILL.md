---
name: llm-project-wiki
description: >
  Dual-layer pure-Markdown memory & Karpathy-style LLM Wiki manager (v3.2): supports both
  project-scoped wikis (`wiki/` + `raw/`, legacy `.ai_wiki/wiki/`) and a cross-project Global Hub
  (`~/.wiki-hub/` via `.wiki.json` + `~/.config/llm-wiki/config.json` / `LLM_WIKI_HUB`).
  Combines derived SQLite FTS5 + optional local offline semantic retrieval (RRF + recency decay),
  safe background consolidation proposals (`ADD/UPDATE/CONFLICT` review before apply),
  cross-agent session radar (`catchup`), cold/stale memory decay audits (`lint`), and strict SSOT budgets.
  Triggers on: new/modified core code, experiment milestones, key decisions, new files in `raw/` or
  `00_inbox/`, task/phase completion with reusable outcomes (auto write-back via `consolidate --pack`),
  or requests like "distill", "ingest", "promote", "consolidate", "proposals", "today",
  "拿去消化", "沉淀", "今天干嘛", "sync wiki", "lint wiki".
---

# LLM Project Wiki (v3.2 · Dual-Layer Hybrid Memory Engine)

Pure-Markdown dual-layer memory shared across AI agents:
- **Global Hub (`~/.wiki-hub/`)**: Cross-project SSOT for stakeholder/entity profiles, shared compute, universal rules, reusable playbooks/cards, portfolio highlights, and a single raw inbox (`00_inbox/`).
- **Project Wiki (`<project>/wiki/` + `raw/`, or `.ai_wiki/wiki/`)**: Isolated per-project live state (`hot.md`), code/experiment ADRs, datasets, and manuscripts.

---

## Memory Retrieval Routing (L0 / L1 / L2 · Context Guard)

Never dump raw transcripts or multiple wiki pages blindly into the main conversation. Pick the lightest tier that answers the task:

| Tier | When to Use | Action |
| :--- | :--- | :--- |
| **L0 · Zero Read** | Standalone Q&A, generic debugging, single-file edits unrelated to project history | Do **not** read wiki or Hub. |
| **L1 · Main Agent Direct** | Cold-start orientation, single-point lookup, or reading 1–2 small pages (`< 10 KB` total) | Run `brief --with-hub --compact` (or `today --hub`) and `search "<terms>" --with-hub --exclude-log`; open only the 1–2 targeted pages directly. |
| **L2 · Read-Only Subagent** | Cross-layer synthesis, reading `≥ 3` pages, or touching any large file (`> 15 KB`: `00_inbox/` transcripts, `raw/` drops, `log.md`, case banks, or past session `transcript.jsonl`) | Delegate to a read-only subagent (e.g., Antigravity `research` or Codex read-only explorer; prefer a fast lightweight model like `flash`/mini). Instruct it to return **only**: structured takeaways + exact numbers/quotes + file paths & line ranges. |

---

## Core Iron Rules

1. **Strict SSOT & `hot.md` Budget**: Live metrics, active routes, and weekly Top 3 live **only** in `hot.md` (**`≤ 150 lines` and `≤ 4500 chars`**; `overview.md` never duplicates snapshot tables). Link via `[[wikilink]]` instead of copying across projects.
2. **Raw Integrity & `--done` Rename**: Standard `raw/` is strictly read-only. In `.wiki.json` hubs with `"done_suffix": "--done"`, rename first then hash via `wiki_helper.py mark-ingested`; once `--done`, treat as immutable.
3. **Cross-Project Isolation**: Project-exclusive models, datasets, metrics, and delivery rules stay inside that project's wiki/card; only universal rules, playbooks, and verified reusable highlights go to Global Hub.
4. **Evergreen Merge-First vs. Append-Only**: Read target pages in full before editing. **Evergreen pages** (`hot.md`, `rules/`, `topics/`, `project.md`, main profiles, portfolio/ledger pages) merge in place and overwrite superseded clauses (no dated patch piles). **Append-only pages** (`sources/`, case/quote banks, `log.md`, `decisions/`) append chronologically.
5. **Real Evidence Only**: Record verified paths, configs, and numbers only; mark unverified items `[待核实]` / `[Pending]`.

---

## High-Frequency CLI

```bash
HELPER="<this-skill-dir>/scripts/wiki_helper.py"

python3 "$HELPER" brief --with-hub --compact                             # Lightweight cold-start (meta + hot.md only)
python3 "$HELPER" search "term1 term2" --all-projects --exclude-log --max-results 5  # Hybrid FTS5 + offline semantic RRF; bounded output (5 pages, 2 hits/page, ±1 line, 6000 chars)
python3 "$HELPER" search "term" --all-projects --include-sessions        # Wiki SSOT + recent AGY/Codex/Claude sessions
python3 "$HELPER" index --all-projects --semantic                        # Incrementally sync FTS5 + local fastembed vectors
python3 "$HELPER" consolidate --pack                                     # Package un-distilled sessions/files for safe consolidation
python3 "$HELPER" proposals list                                         # Review pending ADD/UPDATE/CONFLICT proposals
python3 "$HELPER" proposals apply <id> --dry-run                         # Preview or apply verified proposals (blocks CONFLICT by default)
python3 "$HELPER" catchup --hub --days 14                                # Radar: agent sessions newer than project hot.md
python3 "$HELPER" today --hub                                            # Weekly Top 3 + compute locks + pending inbox
python3 "$HELPER" lint --strict                                          # Check links, orphans, hot.md budget, raw sync, and stale/cold memory
python3 "$HELPER" log <distill|ingest|promote|query|lint> "<title>" --files "..." --summary "..."
```

> `search` 默认做上下文预算：5 页、每页 2 条按词覆盖度排序的命中行、命中行 ±1 行上下文、整段 6000 字符上限。非状态类查询自动降低 `hot.md` 优先级；`--exclude-hot` / `--include-hot` 可覆写，`--context 0` 只看命中行。

---

## Operation Dispatch (Read Reference On Demand)

- **`query` / `today`**: Follow the **L0 / L1 / L2** table above.
- **`distill` / `ingest` / `promote` / `init` / `archive` / `.wiki.json` / full CLI flags**: Read [references/operations.md](references/operations.md) first, then execute the exact procedure.

---

## Write-back Protocol (Task / Phase Completion)

Do not wait for the user to say "沉淀 / consolidate". When a task or phase ends and produced a reusable outcome (decision, metric, pitfall, delivery state):

1. Run `python3 "$HELPER" consolidate --pack` (add `--json` for full evidence) for the project or with `--hub`.
2. Extract 1–3 proposal items (`ADD / UPDATE / CONFLICT / SKIP`) with exact evidence (path + line, or session id) and submit via `wiki_helper.py consolidate --submit -` (JSON with an `items` list).
3. Show `proposals list` and a short diff to the user; after confirmation run `proposals apply <id> --dry-run`, then `proposals apply <id>`. Never silently overwrite evergreen pages (`hot.md`, `rules/`, `entities/`, `project.md`).
4. If nothing durable was learned, say "无新增记忆" and stop — do not create empty proposals.
