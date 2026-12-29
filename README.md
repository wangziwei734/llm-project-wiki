# LLM Project Wiki

[English](README.en.md) | 中文

**给 AI Agent 的第二大脑**——把会话里值得留下的东西，沉淀成可复用、可审计、按需读取的长期记忆。

纯 Markdown 唯一真源 · SQLite 派生索引（FTS5 + 可选离线语义）· 提案式写回 · Antigravity / Codex / Claude Code 共享同一份 `~/.wiki-hub/`

![Demo](demo.gif)

> 上图为 v3.2 的真实 CLI 输出（合成示例库）：`brief --compact` → 混合检索 → 写回提案 → `--dry-run` 预演。

## 为什么需要它

| 没有它 | 有了它 |
| :--- | :--- |
| 会话一结束，结论留在聊天记录里，下次从头讲一遍 | `raw/` 只读存证 + `wiki/` 增量编译，热状态集中在 `hot.md` |
| 每个 Agent 各自失忆，Codex 知道的 Antigravity 不知道 | 全局 Hub `~/.wiki-hub/` 跨项目、跨 Agent 共享；三端会话雷达 `catchup` 找漏网的进展 |
| 整页 wiki 塞进上下文，噪声把答案挤到后面 | `brief --compact` + 预算化 `search`：默认 5 页、每页 2 条命中行、±1 行上下文、6000 字符上限 |
| 关键词搜不准，口语化/跨语种问题直接 0 命中 | FTS5 BM25 + 离线语义向量（`bge-small-zh`）RRF 混合检索；没装 fastembed 自动退回 FTS5 |
| 让模型“自主写记忆”不放心，怕写脏常青页 | `consolidate` 只生成 ADD / UPDATE / CONFLICT / SKIP 提案；冲突校验 + 人工确认后才 `apply` |

## 工作原理

```mermaid
flowchart TD
    S["会话 / 代码 / 实验 / 会议<br/>Antigravity · Codex · Claude Code"]
    R["raw/ 只读原始层<br/>不可变 · SHA256 存证"]
    C["consolidate 提案队列<br/>ADD / UPDATE / CONFLICT / SKIP"]
    W["wiki/ 项目层 + ~/.wiki-hub/ 全局 Hub<br/>纯 Markdown 唯一真源 SSOT"]
    D[".cache/wiki_index.db<br/>可删可重建 · FTS5 + 向量 BLOB"]
    K["Agent 上下文窗口<br/>摘要 + 页名 + 行号"]

    S -->|原始材料| R
    S -->|可复用结论| C
    R -->|ingest / distill 编译| W
    C -->|人工确认 proposals apply| W
    W -->|index 增量同步| D
    D -->|brief --compact / search 预算化输出| K
    K -.->|需要细节时按行号读原文| W
```

- **唯一真源永远是 Markdown**；SQLite 只是缓存，删掉会在下次 `index` / `search` 时重建。
- **写回不静默**：提案落在 `.cache/proposals/`（JSON + 可读 Diff），校验 `old_text` 是否仍在、数值是否冲突、`hot.md` 是否超预算。

## 核心特性（v3.2）

| 特性 | 说明 | 命令 |
| :--- | :--- | :--- |
| 双层记忆 | 项目 `wiki/` 与全局 `~/.wiki-hub/` 严格隔离，Hub 存跨项目规则、实体、算力、复用资产 | `brief --with-hub --compact` |
| 混合检索 | FTS5 BM25 + 稠密余弦 RRF（`k=25`，`min_sim=0.45`，60 天半衰期 + 访问加权）；`--mode auto\|hybrid\|fts\|semantic` | `search` |
| 上下文预算 | 默认 5 页 × 2 条按词覆盖度排序的命中行（±1 行上下文）· 6000 字符上限 · 命中行跳过 YAML frontmatter · 非状态类查询自动降权 `hot.md` | `search --context` / `--max-chars` / `--exclude-hot` |
| 安全写回 | `Extract → Conflict Check → Proposal → Apply`；Stop hook 发现「改了文件没更新 wiki」会写 `pending_distill` 并后台起草 | `consolidate` · `proposals` |
| 三端会话雷达 | 只读扫描 Antigravity / Codex / Claude Code 本地会话，找出比 `hot.md` 新的未沉淀会话 | `catchup --hub` |
| 过期审计 | 冷/过期 `topics/`（长期无链接、无命中）标记 + `hot.md` 行数/字符硬预算 | `lint --stale-days 90` |
| 轻量 Hook | `SessionStart` 一行探针（~65 token，无 wiki 目录 0 输出）、`PostToolUse` 静默增量索引、`Stop` 待沉淀记录 | `scripts/wiki_hook.py` |
| 核心零依赖 | Python 3.9+ 标准库即可运行；语义是可选项（fastembed + onnxruntime + numpy） | — |

