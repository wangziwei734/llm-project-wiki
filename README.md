# LLM Project Wiki (v3.2)

[English](README.en.md) | 中文

**双层纯 Markdown 真源 + SQLite FTS5 / 离线语义混合检索的跨平台 Agent 记忆引擎**——将「代码/实验动态蒸馏」、**Andrej Karpathy LLM Wiki（`raw/` 只读层 → `wiki/` 增量编译）**、**Global Hub 全局大脑（`~/.wiki-hub/`）** 与 **安全的写回/整合提案队列** 合为一体，原生支持 Antigravity、Codex、Claude Code 三端会话雷达与轻量生命周期 Hook。

![Demo](demo.gif)

## 💡 核心架构（v3.2 双层混合记忆 + 派生索引）

1. **Markdown 唯一真源（SSOT）+ 可重建 SQLite FTS5 派生索引**：所有知识仍以纯 Markdown + Git 维护（可读、可 diff、兼容 Obsidian）；在此之上自动维护 `~/.wiki-hub/.cache/wiki_index.db`（或 `<project>/.wiki_cache/wiki_index.db`，`trigram` 分词 + BM25 + 中文疑问停用词软匹配兜底，毫秒级增量刷新，删除后 <100 ms 自动重建，不入 Git）。
2. **双层架构（Global Hub + Project Wiki）**：Global Hub（`~/.wiki-hub/`）沉淀跨项目共性规则、实体档案、共享算力锁、方法卡与个人复用资产；各项目 `wiki/` 保持严格隔离；`brief --hub --project <id>` 自动联动读取项目本地 `wiki/hot.md` 并提示双源时间漂移。
3. **混合检索（FTS5 + 可选离线语义）**：`scripts/wiki_semantic.py` 按 H1–H4 标题分块（`page_chunks`），用本地 `fastembed` + `BAAI/bge-small-zh-v1.5`（512 维）编码 chunk 并以 float32 BLOB 存入 SQLite；`search` 走 FTS5 BM25 与稠密余弦的 RRF 融合（含时效衰减与访问加权）。语义依赖装在技能目录 `.venv`（`fastembed` + `onnxruntime`），未安装时自动回退纯 FTS5，核心仍零强依赖。
4. **安全写回与后台整合（Proposals）**：`scripts/wiki_consolidate.py` 实现 `Extract → Conflict Check → Proposal → Apply`：Stop hook 在「改了项目文件却没更新 wiki」时记录 `pending_distill` 并后台生成草案；`ADD / UPDATE / CONFLICT / SKIP` 提案存 `.cache/proposals/`（JSON + 可读 Diff），经 `old_text`、数值冲突、`hot.md` 预算校验并由人工确认后才 `proposals apply`，绝不静默改常青页。`SKILL.md` 另定义任务/阶段收尾的写回协议（`consolidate --pack` → 提案 → 审阅）。
5. **三端未沉淀会话雷达（`catchup`）与轻量 Hook**：只读扫描 Antigravity / Codex / Claude Code 本地会话库，自动找出上次 `hot.md` 更新之后新产生但尚未 `distill` 的会话；配套可选轻量 3-Hook（`scripts/wiki_hook.py`）：`SessionStart` 1 行探针（≤60 tok，无 wiki 目录 0 开销）、`PostToolUse` 写后静默刷新索引、`Stop` 静默记录待沉淀线索。
6. **上下文预算化检索（L0/L1/L2）+ 核心零依赖**：核心纯 Python 3.9+ 标准库运行；`search` 默认 5 页 × 2 条按词覆盖度排序的命中行（±1 行上下文、6000 字符上限；`--context` / `--max-chars` / `--exclude-hot` / `--include-hot` 可调），非状态类查询自动降权 `hot.md`；`brief --compact` 去 frontmatter 与快捷跳转段落；`hot.md` 行数/字符数硬预算防上下文膨胀。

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

核心零依赖（Python 3.9+ 标准库即可运行）；可选语义检索需要 `fastembed` + `numpy`（`pip install .[semantic]`，或使用技能目录自带的 `.venv`，缺失时自动回退 FTS5）。支持直接运行脚本或通过 `uv tool install .` / `pipx install .` 安装为全局命令 `llm-wiki`：

```bash
HELPER=~/.agents/skills/llm-project-wiki/scripts/wiki_helper.py

# 初始化（支持 general / ml / research 预设、zh / en 模板、显式/隐藏布局、冷启动规则注入）
python3 "$HELPER" init --preset ml --lang zh --inject-rules auto

# 一键冷启动摘要包（推荐 --compact 省 ~50% 上下文；--with-hub 联动全局大脑；--project 动态联动并检测双源漂移）
python3 "$HELPER" brief --with-hub --compact
python3 "$HELPER" brief --hub --compact --project <project_id>

# 增量构建/同步 SQLite FTS5 (trigram) 派生索引（支持跨所有已注册项目）
python3 "$HELPER" index --all-projects
python3 "$HELPER" index --all-projects --semantic     # 同时增量同步本地离线语义向量

# 跨项目混合检索（FTS5 + 离线语义 RRF；默认 5 页 / 每页 2 条命中行 / ±1 行上下文 / 6000 字符上限）
python3 "$HELPER" search "引言 怎么写" --all-projects --exclude-log --max-results 5
python3 "$HELPER" search "显存报错" --all-projects --exclude-log --mode fts   # 强制纯词法
python3 "$HELPER" search "消融" --project <project_id> --include-sessions
python3 "$HELPER" search "mAP.*0\.\d+" --regex --json

# 收尾写回 / 后台整合提案（只写 .cache/proposals/，人工确认后才 apply）
python3 "$HELPER" consolidate --project <project_id> --pack
python3 "$HELPER" proposals list
python3 "$HELPER" proposals apply <proposal_id> --dry-run

# 三端未沉淀会话雷达（对比 Antigravity / Codex / Claude Code 会话与各项目 hot.md 更新时间）
python3 "$HELPER" catchup --hub --days 14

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
