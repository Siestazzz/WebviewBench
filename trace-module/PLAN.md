# Trace 模块规划

> 本文档是「轨迹（Trace）提取模块」的完整规划。目标是先把需求对齐，再动手写代码。
> 阅读方式：按顺序读即可；第 8 节是需要你拍板/补充的问题清单。
>
> 关联目录：本文档和后续所有 trace 相关代码/文档，都放在 `trace-module/` 这个文件夹里。
>
> 版本：v0.5（需求已对齐 + P1 已实现并验收；2026-08-16 自检加固：存储语义定为「幂等重建」并修 4 个正确性 bug，详见 §8.4 / §9）

---

## 0. 背景：为什么要这个模块

我们的 **WebViewBench** 是一个 Agent 基准测试，免不了要跑很多种 Agent——codex、claude、qoder 等等。每种 Agent 都会产生自己的轨迹（trace/trajectory），记录它每一步想了什么、调了什么。

问题是：**这些 trace 的存放位置和格式各不相同，而且不一致**。

- 有的 agent 的 trace 很省心：就放在固定的文件夹里，明文、好读。
- 有的则故意藏得很深、很难读（典型如 qoder，可能涉及模型设计等隐私，不想被人轻易读取）。

现在是开源时代，这种不一致性需要统一。**所以我们需要一个模块：不管来的是哪个 agent，都能把它的 trace 抽出来，做一点"润色"（统一格式、append-only、补时间戳、脱敏），存下来；同时把原始 raw 数据原样保留做存档，免得后续处理出错无法回溯。**

一句话：**做一个"agent 感知的 trace 提取 + 归一化 + 存储 + 存档"模块。**

---

## 1. 现状：不同 agent 的 trace 长什么样（已实地核查 2026-08-15）

我去 `.state/runs/` 和 `agent-docker/runs/` 实地看了真实 trace 文件（只读，未改任何文件），结论如下。

| agent | trace 实际在哪 | 格式 | 可读性 |
|---|---|---|---|
| codex（CLI） | benchmark 里 = `logs/agent-console.log`（`--json` 输出）；宿主机原生 = `~/.codex/logs_2.sqlite` + `history.jsonl` | JSONL 事件流（结构化） | ✅ 好读、结构清晰 |
| qodercn（CLI `qoderclicn`） | benchmark 里 = `logs/qoder-state/**`（多文件）；`agent-console.log` 只是 `--print` 的最终总结 | 明文 JSONL，带时间戳 | ✅ 事件流可读，但 `projects/`（模型文本/子 agent）被权限锁 → `partial`（见 §1.2） |
| claude（**预留，非首批**） | — | — | — |

### 1.1 codex 的 trace（已确认）

- `agent-console.log` 是 `--json` 的 JSONL 事件流，事件类型：
  - 外层：`thread.started` / `turn.started` / `turn.completed`
  - item：`agent_message`（模型的话）、`command_execution`（shell 命令 + 聚合输出 + 退出码 + status）、`file_change`（改文件）
- `turn.completed` 里带 **token 用量**（`input_tokens` / `cached_input_tokens` / `output_tokens` / `reasoning_output_tokens`）——额外福利。
- **没有时间戳**（已确认 grep 为 0）；开头有一行 stderr 噪音 `Reading additional input from stdin...`，解析时要跳过。
- 注意：`command_execution` 会先 `item.started` 再 `item.completed` 各出现一次（`agent_message` / `file_change` 只有 `completed`），adapter 需去重/配对。
- 宿主机 `~/.codex/logs_2.sqlite` 的 `logs` 表是 codex 内部的调试日志（ts/level/target/thread_id…），`history.jsonl` 是会话级 user prompt。**对 benchmark 来说，`agent-console.log` 就够，不需要读宿主机。**

### 1.2 qodercn 的 trace（已确认，纠正之前的猜测）

**结论：不是加密，而是"明文 JSONL + 部分目录用文件权限锁起来"。**（2026-08-15 二次实地核查，**修正了本小节早期版本的一个错误**：早前误以为 `projects/` 可读、大头在 subagents；实际上 `projects/` 被 `chmod 700` 锁住，宿主机读不了。）

