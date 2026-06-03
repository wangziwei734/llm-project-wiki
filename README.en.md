# LLM Project Wiki 

[中文版](README.md) | English

![Obsidian Graph Demo](assets/demo.png) 


> A **Cross-Platform Project Memory Manager** designed to seamlessly share project history, architectural evolution, and decision logic across different AI IDEs (Claude Code, Cursor, Codex, OpenCode, etc.).

## 🌟 Why Do We Need This Skill?

When switching between AI programming assistants or machines, the new AI is completely oblivious to the context of your project's history: **Why a specific architecture was chosen, what decisions were made, and their subsequent effects.** Regular RAG (Retrieval-Augmented Generation) search often fails to restore the precise context of historical decisions.

The `llm-project-wiki` solves this by maintaining a hidden `.ai_wiki` folder in your project's root. It follows strict structures and specifications, managed autonomously by AI. Not only does it act as a universal memory hub for AI agents, but it can also be **opened directly in Obsidian to view gorgeous knowledge graph relationships.**

## ✨ Core Features

1. **Proactive Milestone Sensing (Automation)**
   - The AI asks if you want to "precipitate memory" after finishing complex features or long conversations, saving you from typing long prompts manually.
   
2. **Forced 2-Step Chain of Thought (What-Why-Effects)**
   - Say goodbye to flat, chronological logs. Before saving, the AI is forced to analyze:
     - **What** was changed
     - **Why** it was changed (decision logic)
     - **Effects** (how it impacts the project)
   
3. **Flawless Obsidian Compatibility (Graph & Wikilinks)**
   - Strictly enforces the use of `[[wikilinks]]`.
   - All generated Markdown cards include standardized YAML Frontmatter (`tags`, `aliases`, `sources`).
   - Your project memory will form an incredibly dense web graph in Obsidian.

4. **Hybrid AI Architecture with Automation Scripts**
   - Relying purely on an LLM to maintain a 100+ file wiki index costs too many tokens and causes hallucinations.
   - This skill comes with a zero-dependency Python script: `scripts/wiki_helper.py`.
   - The LLM automatically runs `wiki_helper.py build-index` to instantly and accurately rebuild the global index tree.
   - Runs `wiki_helper.py lint` to find "broken links" and "orphan pages" for targeted AI repairs.
   - *(Also provides a `search` subcommand for cross-platform full-text search in IDEs lacking good search tools!)*

5. **Global Bookkeeping**
   - Every update automatically refreshes the system overview (`overview.md`) and chronological log (`log.md`).

6. **`purpose.md` Driven Mechanism**
   - Before writing any logs, the AI must read the project's `purpose.md` to ensure all knowledge archiving aligns with the project's ultimate goals.

## 📦 Installation & Usage

### Setup
1. Copy this folder into your AI assistant's `plugins/skills` directory.
2. Copy `templates/purpose.template.md` to your project's `.ai_wiki/wiki/purpose.md` and fill in your project's background.

### Triggering
- The AI will automatically trigger this skill at key project milestones.
- Or, explicitly tell the AI: "Update knowledge base", "Sync wiki", "Summarize changes".

## 💡 Inspirations & Acknowledgements
- **Built with**: This project was completely refactored and developed through pair-programming with [Google DeepMind Antigravity](https://github.com/) (Agentic IDE) and the **Gemini 3.1 Pro** model.
- **Architecture Inspiration**: [Karpathy's LLM Wiki](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f)
- **Script & Graph Inspiration**: [nashsu/llm_wiki](https://github.com/nashsu/llm_wiki)
- **Documentation & Workflow**: [KKKKhazix/khazix-skills](https://github.com/KKKKhazix/khazix-skills) (specifically the Neat-Freak philosophy)
