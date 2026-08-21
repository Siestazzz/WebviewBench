# traceextract 模块说明

> 一句话：**把 Codex、Qoder CN、Claude Code 各自格式不一的轨迹（trace）统一抽出来、洗干净、存好、留档。**
>
> 本文回答「这是什么、为什么做、做了什么、怎么做的、有哪些边界和取舍」，给作者自己复读把关、也方便跟别人讲。
> 更细的规划见 `PLAN.md`，怎么跑见 `README.md`，当前进度见仓库根的 `TRACE-MODULE-STATUS.md`。

---

## 1. 这是什么

`traceextract` 是 WebViewBench 里的一个**轨迹提取模块**，纯 Python 标准库、零第三方依赖，放在 `trace-module/traceextract/`。

它干的是一类很具体的活：WebViewBench 是一个 Agent 基准测试，免不了要跑很多种 Agent（codex、qodercn、claude…）。每跑一次，Agent 都会留下一份「轨迹」——它每一步想了什么、调了什么工具、命令的返回是什么。问题是这些轨迹**各放一处、格式各异、可读性还天差地别**。这个模块就负责把它们统一收编。

它的定位是「管道工」，不是「分析师」：它只负责把轨迹**抽出来、归一化、存起来、留个底**，不做任何解读、打分、对比。

---

## 2. 为什么需要它

不同 Agent 的轨迹现状（已实地核实）：

| Agent | 轨迹在哪 | 格式 | 可读性 |
|---|---|---|---|
| codex（CLI `--json`） | console + native rollout | JSONL | 工具流加公开的 reasoning summary；prompt 单独捕获 |
| qodercn（CLI `qoderclicn`） | `logs/qoder-state/`（多文件） | 明文 JSONL，带时间戳 | 事件流可读，但**模型"心里话"和工具 stdout 全文被文件权限锁进 `projects/`** |
| claude（CLI `stream-json`） | `logs/agent-console.log` | JSONL | thinking/text/tool/result 与 usage 可统一解析 |

两个直接后果：

1. **没有统一入口**：想看某个 run 的完整轨迹，得先知道它跑的是哪个 Agent、再去翻那个 Agent 特定的目录和格式。
2. **信息拿不全还容易误判**：qodercn 把最关键的"模型思考 + 最终文本 + 子 agent + 工具 stdout"锁进了 `chmod 700` 的 `projects/` 目录，从宿主机直接读不到。如果不诚实处理，很容易"以为拿到了全部、其实只拿到了动作壳子"。

所以这个模块要解决的就是：**一个入口、一套统一格式、一份可回溯的原始留档，并且诚实地告诉你拿到了多少。**

---

## 3. 它做什么：四件事

1. **提取（extract）**——针对每个 Agent，从它各自的存放位置把轨迹抽出来。好读的直接抽；难读的（qodercn）**尽力提取，并如实标注完整度**（`full` / `partial` / `summary` / `unknown`），绝不假装拿到了没有的东西。
2. **归一化（normalize）**——把五花八门的原始格式统一成一种「事件」，并做几件"润色"：
   - 统一成 `CanonicalEvent`（见 §5）；
   - 补时间戳（有的源没有）；
   - 去重（不同来源可能重复上报同一件事）；
   - 配对 `tool_call ↔ tool_result`（让读 tool_call 的人直接看到结果）；
   - 脱敏（打码 API key / token 等）。
3. **存储（store）**——存成 **JSONL + SQLite 索引**，幂等：源没变就跳过，源变了就整体重建（不残留半新半旧的数据）。
4. **原始存档（archive）**——把原始 raw 数据**逐字节原样复制 + 记 sha256**，让每条归一化事件都能跳回原文。归一化如果出了 bug，能回溯、能重跑。

---

## 4. 它不做什么（明确的边界）

按需求砍掉、明确不做的：