## 30 秒上手

```bash
HELPER=~/.agents/skills/llm-project-wiki/scripts/wiki_helper.py

# 1) 初始化项目 wiki（general / ml / research 预设；zh / en 模板；可注入 SessionStart 规则）
python3 "$HELPER" init --preset research --lang zh --inject-rules auto

# 2) 需要背景时：冷启动摘要 + 预算化混合检索
python3 "$HELPER" brief --with-hub --compact
python3 "$HELPER" search "显存报错" --all-projects --exclude-log

# 3) 收尾时：把可复用结论提成提案，审阅后才应用
python3 "$HELPER" consolidate --project <project_id> --pack
python3 "$HELPER" proposals list
python3 "$HELPER" proposals apply <proposal_id> --dry-run
```

## 记忆怎么组织

```text
~/.wiki-hub/                    # 全局 Hub：跨项目长期记忆
├── 00_inbox/                   # 所有项目共用的原始投递口（摄入后 --done 重命名）
├── 01_brain/                   # 规则 rules/ · 实体 entities/ · 复盘 topics/ · sources/
├── 02_projects/<id>/project.md # 项目索引卡（source_path 指回项目目录）
└── .cache/wiki_index.db        # 派生缓存（不入 Git）

<project>/
├── raw/                        # Layer 1 不可变原始资料（只读，manifest 记 SHA256）
├── wiki/                       # Layer 2 AI 增量编译的 Markdown
│   ├── hot.md                  # 唯一实时事实源（SSOT，≤150 行 / ≤4500 字符）
│   ├── purpose.md              # 目标与红线
│   ├── index.md                # 导航（AUTO-INDEX 保护区）+ Manifest
│   ├── sources/ entities/ decisions/ topics/ log.md
│   └── archive/                # 按月归档的旧日志
└── AGENTS.md / CLAUDE.md       # Layer 3 冷启动引导（可选注入）
```

对应 Agent Memory 的三类记忆：

| 记忆类型 | 在这里是什么 |
| :--- | :--- |
| Semantic（事实 / 规则） | `topics/`、`rules/`、`entities/`、`decisions/`、`project.md` |
| Episodic（事件 / 来源） | `raw/`、`sources/`、`log.md`、`pending_distill` |
| Procedural（流程 / 工作流） | `SKILL.md`、各类 playbook / skill、`scripts/` |

## CLI 速查

### 冷启动与检索

```bash
python3 "$HELPER" brief --with-hub --compact            # 元信息 + hot.md（去 frontmatter / 快捷跳转）
python3 "$HELPER" brief --hub --project <project_id>    # 项目卡 + 本地 hot.md 联动（带漂移提示）
python3 "$HELPER" search "显存报错" --all-projects --exclude-log     # 默认 hybrid；5 页 / 2 条 / ±1 行 / 6000 字符
python3 "$HELPER" search "引言 怎么写" --hub --mode fts              # 强制纯词法
python3 "$HELPER" search "quantum entanglement" --mode semantic      # 纯语义（需要向量）
python3 "$HELPER" search "消融" --project <project_id> --include-sessions   # 同时搜三端近期会话标题
python3 "$HELPER" search "mAP.*0\.\d+" --regex --json                # 正则 / 机器可读
python3 "$HELPER" today --hub                           # 本周 Top 3 + 算力锁 + inbox 待处理
```

`search` 上下文预算参数（都可在命令行覆写）：

| 参数 | 默认 | 作用 |
| :--- | :---: | :--- |
| `--max-results` | 5 | 最多返回页数（0 = 不限） |
| `--max-snippets` | 2 | 每页最多命中行数（按 query 词覆盖度排序） |
| `--context` | 1 | 命中行前后各打印几行（0 = 只看命中行） |
| `--max-chars` | 6000 | 文本输出总字符上限（0 = 不限） |
| `--exclude-hot` / `--include-hot` | auto | 状态类查询保留 `hot.md` 权重；其他查询降权，可用参数强制 |
| `--min-sim` | 0.45 | 语义相似度门槛 |
| `--mode` | auto | `auto` 有向量走混合，否则 FTS5；可强制 `hybrid` / `fts` / `semantic` |

### 索引与语义

```bash
python3 "$HELPER" index --all-projects                  # 增量同步 FTS5（按 mtime/size）
python3 "$HELPER" index --all-projects --semantic       # 同时增量同步离线语义向量（chunk content_hash 复用）
python3 "$HELPER" index --all-projects --rebuild        # 删缓存重建
```

语义模型默认 `BAAI/bge-small-zh-v1.5`（512 维，ONNX 本地推理，约 90 MB 缓存）。依赖装在技能目录 `.venv`（`fastembed` + `onnxruntime`）或 `pip install .[semantic]`；`wiki_semantic.py` 会自动挂载技能 `.venv`，**没装就自动回退纯 FTS5**。

