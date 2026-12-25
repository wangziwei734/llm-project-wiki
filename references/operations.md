# LLM Project Wiki — Detailed Operations & Configuration Reference

> Read this reference on demand when executing `ingest`, `promote`, `init`, configuring `.wiki.json`, or looking up full CLI flags. For daily cold-start, retrieval routing (L0/L1/L2), and core iron rules, see [SKILL.md](../SKILL.md).

---

## 1. Directory Layouts & `.wiki.json`

`scripts/wiki_helper.py` auto-detects layouts upward from `cwd` (or explicit `--root` / `--hub`):

1. **Custom / Global Hub (`.wiki.json` at root)**:
   ```json
   {
     "wiki_dir": "01_brain",
     "raw_dir": "00_inbox",
     "done_suffix": "--done",
     "projects_dir": "02_projects",
     "hub_mode": true
   }
   ```
2. **Standard Project (visible)**: `<project>/wiki/` + `<project>/raw/`
3. **Legacy Project (hidden)**: `<project>/.ai_wiki/wiki/` + `<project>/.ai_wiki/purpose.md`

Global Hub resolution priority:
`LLM_WIKI_HUB` env var → `~/.config/llm-wiki/config.json` (`{"hub_path": "~/.wiki-hub"}`) → default `~/.wiki-hub` (if present).

---

## 2. Scope Triage Routing Table (Global Hub vs. Project Wiki)

Route each fact to its **single canonical scope** — never duplicate the same profile or rule across multiple projects:

| Information Type | Canonical Scope | Target Location |
| :--- | :--- | :--- |
| Cross-project raw drops (group meetings, shared chats, general PDFs) | **Global Hub** | `00_inbox/` (ingested once with `--done`), summarized in `01_brain/lab/sources/` |
| People / advisor / org profiles & shared lab rules | **Global Hub** | `01_brain/lab/` & `01_brain/rules/` |
| Shared hardware / GPU / cluster status & anti-collision locks | **Global Hub** | `01_brain/lab/compute-resources.md` (or `entities/`) |
| Cross-project learning (paper cards, debug playbooks, coding templates) | **Global Hub** | `01_brain/learning/` |
| Career assets (capability ledger, verified resume bullets, interview Q&A) | **Global Hub** | `01_brain/career/` |
| Project-exclusive metrics, models, datasets, manuscripts, submission rules | **Project Wiki** | `<project>/wiki/` (+ concise pointer in Hub `02_projects/<id>/project.md`) |

---

## 3. Detailed Operations

### Operation 1: `distill` (Dynamic Code & Experiment Distillation)
- **Triggers**: Core architecture/pipeline changed, experiment milestone reached, key ADR decision made, non-trivial bug resolved, or user cue (`distill` / `沉淀` / `记一下` / `sync wiki`).
- **Procedure**:
  1. Read the target evergreen page in full before editing (`hot.md` / `decisions/` / `topics/`).
  2. Merge updates in place (overwrite superseded clauses; keep `hot.md` within `≤ 150 lines` and `≤ 4500 chars`).
  3. Run `log distill`, refresh `index.md` via `build-index` if new pages were added, and report one line: `📝 Distilled → [[page]]`.

### Operation 2: `ingest` (Incremental Compilation from `raw/` or Hub `00_inbox/`)
- **Triggers**: User drops files into `raw/` or `00_inbox/`, pastes chat/transcript text saying `"拿去消化"` / `"ingest"` / `"处理 inbox"`, or `check-raw` reports pending items.
- **Procedure**:
  1. If user pasted text or supplied external file paths in chat, save/move them into the appropriate `00_inbox/` or `raw/` subdirectory first.
  2. Run `check-raw` to get pending/modified deltas (batch > 6 multimodal files in chunks of 4–6).
  3. Extract by modality (vision for screenshots, ranged read or read-only subagent for long transcripts, ZIP XML for `.docx` comments/tracked changes, structured scan for PDFs).
  4. Route extracted facts via the **Scope Triage Routing Table** into sources, entities, rules, and affected project cards without cross-project contamination.
  5. **Living Entity Profile Sync**: If the workspace maintains living entity/advisor profiles (or links an entity protocol in Hub `AGENTS.md`), check whether the ingested source contains new mental models, heuristics, cases, or quotes; merge evergreen takeaways in place into the main profile and append raw cases/quotes to their companion banks.
  6. Run `mark-ingested <files...> --source <source-page>` (atomically applies `done_suffix` rename when configured and records SHA-256), then `build-index` and `log ingest`.

