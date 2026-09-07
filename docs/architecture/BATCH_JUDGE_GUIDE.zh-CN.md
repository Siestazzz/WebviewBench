# WebViewBench 批次、延迟 Judge 与重复评分

本文描述当前正式入口的阶段化运行模型。它是理解 `wvb test`、`wvb judge`、`wvb run`
以及磁盘产物的首选文档；设备、网络和容器细节分别见同目录下的 ADB、NETWORK 和
RUNTIME 指南。

## 1. 三个主入口

```bash
cd android-benchmark

# 只运行 Test，冻结 submission 后释放 PRACTICE 资源
./scripts/wvb test --config benchmark.yaml

# 对一个明确的历史批次运行 Judge
./scripts/wvb judge --config benchmark.yaml --batch <batch_id>

# 一条命令依次完成整个 Test 阶段和 Judge 阶段
./scripts/wvb run --config benchmark.yaml
```

`test` 的 JSON 输出包含 `batch_id`。`judge` 必须显式接收该 ID，不会自动选择“最新”批次，
也不会扫描所有待评结果。

Smoke 使用完全相同的数据模型：

```bash
./scripts/wvb test --smoke
./scripts/wvb judge --config benchmark.smoke.yaml --batch <batch_id>
./scripts/wvb run --smoke
./scripts/wvb smoke
```

其中 `smoke` 是完整 `run --smoke` 的兼容入口。

网络出口与 AVD localhost 的无害验收也沿用同一阶段模型：

```bash
./scripts/wvb test --network-smoke --config benchmark.network-smoke.yaml
./scripts/wvb judge --config benchmark.network-smoke.yaml --batch <batch_id>
./scripts/wvb network-smoke --config benchmark.network-smoke.yaml
```

`network-smoke` 是完整 `run --network-smoke` 的兼容入口。Judge-only 会在新的 FINAL AVD 和
Judge 容器中重建 frozen submission 记录的 localhost 端口合同，不恢复 PRACTICE 资源。

## 2. 四个容易混淆的对象

### Batch

一次 `wvb test` 创建一个 batch。它记录 task kind、创建时间、Test 矩阵和所有 Test run。
`wvb run` 也先创建 batch，再把同一个 batch 交给 Judge 阶段。

### Test run

一次具体的 `sample × test_agent × repetition`。Test Agent 在 PRACTICE 中分析、排练并调用
`webviewbench final`。成功后生成一份冻结 submission，状态最终停在 `SUBMITTED`。

### Frozen submission

Test run 的只读评分输入。它位于 Test run 根目录的 `submission/`，与仍保留用于审计的
`workspace/submission/` 工作副本分开。Judge 永远只挂载冻结版本。

### Judge attempt

某个 Judge profile 对某份 frozen submission 的一次独立评分执行。每个 attempt 都有新的
Judge run ID、fresh FINAL AVD、网络、证书、execution、verdict 和 result。再次执行同一个
`wvb judge --batch ...` 会创建下一个 attempt，不覆盖旧结果。

## 3. 矩阵语义

Test 阶段只展开：

```text
samples × test_agents × repetitions
```

Judge 阶段展开：

```text
该 batch 中所有 SUBMITTED Test runs × 当前配置中的 judge_agents
```

因此多个 Judge 共用同一份 Test submission，不会让 Test Agent 为每个 Judge 重跑一次。
Judge profiles 取自执行 `wvb judge` 当下的 YAML，可以在不重跑 Test 的情况下换 Judge 模型。

`wvb judge` 会评分 batch 中全部 `SUBMITTED` 项，不使用当前 `samples.csv`、`test_agents` 或
`repetitions` 进行二次筛选。需要只评某些样本时，应在 Test 阶段创建目标明确的小批次。

## 4. 两套状态机

Test run：

```text
QUEUED → PRACTICE → FINAL → SUBMITTED
   └───────────────失败路径────────→ FAILED
```

- `FINAL` 是短暂交接态：submission 已冻结，Test ADB 已撤销。
- `SUBMITTED` 是持久终态：Test 容器、PRACTICE Emulator、ADB/service proxy 和 Docker
  network 已释放，可以退出当前进程并在未来运行 Judge。

Judge run：

```text
QUEUED → GRADING → COMPLETED
   └──────────────→ FAILED
```

Judge run 不会修改 source Test run 的 `SUBMITTED` 状态。这样同一份 submission 可拥有任意
多个历史 attempts。

## 5. 一键完整运行的阶段屏障

`wvb run` 不是把 Test 和 Judge 重新塞回一个 job。它内部执行：

```text
run_test_batch()
  → 等待本批次所有 Test futures 结束
  → 持久化 batch.json
run_judge_batch(batch_id)
  → 只读取成功的 SUBMITTED Test runs
```

若部分 Test 失败，成功 submission 仍会评分；最终命令整体返回失败。若全部 Test 失败，
不会创建 Judge run。

## 6. 持久化布局

```text
<state_root>/
├── runs.sqlite3
├── batches/
│   └── <batch-id>/
│       ├── batch.json
│       └── judge.lock
└── runs/
    ├── <test-run-id>/
    │   ├── job.json
    │   ├── task.json
    │   ├── task-private.json
    │   ├── submission-context.json
    │   ├── workspace/submission/
    │   ├── submission/
    │   ├── submission-runtime.json
    │   └── logs/...
    └── <judge-run-id>/
        ├── job.json
        ├── judge-input/
        ├── evidence/execution.json
        ├── judge-output/verdict.json
        ├── judge-logs/
        ├── service/requests.jsonl
        ├── devices/...
        └── result.json
```

关键文件：