- `agent-console.log`（`--print`）只有**最终总结**，没有过程——光看它等于没轨迹。
- 真正能读到的轨迹在 `logs/qoder-state/` 的这几处：
  - `logs/runs/<ts>/manifest.json` —— 运行元数据（`run_id` / `started_at` / `pid` / `cli_version` / `cwd` / `project_id`），且 `argv` 最后一项是**完整任务 prompt**。
  - `logs/sessions/<project>/<session>/segments/*.jsonl` —— **可读的富事件流**（样本 403 行）：每行带 `ts` + `seq`，含 `tool.requested`（完整 tool args）、`tool.execution.finished`（status / text_chars）、`tool.shell.finished`（exit_code / output_path）、`turn.started` / `model.request.*` / `loop.iteration.*` 等结构，靠 `tool_call_id` 配对。
  - `logs/runs/<ts>/qodercli.log` —— 文本日志，本质是上面 segment 事件的镜像 + 进程启动日志，冗余。
- **`projects/`（模型思考/最终文本 + 子 agent 轨迹）是 `chmod 700`、容器 uid 持有，宿主机读不了** → 从宿主机只能拿到"动作"，拿不到"心里话"。
- **工具 stdout 全文也不在 qoder-state 里**：`tool.shell.finished` 只给 `output_path`（指向容器 `/tmp` 的瞬时文件）和 `output_length`，没有正文 → 只有 length / status / exit_code 可恢复。

**"难读"的真相**：不是加密，而是 ① 模型文本 + 子 agent 被锁进 `projects/`（文件权限）；② 工具 stdout 是瞬时的、不在存档里；③ 目录用 UUID/时间戳命名、schema 私有无文档。**这正是 trace 模块要解决的结构复杂性——对应 adapter 把完整度标成 `partial`。**

### 1.3 参考原型 agent-log-import

你已经放在 worktree 里的 `agent-log-import/` 项目，本质就是这个模块的**原型**——7 个 adapter（ChatGPT/Claude/DuMate/Qoder/QoderWorkCN/Trae/WorkBuddy）、统一事件模型 `CanonicalEvent`、去重 + turn/step 归一化、"读 SQLite 用只读快照"等细节。**但它针对桌面 GUI 版 agent App，不覆盖我们 benchmark 的 CLI agent（codex `--json`、qodercn `qoderclicn`）。** 所以我们的工作：**借鉴它的 adapter 模式 + CanonicalEvent，做面向 CLI agent 的版本。**

---

## 2. 目标：模块要做什么（就四件事）

1. **提取** —— 针对不同 agent，从它各自的存放位置把 trace 抽出来。好读的直接抽；难读的（如 qoder）**尽力提取，并如实标注提取完整度**（`full` / `partial` / `summary` / `unknown`），绝不假装拿到了没有的东西。
2. **归一化（润色）** —— 把五花八门的原始格式统一成一种「事件」格式，并做这些润色：
   - append-only（只追加，不覆盖）
   - 补统一时间戳（有的源没有）
   - 去重（不同源可能重复上报同一件事）
   - 配对 `tool_call ↔ tool_result`
   - 脱敏（打码 API key / token 等）
3. **存储** —— 存归一化后的 trace，方便后续任何工具/人读取。
4. **原始存档** —— 把原始 raw 数据**原样保留**（带 sha256 校验和），并让每条归一化事件都能跳回对应的原始出处。这样归一化如果出了 bug，能回溯、能重跑。

**明确不做的事**（按你的要求删掉的）：
- ❌ 分析（失败归类、找原因……）——那是你/未来别的工具在导出的 trace 上做，不是本模块的职责。
- ❌ 评测层（打分、per-provider 指标）。
- ❌ 对比（两个 run 并排 diff）。
- ❌ 漂亮的轨迹视图 / dump 命令 —— 都不做。

> 小结：模块是"管道工"——负责把各种 agent 的 trace 抽出来、洗干净、存好、留档，不做"解读"。