### Operation 3: `promote` (Project → Global Hub Upward Feedback)
- **Triggers**: A project reaches a verifiable milestone, resolves a reusable engineering/ML pitfall, completes a deep paper breakdown, or user runs `沉淀` / `promote`.
- **Procedure**:
  1. Extract only project-agnostic or career-grade value (never copy raw project scratchpad):
     - Reusable bug root cause & prevention assertion → Hub `learning/debug-playbook.md`
     - Paper method breakdown (pain point → modification → tensor/complexity) → Hub `learning/paper-cards.md`
     - Verified quantitative result / architectural trade-off → Hub `career/resume-bullets.md`, `career/interview-qa.md`, and `career/capability-ledger.md`
  2. Update Hub `02_projects/<id>/project.md` concise snapshot and run `log promote ... --hub`.

### Operation 5: `lint` & `archive` (Maintenance)
- Run `lint --strict` (both project and `--hub`) to enforce `hot.md` line & char budgets (`--max-hot-lines 150`, `--max-hot-chars 4500`), zero broken wikilinks, full index coverage, and raw/inbox manifest integrity.
- Run `archive` when `log.md` exceeds 50 entries (or earlier with `--threshold 20 --keep 15` if `log.md` grows large).

---

## 4. Full CLI Reference

Prefer `llm-wiki` (if installed) or `python3 <this-skill-dir>/scripts/wiki_helper.py`:

```bash
HELPER="<this-skill-dir>/scripts/wiki_helper.py"

# Cold-start & daily scheduling
python3 "$HELPER" brief [--with-hub] [--hub] [--compact] [--project <id>] [--max-chars 12000] [--json]
python3 "$HELPER" today [--hub] [--json]

# Incremental raw/inbox ingestion (auto-renames with done_suffix if set in .wiki.json)
python3 "$HELPER" check-raw [--hub] [--json] [--strict]
python3 "$HELPER" mark-ingested <raw_path>... --source <page> [--hub] [--done-suffix --done] [--no-rename] [--no-index-table]

# Search, derived SQLite FTS5 index, cross-agent session radar, logging & maintenance
python3 "$HELPER" index [--hub | --with-hub | --all-projects | --project <id>] [--rebuild] [--json]
python3 "$HELPER" search "term1 term2" [--hub | --with-hub | --all-projects | --project <id>] [--include-sessions] [--fuzzy | --strict-and] [--type topic] [--exclude-log] [--include-archive] [-r] [-s] [--max-results 8] [--max-snippets 5] [--json]
python3 "$HELPER" catchup [--hub] [--project <id>] [--days 14] [--max-items 5] [--max-chars 3500] [--json]
python3 "$HELPER" log <distill|ingest|promote|query|lint|archive|init> "<title>" [--hub] --files "..." [--source "..."] --summary "..."
python3 "$HELPER" build-index [--hub] [--by auto|dir|tag] [--stdout] [--force]
python3 "$HELPER" lint [--hub] [--strict] [--fail-on-new-raw] [--max-hot-lines 150] [--max-hot-chars 4500] [--json]
python3 "$HELPER" archive [--hub] [--threshold 50 --keep 15 --dry-run]
python3 "$HELPER" init --preset general|ml|research --lang zh|en [--layout visible|hidden] [--with-raw] [--inject-rules auto] [--force]
```
