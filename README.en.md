# LLM Project Wiki

[中文](README.md) | English

Auto-distill project knowledge into `.ai_wiki/` so different AI instances and sessions share a single source of truth.

![Demo](demo.gif)

## 💡 Why this project?

When building large projects with AI (Cursor, Claude Code, Gemini, etc.), the biggest pain point is **Context Amnesia**. Every time you start a New Chat, the AI forgets your architecture decisions, past mistakes, and conventions. You have to feed it the context over and over again, or risk the AI breaking your codebase.

This project provides an ultra-lightweight, pure Markdown-driven memory system:
- **Forced Memory Loading**: The Agent auto-reads `hot.md` and `purpose.md` at the start of a new session. No more amnesia.
- **Silent Distillation**: After making key decisions, the AI silently writes learnings into `.ai_wiki` without interrupting your flow.
- **Long-term Maintenance**: Auto-archives logs > 50 entries and detects stale docs to prevent token bloat.
- **Cross-platform**: Switch IDEs, PCs, or models—your project memory moves seamlessly with the text files.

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
