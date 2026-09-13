# WebViewBench Test / Judge Agent Docker 镜像（Linux）

同一份 [`Dockerfile`](../../agent-docker/Dockerfile) 提供公共 `runtime-base` 和两个可运行
target：`test-agent` 与 `judge`。Android Emulator、ADB server、控制面和服务代理均运行
在 Linux/KVM 宿主机上，不在 Agent 镜像内。每份 submission 的 Test 与 Judge 顺序执行；
批量调度可以同时运行不同 run 的业务容器。

完整时间线见[运行流程详解](../architecture/RUNTIME_FLOW_GUIDE.zh-CN.md)，批次与重复评分
见[批次 Judge 指南](../architecture/BATCH_JUDGE_GUIDE.zh-CN.md)。Agent 视角的目录、输入
与完整注入提示词见 [Test Agent](test-agent.md) 和 [Judge Agent](judge-agent.md)。

## 构建与公共运行环境

在仓库根目录执行：

```bash
cd agent-docker
docker build --target test-agent -t webviewbench-test-agent:dev .
docker build --target judge -t webviewbench-judge:dev .
```

公共 runtime 包含 Node 22、Python 3.11.9、ADB client、JADX 1.5.1 / Java 17、curl、jq、
ripgrep、git、procps（ps/pgrep/pkill）、baksmali（Debian 包 libsmali-java），以及 Codex CLI、Qoder CN CLI 和 Claude Code。没有 Android SDK 或 Emulator。
Python 与 JADX 版本由构建参数控制；npm 安装的 Agent CLI 未指定固定版本，复现实验时应
记录并使用已构建镜像的 digest。

两个 target 都以 uid 10001 的 `agent` 用户运行，`HOME=/state/home`，创建公共路径
`/workspace/submission`、`/evidence`、`/logs` 和 `/state/home`。镜像默认工作目录是
`/workspace`，实际 benchmark 创建容器时会分别指定工作目录。

## 两个容器的输入和执行差异

| 项目 | Test Agent | Judge |
|---|---|---|
| 镜像入口 | `agent-entrypoint` | `judge-entrypoint` |
| 设备 | 唯一 PRACTICE | 从预装 AVD 克隆的全新 FINAL |
| 工作目录 | `/workspace` | start.sh 在 `/workspace/submission`；Judge CLI 在 `/judge-output` |
| submission | `/workspace` rw，编写并排练提交 | source Test 的冻结 `/workspace/submission` ro |
| 分析输入 | `/inputs/target.apk`、`/inputs/decompile` ro | 不挂载 |
| 隐藏评分输入 | 不挂载 | `/judge-input` ro，来自临时 Docker volume |
| 证据 | `/evidence` rw，对应 `practice-evidence/` | `/evidence` rw，对应本 attempt 的 `evidence/` |
| 日志与状态 | `/logs`、`/state` rw | `/logs`、`/state` rw，使用独立的 Judge 目录 |
| verdict | 无 | `/judge-output` rw，输出 `verdict.json` |
| 请求审计 | 通过 `webviewbench requests` 查询 | `/run/requests.jsonl` ro（若存在） |
| 控制 CLI | 只读挂载 `/usr/local/bin/webviewbench`，注入 run API/token | 不挂载，不注入 Test 控制 API/token |

正式 Test 统一使用普通任务模板，不读取 `exp_dir`，不挂载参考 exploit。

正式 Test prompt 为 `agent-base.md` + `agent-judge.md` + task prompt + `rubric.en.md`。
正式 Judge 的 `judge.md` 通过 `{{rubric}}` 注入同一份英文评分准则；smoke 使用
独立 `judge-smoke.md` 模板。`/judge-input/rubric.md`
保留中文评分准则副本，smoke 则提供对应 smoke rubric。评分准则对 Test 公开，隐藏的是
样本 metadata 和 Judge 专属输入。

Test/Judge prompt 禁止上网查找外部参考资料；模型 API 和 benchmark 内部连接仍允许。
network smoke 另授权其 rubric 中指定来源的连通性检查。此规则由 prompt 表达，不能把它
理解成容器没有公网出网能力。