---

## 3. 借鉴：DeepSeek Harness 和 agent-log-import

### 3.1 借鉴 DeepSeek Harness 什么（只抄可观测性范式，不抄插件内核）

| 理念 | 我们怎么用 | 要不要 |
|---|---|---|
| append-only 单一事件流 | 归一化后的事件只追加不覆盖，作为唯一事实来源 | ✅ 核心 |
| 保留"原始事件流，而非美化摘要" | 每条事件保留原始出处，不丢信息 | ✅ 核心 |
| 按来源追溯 | 每条事件带 `source_ref`（原始文件 + 位置），可跳回原文 | ✅ 核心 |
| secret 脱敏 | 入库前打码 | ✅ 必须 |
| "万物皆插件" Cordis 内核 / 热插拔 / 多运行模式 | 这是 harness 扩展性设计，与我们无关 | ❌ 不抄 |

**一个必须记住的区别**：DSH 的轨迹是"一等公民"（事件在它自己进程里产生）；我们是**事后从第三方 agent 的日志里抽**，只能"从外面观察"。所以"提取完整度"这个概念对我们特别重要——拿不到就是拿不到，要诚实标注。

### 3.2 借鉴 agent-log-import 什么

它就是我们的"近亲原型"，直接可抄的点：

- **一个 agent 一个 adapter** 的接口设计（`discover` + `extract`）。
- **统一事件模型** `CanonicalEvent`（kind / role / name / callId / input / output / status / nativeType / timestamp / sequence）。
- **完整度分级**（`full` / `partial` / `summary` / `unknown`）+ 每步带 `warnings`。
- **只读快照**读 SQLite、**sha256 留档**源文件。
- **去重 + turn/step 归一化**。

我们要在它基础上补的：**面向 CLI agent 的 adapter（codex `--json`、qoder `qoderclicn`）、统一时间戳处理、append-only 存储、以及正式的 raw 存档。**

---

## 4. 架构（框图）

### 4.1 现状：各 agent 的 trace 各放一处、格式各异、有的还藏起来

```
        codex（明文 JSONL）        qoder（故意难读/隐私）        claude / …（各有各的）
              │                           │                          │
              └──────────────┬────────────┴────────────┬─────────────┘
                             │  位置不同、格式不同、可读性不同
                             ▼
                    没有统一入口，无法"一键提取所有 agent 的 trace"
```

### 4.2 目标：一个 agent 一个 adapter，统一抽出 + 归一化 + 存档

```
  ┌────────────────────────────────────────────────────────────────┐
  │ 输入：某个 agent 的 trace（存在它自己的固定位置）                │
  └──────────────────────────────┬─────────────────────────────────┘
                                 │  按 agent 身份选择 adapter
  ┌──────────────────────────────▼─────────────────────────────────┐
  │ 【采集层】一个 agent = 一个 adapter（永远只读，不破坏原文件）     │
  │                                                               │
  │   codex adapter  ─┐                                           │
  │   qodercn adapter ─┼─► 发现(discover) + 提取(extract)          │
  │   claude adapter ─┤    难读的 agent 尽力提取 + 标注完整度        │
  │   ...（可扩展）   ─┘                                           │
  └──────────────────────────────┬─────────────────────────────────┘
                                 │
                                 ▼  统一成 CanonicalEvent
  ┌────────────────────────────────────────────────────────────────┐
  │ 【归一化层】append-only · 补时间戳 · 去重 · 配对 tool_call/result │
  │            · 脱敏 · 标注完整度                                  │
  └──────────────────────────────┬─────────────────────────────────┘
                                 │
                    ┌────────────┴────────────┐
                    ▼                         ▼
  ┌──────────────────────────┐  ┌──────────────────────────────────┐
  │ 【存储】归一化后的 trace   │  │ 【原始存档】raw 原样保留 + sha256   │
  │ JSONL+SQLite，append-only │  │ 每条事件可跳回原始出处，供回溯/重跑 │
  └──────────────────────────┘  └──────────────────────────────────┘
```

