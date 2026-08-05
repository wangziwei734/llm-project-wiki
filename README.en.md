# LLM Project Wiki

[中文](README.md) | English

Auto-distill project knowledge into `.ai_wiki/` so different AI instances and sessions share a single source of truth.

![Demo](demo.gif)

## ✨ v2 Highlights

- **Session initialization**: Agent auto-reads `hot.md` + `purpose.md` at session start, outputs a one-line status summary
- **Auto-archiving**: `log.md` entries archived when exceeding 50, keeping the 15 most recent
- **Enhanced lint**: detects duplicate headers, stale stubs (>30 days), `hot.md` ↔ `overview.md` data drift
- **One-command init**: `wiki_helper.py init` bootstraps the full `.ai_wiki/` structure for new projects
- **Fully generic**: no domain-specific paths hardcoded — works for any project type

## Triggers

AI executes automatically when:

- Core architecture files are created or modified
- A training route / experiment completes or changes phase
- Inference results come in
- Long conversation contains key decisions
- User says "distill", "sync wiki", "summarize changes"

## After Distilling

AI writes silently, then reports:

```
📝 Distilled → [[page-name]]
```

No verbose summaries in chat.

## Wiki Structure

```
.ai_wiki/
├── purpose.md          # Project mission (read before each distillation)
└── wiki/
    ├── hot.md          # Current routes & live data (high frequency, agent-critical)
    ├── overview.md     # Project summary (low frequency, human-readable)
    ├── log.md          # Milestone log (prepend entries)
    ├── index.md        # Auto-generated tag-based index
    ├── archive/        # Archived old log entries
    └── *.md            # Architecture / decisions / learnings
```

## CLI Tools

```bash
python scripts/wiki_helper.py lint          # Health check: dead links, orphans, duplicate headers, stubs
python scripts/wiki_helper.py build-index   # Rebuild index.md from tags
python scripts/wiki_helper.py search QUERY  # Full-text search across wiki
python scripts/wiki_helper.py archive       # Archive old log entries (threshold: 50, keep: 15)
python scripts/wiki_helper.py init          # Initialize .ai_wiki/ for a new project
```

## Key Principles

- Wiki stores only **currently correct** facts; outdated info is marked with `> [!warning]`
- Update existing pages by diffing first — annotate conflicts, never blindly overwrite
- `hot.md` is the single source of live data; `overview.md` no longer maintains its own snapshot table
- No wikilinks for the sake of formatting

## Install

Drop this folder into your AI assistant's skills directory:

```bash
# Antigravity / Gemini
~/.gemini/skills/llm-project-wiki/

# Claude Code
~/.claude/skills/llm-project-wiki/

# Or any Agentic IDE that supports SKILL.md
```

Then initialize in your project root:

```bash
python path/to/wiki_helper.py init
```

## Compatibility

- ✅ Pure Markdown + `[[wikilink]]` syntax
- ✅ YAML frontmatter (tags / aliases / sources)
- ✅ Compatible with [Obsidian](https://obsidian.md) — open `.ai_wiki/` as a vault for Graph View
- ✅ Git-friendly

## License

[MIT](LICENSE)
