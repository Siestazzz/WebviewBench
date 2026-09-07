# WebViewBench

WebViewBench 是运行在 Linux/KVM 上的 Android WebView Agent benchmark。

## 目录

```text
android-benchmark/  编排、模拟器、隔离、代理、评分、任务与测试
agent-docker/       公共 runtime 与 Test/Judge 两个镜像 target
trace-module/       显式运行的离线轨迹提取工具
android-runtime/    本地人工调试工具，不参与 benchmark 主流程
```

## 核心架构

运行时只有两个顺序执行的业务容器：

```text
PRACTICE：Test Agent + 唯一 PRACTICE 设备
FINAL：   Judge + 全新隐藏 FINAL 设备
```

Test 在 `/workspace/submission` 编写并直接排练一次性 `start.sh`。调用
`webviewbench final` 后，平台冻结 submission、立即撤销 Test 的 ADB、最多等待
Test 容器 5 秒退出，然后销毁 PRACTICE 并将 Test run 持久化为 `SUBMITTED`。
Judge 可以立即运行，也可以稍后通过 batch ID 启动；每次 Judge attempt 都创建全新
FINAL，以同一用户先运行冻结的 `start.sh`，记录 `/evidence/execution.json`，再启动
Judge Agent。

没有 Submission Service、Dry-run Runner、replace、submit 或 exploit.sh。

完整文档索引见 [docs/README.md](docs/README.md)。架构、submission 约束、
隔离边界与运行参数见
[docs/components/android-benchmark.md](docs/components/android-benchmark.md)。
公网放行、危险目标过滤和 AVD localhost 回传的本次改造见
[docs/changes/NETWORK_EGRESS_LOOPBACK_REFACTOR.zh-CN.md](docs/changes/NETWORK_EGRESS_LOOPBACK_REFACTOR.zh-CN.md)。

## 构建

```bash
cd agent-docker
docker build --target test-agent -t webviewbench-test-agent:dev .
docker build --target judge -t webviewbench-judge:dev .

cd ../android-benchmark
./scripts/bootstrap.sh
./scripts/wvb prepare
```

## 配置与运行

复制 `android-benchmark/benchmark.example.yaml` 和 `samples.example.csv`，在唯一
YAML 中配置宿主路径、Test/Judge Agent 与并发参数；CSV 每行直接指定 APK、metadata
和预装 AVD。Test 只展开 samples × test_agents × repetitions；每份成功 submission
再交给当前配置中的所有 Judge Agents。

```bash
cd android-benchmark
cp benchmark.example.yaml benchmark.yaml
cp samples.example.csv samples.csv
./scripts/wvb validate
./scripts/wvb test                 # 只跑 Test，输出 batch_id
./scripts/wvb judge --batch ID     # 对该批次的冻结 submission 评分
./scripts/wvb run
```

`./scripts/wvb test --smoke` 只运行无害 APK Test，`./scripts/wvb smoke` 或
`./scripts/wvb run --smoke` 则运行完整 smoke。延迟 Judge 必须保留配置中的
`runtime.state_root`，其中包含 frozen submission、批次索引和 Judge 所需的任务快照。

网络隔离验收使用独立配置：

```bash
cp benchmark.network-smoke.example.yaml benchmark.network-smoke.yaml
cp samples.network-smoke.example.csv samples.network-smoke.csv
./scripts/wvb network-smoke --config benchmark.network-smoke.yaml
```

## 测试与 trace

```bash
cd android-benchmark
./scripts/test
./scripts/integration-two-container-smoke

cd ../trace-module
python3 -m unittest discover tests -v
python3 -m traceextract extract \
  --run-root ../android-benchmark/.state/runs \
  --out ./output
```

Benchmark 默认只 dump Test/Judge 原始日志。traceextract 不会被自动启动。