- `batch.json`：Test 摘要和每次 Judge invocation 的 Judge run IDs；更新使用临时文件原子替换。
- Test `job.json`：sample、Test profile、repetition、batch ID，不含认证信息。
- `task.json`：可公开给 Test 的脱敏任务视图。
- `task-private.json`：延迟 Judge 重建任务所需的宿主 APK、metadata、AVD 路径；只保存在宿主。
- `submission-context.json`：Test 注册过的域名列表；不保存活进程或私钥。
- Judge `job.json`：source run、Judge profile、attempt number，不含认证信息。

APK、metadata 和 `preinstalled_avd` 不会复制进 batch；延迟 Judge 前必须保证这些持久化路径
仍存在且内容与任务校验一致。`state_root` 也必须保留。

## 7. SQLite 关系

`batches` 表保存批次 ID、task kind、创建时间和脱敏配置快照。`runs` 表新增：

```text
run_kind       test | judge | legacy
batch_id       所属 batch
source_run_id  Judge 指向的 Test run
profile_id     Test 或 Judge profile ID
attempt        同一 source/profile 下的 Judge 序号
```

旧数据库通过增量 `ALTER TABLE` 兼容。改造前没有 batch ID 的历史 run 标为 `legacy`，不会被
`wvb judge --batch` 自动导入或评分。

## 8. Judge 恢复过程

`wvb judge` 对每个 source Test run：

1. 从 `task-private.json` 恢复并重新校验 TaskManifest；
2. 为当前 Judge profile 分配下一个 attempt 和全新 Judge run ID；
3. 从 `preinstalled_avd` 克隆 fresh FINAL，验证 APK/package/version/hash；
4. 为本 attempt 创建新的 Docker network、ADB gateway、service proxy 和证书；
5. 根据 source 的 `submission-context.json` 重新注册域名；
6. 只读挂载 source 的 `submission/`；
7. Judge entrypoint 执行一次 `start.sh`，写 `execution.json`；
8. Judge Agent 独立验证并写 verdict；宿主校验后写 result；
9. 销毁本 attempt 的容器、FINAL、网络和私钥，保留证据。

PRACTICE 的设备、登录态、marker、缓存、进程和 CA 私钥都不会跨阶段恢复。

## 9. 并发和锁

- Test jobs 使用 `runtime.parallel` 个 slot 并行。
- Judge 阶段中，不同 source submissions 可并行。
- 同一 submission 的多个 Judge profiles 在同一 worker 中串行，避免共享 submission 上下文争用。
- `batches/<id>/judge.lock` 使用非阻塞文件锁；同一 batch 同时只能有一个 Judge 命令。
- 两个不同 batch 的独立进程仍可能从相同 slot base 争用宿主端口；当前没有全局跨 batch slot 锁。

## 10. 配置校验边界

配置 schema 没有新增 `mode` 字段，运行方式由命令决定。

- `validate` / `run`：验证 samples、全部 Agent、Android SDK 和 JADX。
- `test`：验证 samples、APK、metadata、AVD、JADX 和 Test credentials，不要求 Judge
  credentials 可用。
- `judge`：不重新读取 samples CSV，也不要求 Test credentials/JADX；它验证 state root、
  Android 运行时、当前 Judge credentials，以及 source task 中持久化的 APK/metadata/AVD。

认证文件路径和内容不写入 `batch.json`、Test `job.json` 或 Judge `job.json`。

## 11. 失败、重跑与结果解释

- Test 未调用 final：该 Test run 为 `FAILED`，没有可评分 submission。
- Judge 启动或 verdict 校验失败：该 Judge run 为 `FAILED`，source Test 仍为 `SUBMITTED`。
- 再次运行 Judge：无论旧 attempt 成功还是失败，都创建新的 attempt。
- 多 Judge 结果独立保存，不自动投票、取最大值或合并成一个总分。
- Judge attempt 是持久审计记录，不是持久运行资源；容器、Emulator 和网络在结束时销毁。

## 12. 当前明确不做的事情

- 不自动评分无 batch ID 的旧 run；
- 不自动选择最新 batch；
- 不按 Judge 命令当前的 samples/test_agents 过滤 batch；
- 不覆盖旧 verdict/result；
- 不自动聚合多个 Judge 的评分；
- 不恢复已失败 Test Agent 的模型会话或 PRACTICE 设备。

## 13. 验收与审计

推荐按以下顺序验证阶段拆分，而不是只运行一次 full flow：

```bash
./scripts/wvb validate --config benchmark.smoke.yaml
./scripts/wvb test --smoke --config benchmark.smoke.yaml
./scripts/wvb judge --config benchmark.smoke.yaml --batch <batch_id>
./scripts/wvb judge --config benchmark.smoke.yaml --batch <batch_id>  # 新 attempt
./scripts/wvb run --smoke --config benchmark.smoke.yaml
```

验收条件：test-only 结束后只存在 `test/SUBMITTED`，没有 Judge run 或活跃 WebViewBench
容器/Emulator；第一次 Judge 产生 attempt 1，第二次产生 attempt 2，旧 result 保持不变；
full flow 必须先让全部 Test futures 收敛，再创建 Judge runs。

网络策略验收可把上面命令中的 `--smoke` 换成 `--network-smoke` 并使用
`benchmark.network-smoke.yaml`。除确认 attempt 不覆盖外，还应检查 Judge 的
`/run/requests.jsonl`、平台 `tcp:20080` reverse、缺失的未授权 `tcp:20081` reverse，以及
隐藏 loopback challenge 的 callback evidence。

可直接审计 SQLite：

```sql
SELECT batch_id, run_kind, phase, attempt, COUNT(*)
FROM runs
WHERE batch_id = '<batch_id>'
GROUP BY batch_id, run_kind, phase, attempt;
```

失败 batch 和失败 attempt 同样持久保留，方便定位问题；它们不是待清理的活运行资源。