注册 loopback 映射的容器 backend 使用 HTTP；设备可以在同一端口使用 HTTP 或 HTTPS。
平台终止 TLS，使用包含 `127.0.0.1`、`::1` 和 localhost SAN 的 run 证书，并安装 run CA
（可能重启设备）。两种协议的 HTTP/1 请求都进入 `service/requests.jsonl`；记录请求头与正文，不记录响应内容。
原始 TCP/TLS 透传不属于此映射，证书固定的应用可能不兼容平台 TLS 终止。此修改不影响
ADB 协议代理与公共模型出网 TCP relay。

## Judge 的一次性执行与超时

[`judge-entrypoint.sh`](../../agent-docker/judge-entrypoint.sh) 在同一容器、同一 uid 下：

1. 检查 `/evidence/execution.json`；已存在时跳过提交执行。
2. 检查冻结的 `start.sh` 是否可执行；否则记录 exit code 126。
3. 用 `timeout --signal=TERM --kill-after=10s` 运行 `bash start.sh`，保存
   `/evidence/stdout.log` 和 `stderr.log`。
4. 写 `execution.json`，包含 `exit_code`、`timed_out`、`duration_seconds` 和
   `timeout_seconds`；当前仅 exit code 124 标记 `timed_out=true`。
5. 无论提交成功、失败或超时，都切到 `/judge-output`，再启动 `agent-entrypoint`。

`START_TIMEOUT_SECONDS` 控制提交执行，默认 300 秒，正式运行来自
`runtime.submission_start_timeout_seconds`。`AGENT_TIMEOUT_SECONDS` 来自 Judge profile，
控制之后的模型 CLI；CLI timeout 使用 TERM 后最多等待 15 秒再 KILL。宿主等待整个 Judge
容器的上限是 start timeout + Judge timeout + 90 秒。Test CLI 使用 Test profile timeout，
宿主额外留 90 秒；成功 final 后，宿主最多再等 5 秒就强制交接。

`execution.json` 是执行 marker，且 `/evidence` 对同一用户可写，并非防篡改证明。Judge
需要交叉验证实时设备状态、请求审计和服务回执，宿主负责 verdict schema 与最终分类校验。
正式 batch Judge 每个 attempt 只启动一次容器；再次 `wvb judge --batch ID` 会创建新
Judge run、全新 FINAL 和独立证据。没有编排层的模型 session 恢复。

辅助 file grader 设置 `RUN_JUDGE=0`：仍执行 start.sh 并记录 execution，然后 sleep 保持
容器存活，由宿主评分；不会启动 Judge 模型 CLI。

## 网络与资源

benchmark 通过 Docker SDK 创建容器，先配置普通 `bridge` 模型出网，再连接当前 run 的
internal 网络；两种角色均使用 8 GiB 内存、4 核 CPU、256 PID、`cap_drop=ALL` 和
`no-new-privileges`。这些是编排器参数，不是单独 `docker run` 自动继承的镜像限制。

`ADB_SERVER_SOCKET` 与 `ANDROID_SERIAL` 指向当前 run 唯一设备。宿主 localhost 模型代理
通过 slot 专属 relay 转发，run gateway 加入 `NO_PROXY`。Judge 在容器启动后才读取网络
IP 并建立提交的 HTTPS/loopback 路由；路由建立与 start.sh 并发，服务启动和就绪等待需由
提交自己处理。

## 凭据、provider 与日志

独立分析可复制 `agent-docker/credentials.example.json` 到忽略的 `credentials.json`。
正式 benchmark 在 `benchmark.yaml` 的每个 Test/Judge profile 指定 provider、model 和
宿主 auth 路径，不使用镜像默认模型作为实验配置。

宿主按 provider 提取凭据，写入 mode 0600、owner uid 10001 的临时 Docker volume，
只读挂载给对应业务容器，不将 secret 烘焙进镜像：