- ❌ **分析**（失败归类、找原因…）——那是别人在导出的轨迹上再做的事。
- ❌ **评测层**（打分、per-provider 指标）。
- ❌ **对比**（两个 run 并排 diff）。
- ❌ **漂亮的轨迹视图 / dump 命令**。

一句话：模块是"管道工"，负责抽、洗、存、留档，不做"解读"。

---

## 5. 核心概念

**trace / 轨迹**：一个 Agent 从头到尾的完整轨迹。
**session / run**：一次完整的 Agent 会话（对应一次 benchmark run）。
**event / 事件**：轨迹的最小单位（一条推理、一次工具调用…）。

**`CanonicalEvent` —— 统一事件格式**，所有 Agent 的原始事件最终都变成它：

| 字段 | 含义 |
|---|---|
| `session_id` | 属于哪个会话 |
| `source` | 来自哪个 Agent（`codex` / `qodercn` / …） |
| `source_ref` | 原始出处（存档文件 + 行号 + 原生 id），用于"跳回原文" |
| `kind` | 事件类型：`user_message` / `assistant_message` / `reasoning` / `tool_call` / `tool_result` / `observation` / `lifecycle` |
| `role` | user / assistant / system / tool |
| `name` | 工具/动作名（如 `command_execution`、`Bash`） |
| `call_id` | 调用 id，用于配对 `tool_call ↔ tool_result` |
| `input` / `output` | 输入 / 输出（已脱敏） |
| `status` | success / failed / unknown / … |
| `ts` / `seq` | 时间戳 / 会话内序号 |
| `native` | 原始事件原文（脱敏后仍尽量保留完整） |
| `warnings` | 提取时的诚实提示 |

**adapter**：一个 Agent 一个「转换器」，负责 `discover`（找会话）+ `extract`（解析成事件）。新增 Agent 只需写一个 adapter 并 `@register`。

**完整度（completeness）**：`full` / `partial` / `summary` / `unknown`，贯穿整条管线——这是本模块的"诚实信号"。

---

## 6. 架构与数据流

```
输入：某个 Agent 的轨迹（在它自己的固定位置）
                │
                ▼
   【采集层】一个 Agent = 一个 adapter（永远只读）
        codex ─┐
        qodercn ─┼─► discover(找会话) + extract(解析成事件)
        claude… ─┘     难读的 agent：尽力提取 + 标注完整度
                │
                ▼ 统一成 CanonicalEvent
   【归一化层】补时间戳 · 去重 · 配对 tool_call/result · 脱敏 · 标完整度
                │
        ┌───────┴────────┐
        ▼                ▼
   【存储】          【原始存档】
   JSONL+SQLite      raw 原样复制 + sha256
   幂等重建          每条事件可跳回原文
```

一次完整的 `extract` 走的管线是：

```
discover → extract → normalize → store + archive
```

对每个 session：先算源文件的内容哈希；**没变就跳过**（幂等），变了就重新解析 → 归一化 → 覆盖写 JSONL + 先删后插 SQLite → 重新存 raw。

---

## 7. 三个 Agent 分别怎么处理

### codex（简单，好读）

- 源：`agent-console.log`（`--json` 输出的 JSONL 事件流）。
- 解析：`thread.started` / `turn.started` / `turn.completed`（带 token 用量）+ `item.*`（`agent_message` / `command_execution` / `file_change`）。
- 两个诚实的点：**没有时间戳**（如实标 warning，可用 `--wall-clock-start` 合成）；**没有显式 user prompt**（任务 prompt 在 benchmark 的 manifest 里）。
- 完整度：`full`。

### qodercn（复杂，故意难读）

轨迹拆在两处，是**同一个对话的两个视图**：

1. `logs/sessions/…/segments/*.jsonl` —— 运行时事件流：每行带 `ts`+`seq`，有 `tool_call_id`，**富在结果**（exit code / status / output_length），但**没有模型文本、没有工具 stdout 正文**。
2. `projects/**/*.jsonl` —— 持久化对话：`user`/`assistant` 消息，`content` 块含 `thinking` / `text` / `tool_use` / `tool_result`，**富在内容**（推理、最终文本、完整工具输入和 stdout 全文），但没有 exit-code 元数据。