### 4.3 核心数据结构：CanonicalEvent（统一事件）

所有 agent 的原始事件，最终都变成这种「事件」。字段（与 `agent-log-import` 的 `CanonicalEvent` 对齐并稍加扩展）：

| 字段 | 含义 |
|---|---|
| `session_id` | 属于哪个会话 |
| `seq` | 会话内单调递增序号 |
| `ts` | 统一时间戳（有的源没有，归一化时补） |
| `source` | 来自哪个 agent/adapter（`codex` / `qoder` / `claude` …） |
| `source_ref` | 原始出处（存档文件的哪一行 / 原生 id），用于"跳回原文" |
| `kind` | 事件类型：`user_message` / `assistant_message` / `reasoning` / `tool_call` / `tool_result` / `approval` / `context_compaction` / `observation` / … |
| `role` | user / assistant / system / tool |
| `name` | 工具/动作名（如 `command_execution`） |
| `call_id` | 调用 id，用于配对 `tool_call ↔ tool_result` |
| `input` / `output` | 输入 / 输出（脱敏后） |
| `status` | success / blocked / failed / unknown |
| `native` | 原始事件原文（脱敏后仍尽量保留完整） |

### 4.4 一个具体例子（帮助"看见"归一化后的效果）

假设 codex 做了一次 `webviewbench replace`，归一化后某段事件流长这样：

```
seq   ts              source   kind          name                 说明
───   ──              ──────   ────          ────                 ────
12    09:00:01.2      codex    reasoning     （模型推理文本）        ← Agent 想：换一个干净设备
13    09:00:01.5      codex    tool_call     command_execution     ← 执行 `webviewbench replace`
14    09:00:02.1      control  lifecycle     api.replace           ← 平台收到，换设备
15    09:00:02.3      codex    tool_result   command_execution     ← 命令返回：新设备 generation=2
```

——原来 13（Agent 侧）和 14（平台侧）在两个文件、还各说各话；归一化后它们挨在一条时间线上，因果清楚。**这就是模块交付的核心价值，不是解读它，而是把它摆整齐、可追溯、可存档。**

---

## 5. 分阶段计划（暂不动手，仅规划）

### P0 —— 对齐需求（现在这一步）
产物：本规划文档。
完成标准：你我需求对齐，确认/补充后再开工。

### P1 —— 数据层（核心，全部精力先做对）
做：
1. `CanonicalEvent` schema 定稿；
2. adapter 框架：`discover`（支持**多候选位置**：benchmark 的 `.state/runs/<run-id>/logs/` + agent 原生目录） + `extract`（位置无关，按格式解析）；带完整度分级 + warnings；
3. 首批 adapter：**codex（CLI `--json`）** 和 **qodercn（`qoderclicn`）**；接口做成"可插拔"，后续直接加 claude 等；
4. 归一化（append-only、补时间戳、去重、tool_call↔tool_result 配对、脱敏）；
5. 存储：归一化 trace 用 **JSONL（append-only）+ SQLite 索引**；外加 **原始 raw 存档（原样 + sha256 + 来源回溯）**。

关于"来源两者都要"（问题 3）：discover 同时扫两类位置——
- **benchmark 源**（已核实，P1 主做）：`.state/runs/<run-id>/logs/`（codex 的 `agent-console.log`、qodercn 的 `qoder-state/`）；
- **agent 原生源**（后续扩展）：codex 的 `~/.codex/`（`logs_2.sqlite` + `history.jsonl`）；qodercn CLI 在本机没找到原生落盘目录（只存在于 benchmark 抓下来的 `qoder-state/`），这块位置待进一步核实。

每个 discover 出来的 session 都带 `source_path` + `source_kind`（`benchmark` / `native`），extract 对两者一视同仁。

交付：对给定 agent 的 trace，能稳定产出「归一化 trace（JSONL+SQLite）+ raw 存档」。
验收：拿一个真实 codex run 和一个真实 qodercn run，各跑一遍，能从 raw 到归一化完整还原、且每条事件能跳回原文。