### 写回与整合提案

```bash
python3 "$HELPER" consolidate --project <id> --pack      # 打包未沉淀会话 / hook 记录 / git 改动给 Agent 分析
python3 "$HELPER" consolidate --project <id> --draft     # 零 API 确定性草案
python3 "$HELPER" consolidate --project <id> --llm       # 可选：调用已配置的 OpenAI 兼容端点抽取
python3 "$HELPER" consolidate --project <id> --submit -  # Agent 提交 JSON 提案（经 old_text / 数值冲突 / hot 预算校验）
python3 "$HELPER" proposals list                         # 待审列表
python3 "$HELPER" proposals show <id>                    # Diff 详情
python3 "$HELPER" proposals apply <id> --dry-run         # 预演（默认拦截 CONFLICT）
python3 "$HELPER" proposals apply <id>                   # 正式合入并记 log
```

`SKILL.md` 里还定义了**任务收尾写回协议**：阶段结束、有可复用结论时，Agent 主动跑 `consolidate --pack` → 提炼 1–3 条提案 → 展示 diff 等确认，不等用户说“沉淀”。

### 素材摄入与维护

```bash
python3 "$HELPER" check-raw                              # 未摄入 / 哈希变化 / 缺失的 raw 文件
python3 "$HELPER" mark-ingested raw/notes.docx --source 2026-12-07_meeting   # 记 SHA256/MD5 进 manifest + index
python3 "$HELPER" log distill "更新消融结果" --files "[[hot]]" --summary "记录最新指标"
python3 "$HELPER" lint --strict                          # 死链 / 孤立页 / 预算 / raw 同步 / 冷记忆
python3 "$HELPER" lint --hub --stale-days 90 --fail-on-stale   # 冷/过期记忆审计
python3 "$HELPER" build-index --by auto                  # 刷新 index.md 的 AUTO-INDEX 区块
python3 "$HELPER" archive --threshold 50 --keep 15       # 按月归档旧 log 条目
python3 "$HELPER" catchup --hub --days 14                # 三端未沉淀会话雷达
```

## 安装

### 方式一：让 AI 自动安装（推荐）

把下面这段发给你的 Agent（Antigravity / Codex / Claude Code）：

> 请帮我安装 `https://github.com/wangziwei734/llm-project-wiki` 到全局 skills 目录，在当前项目运行 `init --preset general --lang zh --inject-rules auto`，并把 `scripts/wiki_hook.py` 配成 SessionStart / PostToolUse / Stop 三个生命周期 hook。

### 方式二：手动安装

```bash
git clone https://github.com/wangziwei734/llm-project-wiki ~/.agents/skills/llm-project-wiki
# 按需软链到各 Agent 的 skills 目录：
#   ~/.codex/skills/llm-project-wiki
#   ~/.claude/skills/llm-project-wiki
#   ~/.gemini/config/skills/llm-project-wiki
```

可选语义依赖（不装也能用，只是语义路回退 FTS5）：

```bash
cd ~/.agents/skills/llm-project-wiki
python3 -m venv .venv && .venv/bin/pip install ".[semantic]"
```

### 可选：生命周期 Hook

`scripts/wiki_hook.py <agent> <event>`（stdin 传 JSON payload，unknown 失败一律 fail-open）：

| 事件 | 行为 | 输出 token |
| :--- | :--- | :---: |
| `SessionStart` | 仅在带 wiki 的目录注入一行提示（含 pending / proposals 计数、检索命令） | ~65 |
| `PostToolUse` | 检测到 wiki Markdown 被改 → debounce 后后台 `index --all-projects` | 0 |
| `Stop` | 项目文件改了但 wiki 没动 → 记 `pending_distill`，debounce 后后台 `consolidate --draft` | 0 |

## 设计参考

- Andrej Karpathy 的 **LLM Wiki**：`raw/` 只读 → `wiki/` 编译的极简思路。
- DeepLearning.AI **Agent Memory: Building Memory-Aware Agents**（Oracle）：记忆分层、Memory Manager、写回循环。
- DeepLearning.AI **Context Engineering**（Chroma）：Context Rot、把工具输出做成预算化的检索结果（pruning / compaction / scratchpad）。

## 兼容性与测试

- ✅ 纯 Markdown + `[[wikilink]]`（`|别名`、`#标题锚点`）+ 标准 YAML frontmatter
- ✅ 兼容 [Obsidian](https://obsidian.md) Graph View 与 Git
- ✅ 向后兼容 v1 `.ai_wiki/wiki/` 布局
- 测试：`python3 -m unittest discover -s tests -v`（27 项：CLI、双端联动、FTS5、语义 RRF、提案队列，以及上下文预算与 snippet 排序）

## License

[MIT](LICENSE)