处理策略：

- 两个视图的 `tool_call_id` 完全一致（实测 62/62），所以能**按 call_id 干净合并**：`projects/` 为主源、segments 的结果元数据（exit_code/status）补进去。
- `projects/` 常被 `chmod 700`（容器 uid 持有），宿主机读不到 → 完整度退化为 **partial**（只有"动作"，没有"心里话"和 stdout 全文）。
- 已改 `agent-docker/entrypoint.sh`：qoder 退出后 `chmod -R a+rX …/projects …/tasks`，让**新跑的 run** 解锁 `projects/` → 完整度 **full**。

### Claude Code

- 源：`--output-format stream-json --verbose` 的 console JSONL。
- `assistant`/`user` content block 映射为 thinking、text、tool_use、tool_result；
  `tool_progress`、system 生命周期、terminal result、usage 原样保留。
- terminal result 缺失时标为 `partial`；未知事件保留为 observation/lifecycle。

---

## 8. 关键设计决策（这几个是"把关"重点）

1. **完整度诚实标注**。这是模块的灵魂：拿到多少标多少，拿不到就 `partial`，绝不假装。因为我们是从**第三方 Agent 的日志里事后抽**，只能"从外面观察"。
2. **raw 存档不脱敏**。为了保证 sha256 能逐字节回溯、能重跑，raw 就是原文，不脱敏、不加工；脱敏只发生在归一化事件（`input`/`output`/`native`）里。代价：raw 目录要按敏感数据做访问控制。
3. **存储幂等，而非累积**。源没变 → 跳过；源变了 → 整体重建归一化产物（JSONL 覆盖写 + SQLite 先删后插）。真正"不可变的历史"由 raw 存档承担，归一化产物是可重建的派生数据，不堆多版本。
4. **一个 Agent 一个 adapter，可插拔**。加 claude 等新 Agent 只需写一个继承 `BaseAdapter` 的类 + `@register`，不用动核心管线。
5. **纯标准库、零依赖**。只有 `sqlite3`/`json`/`dataclasses` 等标准库，装都不用装就能跑。
6. **永远只读原始日志**。adapter 只读不写，raw 存档是"复制"不是"移动"。

---

## 9. 诚实边界 / 已知限制

1. **qodercn 完整度分两档**：
   - `projects/` **可读**（新 run，entrypoint 已 chmod）→ `full`，含 reasoning / 文本 / tool_use / tool_result（带 stdout 全文）。
   - `projects/` **不可读**（旧 run，仍 700）→ `partial`，只有 segments 视图的"动作"，没有"心里话"和 stdout 全文。
   - 已有 7 个旧 run 的 `projects/` 仍是 700，要补 full 需重跑或手动 chmod。
2. **注意区分两个 qoder 产品**：本 benchmark 用的是 **CLI `qoderclicn`**（会话存 `projects/`，JSONL，无 SQLite）；网上常说的 `%APPDATA%\QoderWork CN\data\agents.db` 是**桌面 GUI 版**的 SQLite，两者不是一回事。
3. **raw 存档含凭据**：因为不脱敏，raw 目录要当敏感数据处理。

---

## 10. 现状与下一步

**现状（三 Agent 版本）**：

- 已适配 **codex + qodercn + claude**，接口可插拔。
- 单元/集成测试 **25 个全绿**；真实 Qoder 与 Claude run 完整提取并通过幂等、哈希、权限和脱敏检查。
- Codex 在当前网络路径受地区 403/直连超时影响，其失败轨迹保留并诚实标为 `partial`。

**下一步（按优先级，均不依赖重新跑 benchmark）**：

1. 在可访问 OpenAI API 的网络路径上补跑一次 Codex 成功样本。
2. 跨源关联：agent trace ↔ benchmark 的 `control-api.jsonl` 生命周期事件。