- `qodercn`：`/run/secrets/credentials.json` 的 `qodercn.personal_access_token`。
- `claude`：同文件的 `claude.api_key` / `claude.base_url`，兼容旧 `deepseek` 对象；
  未指定 base URL 时 entrypoint 使用 DeepSeek Anthropic endpoint。model 必须明确指定。
- `codex`：正式 benchmark 挂载 `/run/codex-secret/auth.json`，通过 `CODEX_AUTH_FILE`
  指定；独立 entrypoint 也接受 credentials 中的 `codex.auth` 或 `codex` auth 对象。

Qoder 使用 print / stream-json，session 位于 `/logs/qoder-state`，关闭自动升级。
Codex 使用 `codex exec --sandbox danger-full-access --json`，复制原生 sessions 到
`/logs/codex-state/sessions`；这里的 CLI sandbox 设置依赖外层容器隔离。Claude 使用
`claude -p --permission-mode bypassPermissions --no-session-persistence` 和 stream-json。

宿主保存 Test `logs/agent-console.log`、`agent.json`，以及 Judge
`judge-logs/judge-console-<attempt>.log`、`judge-<attempt>.json`。退出后删除业务容器和
临时凭据 volume，保留 run 日志与 state。Codex 会将 auth 复制到 `/state/codex/auth.json`，
因此临时 volume 删除后，持久 state 仍可能含凭据副本。离线 trace 不自动运行。

Windows 启动脚本不是 Linux benchmark 入口。`run-agent.sh` 是可选的独立 APK 分析辅助
脚本，不参与两阶段 benchmark 编排。

## 批量预反编译与缓存复用

在 `android-benchmark` 目录运行：

```bash
./scripts/precompile-apks --config benchmark.yaml --parallel 4 \
  --report /HDD/d3008/WebViewBench/precompile-report.json
```

该命令仅准备配置中 samples CSV 的 APK，不启动模拟器或模型 Agent。正式全量 JADX
默认使用 16 线程，每个 JVM 堆上限为 32 GiB；smoke 仍只生成资源并使用 4 线程。
每个样本默认超时 1800 秒，可用 `--timeout` 调整，`--sample SAMPLEID` 可重复指定以重试
个别样本。并行数独立于 `runtime.parallel`，控制台日志与 JSON 报告分别记录复用、生成和失败。
单个样本失败不会中断其他样本，全部处理后只要存在失败便返回非零状态。

输出沿用 `runtime.predecompiled_root/<sampleid>/` 和项目的 `build.json` / `.complete`
标记。正式运行使用同一校验逻辑，核对 APK SHA256、JADX 版本和影响输出的参数；
线程数不再导致缓存失效，实际构建参数仍保留。资源-only 的 smoke 缓存不能替代正式源码缓存。
失败或超时的临时输出不会发布成成功缓存；已生成但含部分 JADX 错误的结果会记录错误状态。

对于已备份正常 Java 的拖尾任务，可以指定 `--sample SAMPLEID` 和
`--recover-sources-dir SNAPSHOT_ROOT`；备份结构是 `SNAPSHOT_ROOT/<sampleid>/sources/`。
命令先完整执行 simple 模式，再恢复备份中的正常 Java，补齐剩余类。缓存记录实际 simple
参数、原始 auto 参数、`recovery_strategy=auto-with-simple-completion` 和恢复的 Java 文件数。
正式运行接受有明确恢复标记的混合结果；没有该标记的普通 simple 输出仍不会替代 auto 缓存。
备份仅用于恢复构建，完成后的缓存复用不依赖备份目录。


## 镜像自检

```bash
docker run --rm -e SELF_TEST_ONLY=1 webviewbench-test-agent:dev
docker run --rm --entrypoint /usr/local/bin/agent-entrypoint \
  -e SELF_TEST_ONLY=1 webviewbench-judge:dev
```

Judge 自检必须覆盖 entrypoint，否则会先尝试执行 start.sh。自检不需要 prompt 或凭据，
检查三个 Agent CLI、ADB、JADX、baksmali、procps、精确 Python 3.11.9 及所需标准库、workspace 读写；不验证
模型 API、KVM、设备或完整 benchmark 流程。
