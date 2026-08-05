# LLM Project Wiki

[English](README.en.md) | 中文

将项目知识自动沉淀到 `.ai_wiki/` 目录，让不同 AI 实例、不同会话之间共享同一个事实来源。

![Demo](demo.gif)

## 💡 解决了什么痛点？

在使用大模型写代码（如 Cursor、Claude Code、Gemini 等 Agentic IDE）时，项目一大，最怕每次开**新会话（New Chat）**，AI 就会把架构设计、踩过的坑、开发规范全忘光。你不得不反复重新解释背景，一旦少喂一点，AI 就会乱改代码破坏架构。

本项目提供了一个极轻量级的、纯 Markdown 驱动的项目记忆体系：
- **强制记忆加载**：Agent 在新会话开始时自动读取 `hot.md` + `purpose.md`，不再遗忘历史决策
- **自动沉淀**：完成关键架构变更后，自动将经验静默写入 `.ai_wiki` 目录，不打断开发心流
- **持久无负担**：日志超过 50 条自动归档，内置 Lint 脚本防止文档碎片化
- **跨平台流转**：完全基于纯文本，不论你换什么 IDE 或大模型，只要带着这个目录，项目记忆无缝流转

## 触发方式

AI 在以下时机自动执行，无需手动触发：

- 新建或修改核心架构文件
- 训练路线 / 实验阶段切换或完成
- 推理结果出炉
- 长对话含关键决策
- 用户说 "沉淀"、"记一下"、"sync wiki"、"distill"

## 沉淀后会发生什么

AI 静默完成写入，完成后只告知：

```
📝 Distilled → [[page-name]]
```

不会在聊天里长篇大论地汇报。

## Wiki 结构

```
.ai_wiki/
├── purpose.md          # 项目宗旨 (存在则每次沉淀前读取)
└── wiki/
    ├── hot.md          # 当前路线与实时数据 (高频更新, Agent 必读)
    ├── overview.md     # 项目综述 (低频, 人类可读)
    ├── log.md          # 里程碑日志 (顶部追加)
    ├── index.md        # 按标签自动生成的索引
    ├── archive/        # 归档的旧日志条目
    └── *.md            # 架构 / 决策 / 经验沉淀
```

## CLI 工具

```bash
python scripts/wiki_helper.py lint          # 健康检查: 死链、孤儿页、重复 header、stub
python scripts/wiki_helper.py build-index   # 从 tags 重建 index.md
python scripts/wiki_helper.py search QUERY  # 全文搜索
python scripts/wiki_helper.py archive       # 归档旧日志 (50 条阈值, 保留 15 条)
python scripts/wiki_helper.py init          # 为新项目初始化 .ai_wiki/ 目录
```

## 关键原则

- Wiki 里只存 **当前正确** 的事实，过去错的用 `> [!warning]` 标注废弃
- 更新旧页面时先 diff，矛盾处标注，不能直接覆盖
- `hot.md` 是唯一的实时数据源，`overview.md` 不再维护快照表
- 拒绝为格式而格式的 wikilink

## 安装

**最简单的安装方式（推荐）**：
不需要手动下载代码。如果你正在使用 Agentic IDE（如 Cursor、Claude Code、Antigravity 等），直接把这句话发给你的 AI：

> "请帮我安装这个跨平台项目记忆 Skill，它的地址是 https://github.com/wangziwei734/llm-project-wiki ，安装完成后请在当前项目运行它的 `init` 命令进行初始化。"

AI 会自动把代码拉取到它的 skills 目录，并为你搭好 `.ai_wiki/` 的所有目录和模板文件。

<details>
<summary>或者手动安装</summary>

将本仓库 clone 到 AI 助手的 skills 目录：
- Antigravity: `~/.gemini/skills/llm-project-wiki/`
- Claude Code: `~/.claude/skills/llm-project-wiki/`

然后在你的项目根目录运行：`python /path/to/llm-project-wiki/scripts/wiki_helper.py init`
</details>

## 兼容性

- ✅ 纯 Markdown + `[[wikilink]]` 语法
- ✅ YAML frontmatter (tags / aliases / sources)
- ✅ 兼容 [Obsidian](https://obsidian.md) — 直接打开 `.ai_wiki/` 作为 Vault 即可使用 Graph View
- ✅ 兼容 Git 版本控制

## License

[MIT](LICENSE)
