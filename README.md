# LLM Project Wiki (v2.1)

[English](README.en.md) | 中文

**双引擎、纯 Markdown 驱动的跨平台项目记忆与知识编译系统**——将「代码/实验动态蒸馏」与 **Andrej Karpathy LLM Wiki（`raw/` 只读层 → `wiki/` 增量编译）** 合二为一，让不同 AI 工具与新会话共享同一份可溯源的事实来源。

![Demo](demo.gif)

## 💡 核心架构（v2.1 双引擎）

1. **引擎 A · 代码与实验动态蒸馏**：通过 `purpose.md`（目标锚点）+ `hot.md`（实时 SOTA/路线/避坑唯一事实源 SSOT）+ `decisions/` + `log.md`，在关键变更后静默写入并仅反馈 `📝 Distilled → [[page]]`。
2. **引擎 B · Karpathy `raw/` 增量编译**：将微信截图、组会录音转文字、批注版 `.docx`、论文 PDF 放入严格只读的 `raw/`，通过 `check-raw` 哈希去重增量编译为互联的 `sources/`、`entities/`、`topics/`，并支持 `query` 问答反哺。
3. **真正的冷启动生效**：Skill 在多数 Agent IDE 中是延迟加载的。`init --inject-rules auto` 会向项目根 `AGENTS.md` / `CLAUDE.md` 幂等注入冷启动引导块，确保每次开新会话都真正先读 `purpose.md`、`hot.md` 与 `index.md`。
4. **确定性维护工具（纯 Python 标准库，零依赖）**：支持自动向上探测 `wiki/`（默认显式目录）与 `.ai_wiki/wiki/`（兼容旧项目）。

## 目录结构

```text
<project>/
├── raw/                      # Layer 1: 不可变原始资料（AI 严格只读）
├── wiki/                     # Layer 2: AI 增量编译维护的 Markdown 知识库
│   ├── purpose.md            # 项目终极目标与红线
│   ├── hot.md                # 唯一实时事实来源（SSOT，overview.md 不再重复建表）
│   ├── overview.md           # 宏观综述（低频更新）
│   ├── index.md              # 全库导航（AUTO-INDEX 保护块）+ 已摄入 Manifest
│   ├── log.md                # 倒序追加式操作日志
│   ├── sources/              # 原始素材一对一转写/摘录页
│   ├── entities/             # 稳定实体档案（人物、数据集、外部系统）
│   ├── decisions/            # 架构与实验取舍记录
│   ├── topics/               # 跨来源专题规范与工作流
│   └── archive/              # 按月归档的旧日志（自动排除出 lint 与索引）
└── AGENTS.md / CLAUDE.md     # Layer 3: 冷启动引导钩子
```

## CLI 工具（`scripts/wiki_helper.py` 或 `llm-wiki`）

无需任何第三方 Python 包（Python 3.9+ 标准库即可运行），支持直接运行脚本或通过 `uv tool install .` / `pipx install .` 安装为全局命令 `llm-wiki`：

```bash
HELPER=~/.agents/skills/llm-project-wiki/scripts/wiki_helper.py

# 初始化（支持 general / ml / research 预设、zh / en 模板、显式/隐藏布局、冷启动规则注入）
python3 "$HELPER" init --preset ml --lang zh --inject-rules auto

# 一键冷启动摘要包（单次输出 purpose + hot + 精简 index + raw 同步概况，支持 --max-chars / --json）
python3 "$HELPER" brief

# 扫描 raw/ 未摄入、哈希变动或缺失的原始文件（支持 raw/.wikiignore、--json、--strict）
python3 "$HELPER" check-raw

# 原子登记已摄入 raw 文件（自动计算 SHA256/MD5 写入 wiki/.manifest.json 并同步更新 index.md Manifest 表）
python3 "$HELPER" mark-ingested raw/chat1.png raw/notes.docx --source 2026-12-07_meeting

# 原子向 log.md 顶部追加操作日志（自动时间戳、去重、杜绝重复 H1 头）
python3 "$HELPER" log distill "更新消融结果" --files "[[hot]], [[decisions/ablation]]" --summary "记录最新指标"

# 全库健康巡检：死链、重名页、真孤立页、未索引页、重复日志头、overview 违例、hot.md 膨胀告警、知识债统计、raw 完整性（支持 --strict / --fail-on-new-raw / --json）
python3 "$HELPER" lint --strict

# 安全更新 index.md（仅刷新 AUTO-INDEX 标记内区域，自动提取摘要，保护手写说明与 Manifest）
python3 "$HELPER" build-index --by auto

# 多词 AND / 正则搜索（按页面密度加权排序，支持 --type / --exclude-log / --json）
python3 "$HELPER" search "YOLO11n 消融" --exclude-log
python3 "$HELPER" search "mAP.*0\.\d+" --regex --json

# 归档旧日志（按月分档、去重并保持倒序，支持 --dry-run / --threshold / --keep）
python3 "$HELPER" archive --threshold 50 --keep 15
```

## 安装

### 方式一：让 AI 自动安装（推荐）

将下面这段话发给你的 Agent（Antigravity / Claude Code / Codex / Cursor）：

> 请帮我安装跨平台项目记忆 Skill `https://github.com/wangziwei734/llm-project-wiki` 到全局 skills 目录，并在当前项目运行 `init --preset general --lang zh --inject-rules auto` 完成初始化。

### 方式二：手动安装

推荐统一安装到 `~/.agents/skills/llm-project-wiki/` 并软链到各工具的 skills 目录：

- 统一中心目录：`~/.agents/skills/llm-project-wiki/`
- Antigravity：`~/.gemini/config/skills/llm-project-wiki/`
- Claude Code：`~/.claude/skills/llm-project-wiki/`
- Codex：`~/.codex/skills/llm-project-wiki/`

## 兼容性与测试

- ✅ 纯 Markdown + `[[wikilink]]`（支持 `|别名` 与 `#标题锚点`）+ 标准单行/多行 YAML frontmatter
- ✅ 原生兼容 [Obsidian](https://obsidian.md) Graph View 与 Git 版本控制
- ✅ 向后兼容 v1 `.ai_wiki/wiki/` 布局
- 运行单元测试：`python3 -m unittest discover -s tests -v`

## License

[MIT](LICENSE)
