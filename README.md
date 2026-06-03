# LLM Project Wiki (AI 项目记忆管家)

中文版 | [English](README.en.md)

![Obsidian Graph Demo](assets/demo.png) 


> 一个让不同 AI 编程软件（Claude Code, Cursor, Codex, OpenCode 等）能够无缝共享和读取的**跨平台项目历史记忆库**管理技能 (AI Skill)。

## 🌟 为什么需要这个 Skill？

在使用各种 AI 编程助手时，我们经常会遇到一个痛点：
当你换了一台电脑，或者换了一个 AI IDE（比如从 Cursor 换到 Claude Code），新的 AI 对你项目过去的**架构演进、决策逻辑 (Why) 以及实施效果 (Effects)** 一无所知。普通的 RAG 检索也无法完美还原历史决定的前后文。

`llm-project-wiki` 的初心就是解决这个问题。它会在你的项目根目录维护一个隐藏的 `.ai_wiki` 文件夹，遵循严格的结构和规范，由 AI 自主管理，不仅可以作为跨编辑器的通用项目记忆中枢，**还可以直接用 Obsidian 打开，查看华丽的关系图谱。**

## ✨ 核心特性

1. **里程碑主动感知 (Proactive Automation)**
   - 技能赋予了 AI “本能”：当完成一个复杂功能或经历长对话后，AI 会主动询问是否需要“沉淀记忆”，无需每次手动输入长串的 Prompt。
   
2. **强制两步思维链 (What-Why-Effects)**
   - 告别流水账式的记录。在沉淀前，AI 被强制要求先分析：
     - 做了什么改动 (What)
     - 为什么要这么改 (Why - 决策目的)
     - 效果如何 (Effects - 对项目的影响)
   
3. **极佳的 Obsidian 兼容性 (Graph & Wikilinks)**
   - 全面要求使用 `[[双向链接]]` 连接各个核心概念。
   - 所有生成的 Markdown 卡片都自带标准化的 YAML Frontmatter (`tags`, `aliases`, `sources`)。
   - 你的项目记忆会在 Obsidian 中呈现出一张结构极其致密的网状图谱。

4. **混合智能 (Hybrid AI) 自动化脚本外挂**
   - 纯靠 Prompt 让大模型维护几百个文件的目录不仅费 Token 且极易出错。
   - 技能自带零依赖的 Python 脚本 `scripts/wiki_helper.py`。
   - LLM 在沉淀后会自动运行 `wiki_helper.py build-index` 瞬间重构整站精准索引树。
   - 自动运行 `wiki_helper.py lint` 扫出“死链”和“孤儿页面”，再由 LLM 进行定点修复。
   - *(并且提供了 `search` 子命令，以便在某些阉割了搜索工具的 AI IDE 中依旧能跨平台全文检索 Wiki!)*

5. **全局自动维护 (Bookkeeping)**
   - 每次沉淀都会自动更新系统大纲 `overview.md` 和编年史日志 `log.md`。

6. **`purpose.md` 导向机制**
   - 不同于无脑归档，沉淀前 AI 必须读取项目宗旨 `purpose.md`，确保所做的所有知识归档都是为了项目的终极演进目标服务。

## 📦 安装与使用

### 安装
将此文件夹复制到你的 AI 助手的 plugins/skills 目录下。

### 触发方式
- AI 会在关键节点主动触发。
- 你也可以主动发送：“沉淀对话”、“更新知识库”、“总结改动”、“sync wiki”。

## 💡 灵感与致谢
- **构建工具**: 本项目完全由 [Google DeepMind Antigravity](https://github.com/) 代理编程 IDE 配合 **Gemini 3.1 Pro** 结对重构与开发完成。
- **架构灵感**: [Karpathy's LLM Wiki](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f)
- **脚本与图谱灵感**: [nashsu/llm_wiki](https://github.com/nashsu/llm_wiki)
- **文档洁癖与工作流管理**: [KKKKhazix/khazix-skills](https://github.com/KKKKhazix/khazix-skills) (特别是 Neat-Freak 的体检理念)
