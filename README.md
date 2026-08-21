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
Test 容器 5 秒退出，然后销毁 PRACTICE 并创建全新 FINAL。Judge 容器以同一用户
先运行冻结的 `start.sh`，记录 `/evidence/execution.json`，再启动 Judge Agent。

没有 Submission Service、Dry-run Runner、replace、submit 或 exploit.sh。

完整架构、submission 约束、隔离边界与运行参数见
[android-benchmark/README.md](android-benchmark/README.md)。

## 构建

```bash
cd agent-docker
docker build --target test-agent -t webviewbench-test-agent:dev .
docker build --target judge -t webviewbench-judge:dev .

cd ../android-benchmark
./scripts/bootstrap.sh
./scripts/wvb prepare
```

## 无害端到端任务

默认 provider/model 是 Claude Code + `qwen3.7plus`。配置忽略的
`.secrets/agent-credentials.json` 后运行：

```bash
cd android-benchmark
./scripts/wvb run \
  --task agent-judge-smoke \
  --providers claude \
  --claude-model qwen3.7plus \
  --judge-provider claude \
  --judge-model qwen3.7plus
```

该任务没有 APK、漏洞或攻击网络；只验证 Test/Judge、冻结、全新 FINAL、ADB
marker、execution.json、Judge verdict 和结果解析链路。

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
