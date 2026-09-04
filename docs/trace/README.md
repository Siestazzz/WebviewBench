# traceextract — 轨迹提取 / 归一化 / 存储 / 存档

把不同 agent（codex、qodercn、claude）各自格式不一的 trace 抽出来，
统一成一种「事件」格式，做一点润色（脱敏、配对、补时间戳、去重），存成
**JSONL + SQLite 索引**（幂等：源未变则跳过、源变了则整体重建），并把原始 raw 数据**原样存档 + sha256**。

只做「管道工」，不做解读：不分析、不评测、不对比、不做漂亮视图。

完整规划见同目录 [`PLAN.md`](PLAN.md)，模块定位与边界见
[`OVERVIEW.md`](OVERVIEW.md)。

## 现状（已对真实文件核实 2026-08-15）

| agent | 来源 | 可读性 | 完整度 |
|---|---|---|---|
| codex（`--json`） | console JSONL + `codex-state/sessions/**/rollout-*.jsonl` | 工具流、prompt、native messages 与公开 reasoning summary | full |
| qodercn（`qoderclicn`） | `logs/qoder-state/logs/sessions/…/segments/*.jsonl` + `projects/**/*.jsonl` | segments 好读；`projects/`（模型文本/子 agent/工具 stdout）在锁权限目录里 | full（`projects/` 可读时）→ partial（锁时） |
| claude（`stream-json`） | `logs/agent-console.log` | system/assistant/user/tool_progress/result；含 CLI 暴露的 thinking | full（有 terminal result） |

## 目录结构

```
docs/trace/
  PLAN.md            # 规划文档
  OVERVIEW.md        # 模块定位、架构与边界
  README.md          # 本文件

trace-module/
  pyproject.toml     # 可选 pip install -e
  traceextract/      # 包
    events.py        # CanonicalEvent / SourceRef / Completeness …
    adapters/        # 一个 agent 一个 adapter（codex + qodercn + claude）
    redact.py        # 脱敏
    normalize.py     # 配对 / 去重 / 排序 / seq
    store.py         # JSONL + SQLite 索引（幂等重建）
    archive.py       # raw 存档 + sha256
    pipeline.py      # discover→extract→normalize→store→archive
    cli.py           # 命令行
  tests/             # 测试（含真实文件冒烟测试）
```

## 使用

无需安装任何东西（纯标准库）。在 `trace-module/` 目录下运行：

```bash
# 看能发现哪些 session
python3 -m traceextract discover \
  --run-root /path/to/WebViewBench/android-benchmark/.state/runs

# 提取（codex + qodercn + claude 全部）
python3 -m traceextract extract \
  --run-root /path/to/WebViewBench/android-benchmark/.state/runs \
  --out ./output

# 只看某个 agent；给无时间戳的 codex 合成时间戳
python3 -m traceextract extract \
  --run-root …/.state/runs --out ./output \
  --agent codex --wall-clock-start 2026-08-03T10:04:02Z
```

也可以当库用：

```python
from traceextract.pipeline import run
summary = run(Path(".state/runs"), Path("./output"))
```

## 输出布局

```
output/
  index.sqlite                       # 全局索引：sessions / events / raw_files
  codex/<run-id>-test/events.jsonl   # Test 与 Judge 分 role，重跑=整体重建
  codex/<run-id>-judge/events.jsonl
  qodercn/<native-id>-test/events.jsonl
  qodercn/<native-id>-judge/events.jsonl
  claude/<run-id>-test/events.jsonl
  claude/<run-id>-judge/events.jsonl
```

## 统一事件格式（CanonicalEvent）

```jsonc
{
  "session_id": "eae82394…-test", "source": "codex",
  "source_ref": {"file": "logs/agent-console.log", "line": 4, "native_id": "item_1"},
  "kind": "tool_call", "role": "assistant", "name": "command_execution",
  "call_id": "item_1", "input": {"command": "adb devices -l"},
  "output": {"exit_code": 0, "aggregated_output": "…"},
  "status": "completed", "ts": null, "seq": 13,
  "native": { /* 脱敏后的原始事件 */ }, "warnings": []
}
```

`kind` 取值：`user_message / assistant_message / reasoning / tool_call /
tool_result / observation / lifecycle`。

## 两条重要的诚实边界

1. **qodercn 完整度分两档**：模型思考文本、子 agent 轨迹、工具 stdout 全文都在
   `qoder-state/projects/` 里（该目录 `chmod 700`、容器 uid 持有）。
   - `projects/` **可读**（新 run 经 entrypoint.sh 的 chmod 放开）→ adapter 以
     `projects/` 为主源、`segments` 为补充，按 `tool_call_id` 合并，拿到 reasoning /
     文本 / tool_use / tool_result（**含 stdout 全文**）→ 完整度 **full**。
   - `projects/` **不可读**（旧 run，仍 700）→ 退化为仅 segments 视图，只有「动作」
     （tool 参数 + 结果状态），没有「心里话」和 stdout 全文 → 完整度 **partial**。
   - 注意：这里说的是 **CLI 版 `qoderclicn`**（本 benchmark 用的），它没有 SQLite。
     别人提的 `%APPDATA%\QoderWork CN\data\agents.db` 是**桌面 GUI 版**的 SQLite
     （`chats`/`sub_chats`/`messages` 三表），跟 CLI 是两个产品；但两者 JSONL 是同一套
     schema（`type`/`role`/`message`/`content`/`timestamp`）。
   - 解锁 `projects/` 已实施：`agent-docker/entrypoint.sh` 让 qoder 退出后
     `chmod -R a+rX /logs/qoder-state/projects /logs/qoder-state/tasks`。
     （只对**新跑的 run** 生效；旧 run 需手动 chmod 或以 root 读。）

2. **raw 存档不脱敏**：raw 是**逐字节原文**，脱敏只发生在规范化事件中。
   输出根/raw 目录是 `0700`，JSONL、SQLite、raw 文件和 manifest 是 `0600`；runner
   只复制 Codex sessions，明确排除 auth/config，三种 adapter 都不归档凭据源文件。

3. **可见思考的边界**：Claude/Qoder 保存 CLI 实际输出的 thinking；Codex 保存 native
   rollout 公开的 reasoning summary。模型未向 CLI 暴露的私有隐藏推理无法获取，也不会伪造。

## 加一个新 agent

写一个 `adapters/xxx.py`，继承 `BaseAdapter`，实现 `discover()` 和 `extract()`，
加上 `@register` 并设 `agent = "xxx"`，然后在 `adapters/__init__.py` import 一下。
接口见 `adapters/base.py`。