（无 P2 —— 按你的意见，dump 命令、视图、评测、对比全部不做。）

---

## 6. 关键难点 & 应对（提前打招呼）

1. **结构复杂的 agent（qodercn）**。已核实：qodercn 是明文 JSONL、不加密，但轨迹分散在"主会话 + 子 agent + 分段"多文件。应对：adapter 对每个 agent 有"完整度"概念，能读到哪算哪；qodercn 需要把主会话、subagents、segments 三处拼起来才是完整轨迹。
2. **时间戳缺失/不统一**。有的源没有时间戳。应对：能补则补；补不了的按文件顺序 + 已知墙钟锚点插值。
3. **tool_call ↔ tool_result 配对**。不同源对"一次调用"表示不同，用 `call_id`/`name`/顺序配对，配不上标 `unknown`，不报错。
4. **raw 存档的完整性**。应对：存档时记 sha256 + 文件大小，重处理前先校验，防止"以为存了、其实损坏"。
5. **只读、不破坏原文件**。adapter 永远只读原始日志；raw 存档是"复制"不是"移动"。
6. **secret 脱敏**。原始日志可能含凭据，归一化和存档都要打码后再落盘。

---

## 7. 名词对照（帮助阅读）

| 名词 | 含义 |
|---|---|
| trace / trajectory | agent 从头到尾的轨迹 |
| run / session | 一次完整的 agent 会话 |
| event / 事件 | 轨迹的最小单位（一条推理、一次工具调用…） |
| adapter | 把某个 agent 的 trace 翻译成统一事件的"转换器" |
| discover / extract | 发现会话 / 提取会话（adapter 的两个动作） |
| append-only / 幂等重建 | 存储的落地语义：源未变→跳过；源变了→整体重建归一化产物（不残留旧事件）。不可变历史在 raw 存档 |
| raw 存档 | 原始数据原样保存 + 校验和，供回溯 |
| 完整度 | full / partial / summary / unknown，标注提取到了多少 |

---

## 8. 已决议（v0.2 问题清单的结论）

1. **agent 清单**：首批 = **codex + qodercn**；claude 等后续通过预留的 adapter 接口再加。✅
2. **qodercn"难读"**：明文 JSONL、不加密；难点 = `projects/` 权限锁（模型文本/子 agent 读不到）+ 工具 stdout 瞬时不在档（§1.2）。完整度标 `partial`。✅
3. **trace 来源**：**两者都要**——discover 同时扫 benchmark run 目录 + agent 原生目录（详见 §5 P1）。✅
4. **存储形态**：归一化 trace 用 **JSONL + SQLite 索引**（幂等：源未变则 skip、源变了则整体重建，不残留旧事件），外加 raw 存档。✅
5. **dump 命令**：不要；视图 / 评测 / 对比也都不做。✅

---

## 9. 实现进度（P1 已落地，2026-08-15）

代码在 `trace-module/traceextract/`（纯 Python 标准库，零依赖），已对真实 codex + qodercn run 跑通并写了测试。

| 文件 | 职责 |
|---|---|
| `events.py` | `CanonicalEvent` / `SourceRef` / `EventKind` / `Completeness` / `DiscoveredSession` / `ExtractionResult` |
| `adapters/base.py` | `BaseAdapter`（`discover` + `extract`）抽象基类 + 注册表 `get_adapter` |
| `adapters/codex.py` | 解析 `agent-console.log`（`--json`）：thread/turn 生命周期 + agent_message / command_execution / file_change，跳过 stderr 噪音 |
| `adapters/qodercn.py` | 解析 `qoder-state`：manifest（元数据 + 完整 prompt）+ segments JSONL（事件流）；检测 `projects/` 权限锁 → `partial` |
| `redact.py` | 脱敏（Bearer/API key/GitHub token/AWS/JWT/`KEY=value`） |
| `normalize.py` | 配对 tool_call↔tool_result、去重、排序、分配 `seq`、（可选）合成时间戳 |
| `store.py` | JSONL + SQLite 索引（`sessions`/`events`/`raw_files` 三表），幂等：源未变 skip、源变了整体重建 |
| `archive.py` | raw 逐字节存档 + sha256 + `manifest.json` |
| `pipeline.py` | 串联 discover→extract→normalize→store→archive，按 source 内容哈希幂等（重跑=跳过） |
| `cli.py` / `__main__.py` | `python -m traceextract discover|extract` |

验收结果（真实数据）：
- 发现 26 个 session（19 codex + 7 qodercn），全部成功提取，事件 3040 条。
- codex：`tool_call` 的 `output` 已从 `tool_result` 合并（含 `exit_code` / `aggregated_output`）；`turn.completed` 保留 token 用量；无时间戳已如实标 warning。
- qodercn：`user_message` 取到完整 prompt；`tool_call` 配到 `tool_result`（含 `exit_code` / `status`）；完整度 `partial` + 权限锁 warning。
- raw 存档 sha256 与源文件逐字节一致；重跑幂等（全部 `skipped`，JSONL 无重复行）。
- 测试 20 个全绿（含对真实文件的集成测试）：`python3 -m unittest discover tests -v`。

**两条诚实边界**（已写进 README）：
1. qodercn 只能 `partial`：模型"心里话" + 子 agent 在 `projects/`（chmod 700），工具 stdout 全文不在档。
2. raw 存档**不脱敏**（为保证 sha256 可回溯）；脱敏只在归一化事件里。raw 目录需按敏感数据做访问控制。

**后续可做（未做，按需再议）**：codex 原生源（`~/.codex/`）、加 claude adapter、跨源关联（agent trace ↔ benchmark 的 `control-api.jsonl` 生命周期）。

**关于 qodercn 的 `projects/`（补充说明，已落地）**：别人（`agent-log-import` 作者）从 `%APPDATA%\QoderWork CN\data\agents.db`（SQLite）提取的是**桌面 GUI 版**，跟本 benchmark 的 **CLI `qoderclicn`** 是两个产品——CLI 没有 SQLite，会话存 `projects/`（JSONL）。两者 JSONL 同 schema（`type`/`role`/`message`/`content`/`timestamp`）。已实施：
1. **解锁**：`agent-docker/entrypoint.sh` 让 qoder 以非 `exec` 方式跑完、退出后 `chmod -R a+rX /logs/qoder-state/projects /logs/qoder-state/tasks`，再按原退出码退出。（只对新跑的 run 生效；已有 7 个 run 的 `projects/` 仍是 700。）
2. **解析**：qodercn adapter 现在会尝试读 `projects/**/*.jsonl`，把 `thinking`/`text`/`tool_use`/`tool_result` 块解析成 reasoning / assistant_message / tool_call / tool_result，并按 `tool_call_id` 与 segments 的 `tool.execution.finished`/`tool.shell.finished` 合并 exit_code/status。`projects/` 可读 → 完整度 **full**；不可读 → 退化为 segments 视图 → **partial**。

已在真实老 run（`agent-docker/runs/20260726-185458-...`，`projects/` 可读）验收：438 事件，完整度 full，含 16 reasoning + 15 assistant_message + 62 tool_call（带 exit_code 与 stdout 全文）+ 61 tool_result。**关键事实**：`segments` 的 `tool_call_id` 与 `projects/` 的 `tool_use.id` 完全一致（62/62），故可干净合并。

**修订（2026-08-16，自检加固）**：存储语义定为「幂等重建」（源未变 skip、源变了整体重建，不残留旧事件）；修 4 个正确性 bug（codex `tool_call` 状态卡 `in_progress`、`_dedupe` 误合并不同事件、qodercn partial 缺 `exit_code`、`projects/` 元数据行 `session_id=""`）+ 若干润色（CLI 友好报错、时间戳按实际时间排序、`_synthesize_ts` 只在真正合成时推进等）。测试 13 → 20。详见 `TRACE-MODULE-STATUS.md` §八。

---

*（本文档 v0.5：需求已对齐，P1 已实现并验收，2026-08-16 已自检加固，见 §8/§9。）*
