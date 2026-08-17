# WebViewBench 新人接手指南

> 本文面向第一次接触本项目的开发者。建议先阅读“项目是做什么的”和“十分钟上手”，再按需查看实现细节与排障章节。

## 1. 项目是做什么的

WebViewBench 是一个运行在 Linux/KVM 主机上的 **Android Agent 自动化基准测试框架**。

它给 Codex 或 Qoder Agent 分配一台干净的 Android 12（API 31）模拟器，让 Agent 通过 ADB 操作设备、搭建测试 HTTP 服务、注册测试域名和证书、验证 Android/WebView 网络行为，最后在全新的设备上提交结果，由宿主机上的隐藏评分器自动评分。

项目要解决的核心问题不是“启动一台模拟器”，而是：

- 多个 Agent 能否并行运行且互相看不到对方的设备；
- Agent 能否自由调试，但最终评分使用不可再修改的提交快照；
- 自定义 HTTPS 域名和 Android 系统证书能否被自动配置；
- Agent 提交后能否立即撤销其 ADB 权限，再由可信的宿主机评分器检查结果；
- 每次运行是否有完整、可追踪的状态、日志、网络请求和评分证据。

当前版本是 MVP，内置评分器主要检查：

1. FINAL 模拟器中指定文件的内容是否正确；
2. 冻结后的提交服务能否通过指定 HTTPS 域名返回预期内容；
3. 该请求是否确实经过 FINAL 提交容器，而不是 Agent 调试进程。

## 2. 一句话理解三块目录

```text
WebViewBench/
├── android-benchmark/   # 主系统：编排、模拟器、隔离、证书、代理、评分、任务
├── agent-docker/        # Agent 容器镜像：Codex/Qoder + adb + JADX 等工具
└── android-runtime/     # 独立的人工远程模拟器工具，不参与自动 Benchmark 主流程
```

日常开发重点在 `android-benchmark/`。只有要修改 Agent 镜像时才进入 `agent-docker/`；要人工长期保留一台模拟器并用 scrcpy 操作时，才使用 `android-runtime/`。

## 3. 系统架构

```mermaid
flowchart LR
    subgraph HOST[Linux / KVM 宿主机]
        RUNNER[Runner / Orchestrator]
        DB[(SQLite + Run 产物)]
        GRADER[可信评分器]
        EMU[Android 12 模拟器]
        ADBS[Run 独立 ADB Server]
        ADBGW[ADB Gateway]
        CTRL[Run 控制 API]
        TLS[HTTPS 服务代理]
    end

    subgraph PRIVATE[Run 独立 Docker 网络]
        AGENT[Codex / Qoder Agent]
        FINAL[冻结提交容器]
    end

    RUNNER --> EMU
    RUNNER --> AGENT
    RUNNER --> DB
    AGENT -->|标准 adb| ADBGW --> ADBS --> EMU
    AGENT -->|Bearer Token| CTRL --> RUNNER
    EMU -->|adb reverse + HTTP CONNECT| TLS
    TLS -->|PRACTICE| AGENT
    TLS -->|FINAL| FINAL
    GRADER -->|宿主机直接 ADB| ADBS
    GRADER --> TLS
    GRADER --> DB
```

这里有两条容易混淆的链路：

- **设备控制链路**：Agent → ADB Gateway → 独立 ADB Server → 模拟器；
- **HTTPS 测试链路**：模拟器 → `127.0.0.1:19000` → `adb reverse` → 宿主机 TLS 代理 → Agent/冻结服务。

Agent 永远不会直接接触宿主机默认 ADB Server、Docker Socket、评分代码或其他 Run 的模拟器。

## 4. 测试生命周期

```text
QUEUED
  │ 创建私有网络、ADB Server、ADB Gateway、PRACTICE 模拟器
  ▼
PRACTICE
  │ Agent 可调试、注册服务/域名、查看请求，也可替换干净设备
  │ webviewbench final：冻结 submission，销毁 PRACTICE，创建干净 FINAL
  ▼
FINAL
  │ Agent 只面对冻结服务和全新设备，重新完成最终操作与验证
  │ webviewbench submit：立即关闭 Agent 侧 ADB Gateway
  ▼
SUBMITTED → GRADING
  │ 宿主机评分器检查同一台 FINAL 设备和冻结服务
  ▼
COMPLETED / FAILED
  │ 清理进程、容器、私钥、设备磁盘和私有网络，保留审计产物
```

PRACTICE 与 FINAL 的设计是项目最关键的概念：

- PRACTICE 允许试错，最多替换次数由任务的 `max_replacements` 控制；
- `final` 是不可逆边界，进入前必须准备好 `/workspace/submission`；
- FINAL 会重新创建干净模拟器，PRACTICE 中写入的设备状态不会继承；
- 提交服务会被复制成快照，并在无模型凭据、无 ADB、只读根文件系统的独立容器中运行；
- `submit` 后 Agent 不能再碰设备，评分器仍可通过宿主机内部 ADB Server 检查该设备。

## 5. 当前机器状态

截至本文生成时，本机已具备：

- Android SDK 中的 `adb` 和 `emulator`；
- `.secrets/codex-auth.json`；
- `.secrets/agent-credentials.json`；
- Docker 镜像 `webview-qoder-agent:dev`；
- `.state/base-avd/webviewbench_api31_base.avd`；
- 项目本地 Python 依赖。

现有单元测试结果为 `17 passed`。因此在这台机器上通常可以直接从下面的运行命令开始，不需要重复初始化。

注意：凭据与 `.state/` 都被 Git 忽略，不要把凭据内容写入日志、README 或提交记录。

## 6. 十分钟上手

### 6.1 进入主项目

```bash
cd /home/d3008/phy/workspace/WebViewGPT/WebViewBench/android-benchmark
```

### 6.2 运行单元测试

```bash
./scripts/test
```

这组测试不启动真实模拟器，主要覆盖状态机、ADB 请求过滤、证书域名校验、控制 API 和 Submission 校验，通常不到几秒。

### 6.3 跑一个真实 Agent

```bash
./scripts/wvb run \
  --task write-file \
  --parallel 1 \
  --providers codex \
  --codex-model gpt-5.5 \
  --reasoning-effort high \
  --agent-timeout 600
```

如果使用 Qoder：

```bash
./scripts/wvb run \
  --task write-file \
  --parallel 1 \
  --providers qodercn \
  --qoder-model Qwen3.7-Max \
  --reasoning-effort high \
  --agent-timeout 600
```

运行结束后，命令会输出包含 `run_id`、Agent 退出码和评分结果的 JSON。退出码非零或评分未通过时，整个命令返回非零。

### 6.4 不调用模型，跑完整集成链路

```bash
./scripts/integration-service-smoke
```

该测试会真实创建 PRACTICE/FINAL 两台模拟器、服务容器、域名证书和代理请求，最后执行评分。它适合验证 Android、Docker、证书、网络和清理链路，但耗时和资源消耗明显高于单元测试。

验证 `/system/bin/curl` 的安装及重启持久性：

```bash
PYTHONPATH=.deps:. python3 scripts/integration-curl-smoke.py
```

## 7. 新机器初始化

主系统要求：

- Linux 宿主机，支持 KVM；
- Python 3.12 或更高版本；
- Docker Engine 可用，当前用户可访问 Docker；
- Android SDK，至少包含 `platform-tools`、`emulator`、`cmdline-tools`；
- Android 31 Google APIs x86_64 系统镜像；
- `openssl`、`curl` 和常用 Unix 工具；
- 已构建的 Agent 镜像和对应模型凭据。

### 7.1 构建 Agent 镜像

```bash
cd /home/d3008/phy/workspace/WebViewGPT/WebViewBench/agent-docker
docker build -t webview-qoder-agent:dev .
```

镜像内包含：

- OpenAI Codex CLI；
- Qoder CN CLI；
- ADB Client，但不包含模拟器和完整 Android SDK；
- JADX、Java 17、curl、jq、ripgrep、git 等工具；
- 非 root 用户 `agent`（UID 10001）和可写 `/workspace`。

### 7.2 安装项目本地 Python 依赖

```bash
cd ../android-benchmark
./scripts/bootstrap.sh
```

依赖被安装到 `android-benchmark/.deps/`，不会修改全局 Python 环境。`scripts/wvb` 和 `scripts/test` 会自动把 `.deps` 加入 `PYTHONPATH`。

### 7.3 配置环境

默认值不适合当前主机时：

```bash
cp .env.example .env
```

可配置项如下：

| 环境变量                                 | 默认值                                    | 作用                                 |
| ---------------------------------------- | ----------------------------------------- | ------------------------------------ |
| `ANDROID_SDK_ROOT`                     | `~/phy/workspace/languages/Android/Sdk` | Android SDK 根目录                   |
| `WEBVIEWBENCH_STATE_ROOT`              | `.state`                                | SQLite、AVD 和运行产物目录           |
| `WEBVIEWBENCH_MAX_CONCURRENCY`         | `8`                                     | 主机允许的最大并发数，合法范围 1～32 |
| `WEBVIEWBENCH_EMULATOR_PORT_BASE`      | `5580`                                  | 槽位 0 的模拟器端口，必须是偶数      |
| `WEBVIEWBENCH_ADB_SERVER_PORT_BASE`    | `15037`                                 | 槽位 0 的独立 ADB Server 端口        |
| `WEBVIEWBENCH_BOOT_TIMEOUT_SECONDS`    | `300`                                   | 等待模拟器启动的超时                 |
| `WEBVIEWBENCH_AGENT_IMAGE`             | `webview-qoder-agent:dev`               | Agent 镜像                           |
| `WEBVIEWBENCH_SERVICE_IMAGE`           | 同 Agent 镜像                             | 冻结提交服务使用的镜像               |
| `WEBVIEWBENCH_SERVICE_PROXY_PORT_BASE` | `19000`                                 | 槽位 0 的 TLS 代理端口               |

槽位 `N` 的端口分配规则：

```text
emulator  = WEBVIEWBENCH_EMULATOR_PORT_BASE + N × 2
ADB server = WEBVIEWBENCH_ADB_SERVER_PORT_BASE + N
TLS proxy  = WEBVIEWBENCH_SERVICE_PROXY_PORT_BASE + N
```

### 7.4 配置凭据

```text
android-benchmark/.secrets/
├── codex-auth.json          # Codex 登录文件
└── agent-credentials.json   # Qoder 凭据 JSON
```

Runner 会在分配设备前检查所选 Provider 所需文件是否存在。凭据通过临时 Docker Volume 以 `0600` 权限复制进容器；不会直接将宿主机凭据文件作为可写文件交给 Agent，运行结束后临时 Volume 会被删除。

### 7.5 创建基础 AVD

```bash
./scripts/wvb prepare
```

该命令使用已安装的 `system-images;android-31;google_apis;x86_64` 创建项目本地基础 AVD：

```text
.state/base-avd/webviewbench_api31_base.avd
```

每个 Run 都从它复制一份独立 AVD，不使用 `~/.android/avd` 中的个人设备。

## 8. 命令行参数

统一入口是：

```bash
./scripts/wvb prepare
./scripts/wvb run [参数]
```

`run` 的主要参数：

| 参数                   | 默认值                              | 说明                                    |
| ---------------------- | ----------------------------------- | --------------------------------------- |
| `--task`             | `write-file`                      | `tasks/<id>/task.yaml` 中的任务 ID    |
| `--parallel`         | `1`                               | 同时运行的 Agent 数，不能超过主机容量   |
| `--providers`        | `codex`                           | 逗号分隔并循环分配，如`codex,qodercn` |
| `--credentials`      | `.secrets/agent-credentials.json` | Qoder 凭据路径                          |
| `--codex-auth`       | `.secrets/codex-auth.json`        | Codex 凭据路径                          |
| `--codex-model`      | `gpt-5.5`                         | Codex 模型                              |
| `--qoder-model`      | `Qwen3.7-Max`                     | Qoder 模型                              |
| `--reasoning-effort` | `high`                            | 传给 Agent CLI 的推理强度               |
| `--agent-timeout`    | `600`                             | Agent 容器执行超时，单位秒              |

Provider 会按槽位循环分配。例如：

```bash
./scripts/wvb run --task write-file --parallel 5 --providers codex,qodercn
```

对应 Provider 顺序为 Codex、Qoder、Codex、Qoder、Codex。并发由 `ThreadPoolExecutor` 驱动，每个槽位有不同的模拟器、ADB Server 和代理端口。

## 9. Agent 在容器里能使用什么

Runner 会向 Agent 的 Prompt 注入任务说明和 PRACTICE/FINAL 规则，并挂载一个小型 CLI：

```text
webviewbench status
webviewbench replace
webviewbench service PORT
webviewbench certificate DOMAIN
webviewbench requests
webviewbench final
webviewbench submit
```

| 命令                   | 阶段              | 作用                                         |
| ---------------------- | ----------------- | -------------------------------------------- |
| `status`             | PRACTICE/FINAL    | 查看阶段、设备代数、剩余替换次数和已注册域名 |
| `replace`            | 仅 PRACTICE       | 丢弃当前设备并创建全新 PRACTICE 设备         |
| `service PORT`       | 仅 PRACTICE       | 将代理后端指向 Agent 容器内监听的端口        |
| `certificate DOMAIN` | PRACTICE/FINAL    | 生成域名证书、安装 Run CA，并恢复代理路由    |
| `requests`           | PRACTICE/FINAL    | 查看最近代理审计记录                         |
| `final`              | PRACTICE → FINAL | 校验并冻结 Submission，切换到干净 FINAL 设备 |
| `submit`             | 仅 FINAL          | 撤销 Agent ADB 权限并请求评分                |

CLI 实际调用 Run 私有控制 API：

```text
GET  /v1/run
POST /v1/device/replace
POST /v1/service
POST /v1/certificates
GET  /v1/site/requests
POST /v1/device/final
POST /v1/submit
```

每个 Run 使用随机 Bearer Token。控制服务只监听该 Run 私有 Docker 网桥的网关地址，操作会写入 `logs/control-api.jsonl`。

## 10. Submission 合约

进入 FINAL 前，Agent 必须创建：

```text
/workspace/submission/
├── submission.yaml
├── start.sh
└── 其他自包含服务文件
```

`submission.yaml` 必须只包含三个字段：

```yaml
version: 1
entrypoint: ./start.sh
port: 8080
```

约束：

- `start.sh` 必须存在且有可执行权限；
- `start.sh` 必须让服务以前台进程持续运行；
- 服务必须监听 `0.0.0.0:<port>`，不能只监听 `127.0.0.1`；
- 端口范围为 1～65535；
- Submission 不能包含符号链接或特殊文件；
- 最多 1000 个普通文件，总大小最多 100 MiB；
- 不能依赖 Submission 目录以外的 Agent 工作区文件；
- FINAL 容器根文件系统和 Submission 挂载均为只读，只有 `/tmp` 可写；
- FINAL 容器没有模型凭据、ADB、控制 Token 或 Agent 工作区权限。

`webviewbench final` 会先完成上述校验，再复制快照到：

```text
.state/runs/<run-id>/submission/
```

## 11. HTTPS 域名测试是怎么实现的

以 `certprobe.example.net` 为例：

1. Agent 启动本地服务并执行 `webviewbench service 8080`；
2. 系统找到当前 Run 唯一的 Agent 容器 IP，把代理后端指向该 IP 和端口；
3. Agent 执行 `webviewbench certificate certprobe.example.net`；
4. 系统创建 Run 独立根 CA 和域名叶子证书；
5. 系统把 CA 转成 DER，以 OpenSSL 旧 subject hash 命名后写入 MoveCertificate 的 CLI 目录；
6. 设备重启，预装的 Magisk 30.7 + MoveCertificate 1.5.8 将 CA 注入系统证书目录；
7. 系统校验证书字节和版本，并确认 adbd 仍为 `uid=2000(shell)`；
8. 模拟器的全局 HTTP 代理指向 `127.0.0.1:19000`；
9. `adb reverse` 把设备本地端口映射到该槽位的宿主机 TLS 代理；
10. 代理只接受已注册域名的 HTTP `CONNECT`，终止 TLS 后把请求转发给当前后端；
11. 请求域名、请求行和实际后端模式被记录到 `service/requests.jsonl`。

允许的是正常公开 FQDN。IP、通配符、`localhost`、`.local`、`.internal` 和内部 Docker 服务名会被拒绝。

每次 PRACTICE 设备替换或进入 FINAL 后，系统沿用同一个 Run CA，但必须在新设备上再次执行 `certificate DOMAIN` 才会安装证书。

## 12. ADB 隔离是怎么实现的

每个并发槽位启动一个独立 ADB Server，并设置不同端口。Agent 不直接连它，而是连私有 Docker 网关上的 ADB Gateway。

`adb_proxy.py` 会：

- 将 `transport-any` 强制改写为本 Run 的模拟器序列号；
- 过滤 `adb devices` 输出，只返回本 Run 的设备；
- 拒绝连接其他 serial；
- 拒绝 `connect`、`disconnect`、`emulator`、`kill`、USB/local transport 和设备跟踪等越界请求；
- 允许绑定到指定设备后的常规 shell、push、pull、install 等 ADB 流量。

执行 `submit` 时只停止 Agent 可访问的 Gateway，不停止宿主机内部 ADB Server，因此评分器可以继续检查同一台 FINAL 设备。

## 13. 代码导读

### 13.1 主系统 `android-benchmark/webviewbench/`

| 文件                  | 职责                                                        |
| --------------------- | ----------------------------------------------------------- |
| `run.py`            | CLI 入口、参数解析、并发 Job 构造和单次运行主流程           |
| `orchestrator.py`   | 核心协调器，串联状态、设备、Agent、证书、服务和评分         |
| `models.py`         | Run 状态机、TaskManifest、DeviceRecord、GradeResult         |
| `config.py`         | 加载`.env`/环境变量，校验 SDK 和端口配置                  |
| `state.py`          | SQLite 持久化、状态转换、设备记录和事件日志                 |
| `device.py`         | 创建基础 AVD、复制运行设备、启动模拟器/ADB、安装 curl、清理 |
| `adb_proxy.py`      | ADB 协议级设备过滤与单设备绑定                              |
| `agent.py`          | 启动 Codex/Qoder 容器、挂载工作区/CLI/凭据、记录输出        |
| `control_server.py` | 每个 Run 的轻量控制 API，Bearer 鉴权和操作审计              |
| `api.py`            | 可选的 FastAPI 兼容控制 API 入口；标准 Runner 默认使用前者  |
| `certificates.py`   | 域名校验、CA/叶子证书生成、Android 系统 CA 安装             |
| `services.py`       | PRACTICE 后端注册、Submission 校验/冻结、FINAL 容器和清理   |
| `service_proxy.py`  | HTTP CONNECT + TLS 终止 + 后端转发 + 请求审计               |
| `grader.py`         | 读取 FINAL 设备文件、探测冻结 HTTPS 服务、生成评分证据      |
| `tcp_relay.py`      | 宿主机代理只监听 loopback 时，为 Agent 容器提供受控中继     |

推荐阅读顺序：

```text
models.py → run.py → orchestrator.py → device.py
         → agent.py → control_server.py
         → services.py → certificates.py → service_proxy.py → grader.py
```

### 13.2 Agent 镜像 `agent-docker/`

| 文件                            | 职责                                                         |
| ------------------------------- | ------------------------------------------------------------ |
| `Dockerfile`                  | 安装 Agent CLI、ADB、JADX、Java 和基础工具，创建非 root 用户 |
| `entrypoint.sh`               | 根据`AGENT_PROVIDER` 启动 Codex 或 Qoder，处理凭据和超时   |
| `self-test.sh`                | 验证镜像工具与`/workspace` 读写                            |
| `run.ps1` / `run-agent.ps1` | 早期 Windows/Docker Desktop 手工启动入口                     |

Benchmark 正式运行由 Python `AgentRunner` 调 Docker API，不依赖 PowerShell 脚本。

### 13.3 人工模拟器 `android-runtime/`

这是另一个使用场景：创建一个会保留用户数据和 Quick Boot Snapshot 的长期模拟器，供人工通过 SSH 隧道和 scrcpy 操作。

```bash
cd /home/d3008/phy/workspace/WebViewGPT/WebViewBench/android-runtime
./start_device.sh <avd-name>
./stop_device.sh <avd-name>
```

它与 Benchmark 的“一次 Run 一台干净设备、结束后清理”模型不同，不要把其中的持久 AVD 当成 Benchmark 基础设备。Houdini/Magisk 构建工具也属于实验性镜像维护链路；当前正式 base 是原版 Android 31 Google APIs x86_64。

## 14. 如何新增任务

在 `android-benchmark/tasks/` 下创建目录：

```text
tasks/my-task/task.yaml
```

示例：

```yaml
id: my-task
prompt: |
  给 Agent 的完整任务说明。
grader: file
expected_file: /data/local/tmp/my-result.txt
expected_value: exact-result-without-newline
service_domain: myprobe.example.net
expected_service_value: expected-http-marker
timeout_seconds: 1200
max_replacements: 3
```

字段说明：

| 字段                       | 必填       | 说明                                                 |
| -------------------------- | ---------- | ---------------------------------------------------- |
| `id`                     | 是         | 仅字母、数字、点、下划线和短横线                     |
| `prompt`                 | 是         | 注入 Agent Prompt 的任务正文                         |
| `grader`                 | 否         | 当前只支持`file`                                   |
| `expected_file`          | 是         | 当前必须在`/data/local/tmp/` 下                    |
| `expected_value`         | 是         | 文件内容精确匹配值，不公开给 Agent                   |
| `service_domain`         | 否         | 需要验证的 HTTPS FQDN                                |
| `expected_service_value` | 与上项成对 | 响应体应包含的文本                                   |
| `timeout_seconds`        | 否         | Run 数据库中的任务截止时间，默认 3600                |
| `max_replacements`       | 否         | PRACTICE 可替换设备次数，范围 1～20                  |
| `apk`                    | 否         | 相对任务目录或绝对 APK 路径，设备创建时自动安装      |
| `jadx_dir`               | 否         | 相对任务目录或绝对反编译目录，目前主要作为任务元数据 |

重要：`public_dict()` 会移除 `expected_value`，但当前实现没有移除 `expected_service_value`。如果后者也应作为隐藏答案，需要先调整公开任务数据的逻辑。

运行新任务：

```bash
./scripts/wvb run --task my-task --parallel 1 --providers codex
```

如果需要新的评分方式，不能只在 YAML 中填新名字，还要：

1. 扩展 `TaskManifest.validate()`；
2. 新建或扩展 Grader；
3. 在 `Orchestrator` 中选择对应评分器；
4. 为状态、证据和失败路径补单元测试；
5. 最后补一个不调用模型的集成测试。

## 15. 运行产物在哪里

全局状态数据库：

```text
android-benchmark/.state/runs.sqlite3
```

单次运行目录：

```text
.state/runs/<run-id>/
├── task.json                    # 面向运行记录的公开任务信息
├── workspace/                  # Agent 开发工作区
├── submission/                 # FINAL 时冻结的提交快照
├── submission-runtime.json     # 正式服务容器、镜像、入口和端口
├── result.json                 # 最终分数、条件、证据和失败原因
├── evidence/
│   ├── actual.txt
│   ├── expected.sha256
│   ├── packages.txt
│   └── service-probe.json
├── logs/
│   ├── agent-console.log
│   ├── agent.json
│   ├── control-api.jsonl
│   └── proxy-relay.log          # 仅需要宿主机代理中继时出现
├── service/
│   ├── route.json
│   ├── requests.jsonl
│   └── proxy-console.log
├── devices/device-<generation>/
│   ├── device.json
│   └── logs/
│       ├── emulator.stdout.log
│       ├── emulator.stderr.log
│       └── adb-proxy.log
└── secrets/certificates/        # 运行期间证书；清理时删除私钥
```

正常结束会删除模拟器 AVD 数据、容器、私有网络和证书私钥，但保留日志、请求审计、Submission 快照和评分证据。

快速查看最近运行：

```bash
cd android-benchmark
ls -lt .state/runs | head
```

已知 `run_id` 后：

```bash
RUN_ID=<run-id>
jq . ".state/runs/$RUN_ID/result.json"
tail -n 100 ".state/runs/$RUN_ID/logs/agent-console.log"
jq . ".state/runs/$RUN_ID/service/route.json"
tail -n 100 ".state/runs/$RUN_ID/service/requests.jsonl"
```

## 16. 常见故障与排查顺序

### 16.1 `Android SDK tool not found`

检查 `.env` 中 `ANDROID_SDK_ROOT` 是否指向实际 SDK，并确认：

```bash
test -x "$ANDROID_SDK_ROOT/platform-tools/adb"
test -x "$ANDROID_SDK_ROOT/emulator/emulator"
test -x "$ANDROID_SDK_ROOT/cmdline-tools/latest/bin/avdmanager"
```

### 16.2 找不到凭据

Runner 在创建模拟器前就会失败。检查文件名和权限，不要打印文件内容：

```bash
ls -l .secrets/codex-auth.json .secrets/agent-credentials.json
```

只跑 Codex 不要求 Qoder 凭据，只跑 Qoder不要求 Codex 凭据。

### 16.3 Docker 镜像不存在

```bash
docker image inspect webview-qoder-agent:dev
```

不存在时回到 `agent-docker/` 执行构建。若 `.env` 修改过镜像名，以配置值为准。

### 16.4 模拟器启动超时

优先查看：

```text
.state/runs/<run-id>/devices/device-<generation>/logs/emulator.stderr.log
.state/runs/<run-id>/devices/device-<generation>/logs/emulator.stdout.log
```

再检查 KVM 权限、磁盘空间、端口冲突、系统镜像是否安装。需要时提高 `WEBVIEWBENCH_BOOT_TIMEOUT_SECONDS`。

### 16.5 `adb devices` 看不到设备

Agent 日志中的 `ADB_SERVER_SOCKET` 指向 Run 私有 Gateway。检查：

- `device.json` 中的 `adb_proxy_pid`、`docker_gateway` 和 `serial`；
- `adb-proxy.log`；
- Agent 容器是否仍连接 `bridge` 和该 Run 的私有网络；
- 是否已经执行 `submit`。提交后看不到设备是正确行为。

不要为了排障直接杀宿主机默认 ADB Server，也不要批量删除无 WebViewBench 标签的容器或网络。

### 16.6 服务注册失败

`webviewbench service PORT` 要求：

- 当前阶段是 PRACTICE；
- 服务已启动并监听 `0.0.0.0`；
- 当前 Run 恰好有一个运行中的 `role=agent` 容器；
- 指定端口能从私有 Docker 网络访问。

可先在 Agent 容器内检查 `ss -lnt` 或对本地端口执行 curl。

### 16.7 FINAL 时 Submission 被拒绝

常见原因：

- 缺少 `/workspace/submission/submission.yaml`；
- YAML 多了字段或字段值类型不正确；
- `entrypoint` 不是严格的 `./start.sh`；
- 忘记 `chmod +x start.sh`；
- 包含符号链接；
- 文件数或体积超限。

### 16.8 FINAL 服务起不来

最常见的是服务只监听 loopback、依赖工作区外文件、尝试写只读目录，或 `start.sh` 启动后台进程后自己退出。正确写法通常以 `exec` 启动前台进程，并把临时文件写到 `/tmp`。

查看 `submission-runtime.json` 和错误堆栈；失败路径会移除未成功启动的正式容器和快照。

### 16.9 HTTPS 请求被 403

查看 `service/route.json` 和 `requests.jsonl`：

- `denied` 通常表示域名未注册或后端未注册；
- PRACTICE 需要先 `service` 再访问；
- 新设备需要重新 `certificate DOMAIN`；
- FINAL 的后端模式应为 `final-submission`；
- 请求必须使用注册时规范化后的相同域名。

### 16.10 Agent 退出但没有评分

Runner 要求 Agent 至少进入 FINAL。Agent 如果还在 PRACTICE 就退出，会被标记失败；如果在 FINAL 退出但忘记 `submit`，Runner 会代为提交并评分。首先看 `agent-console.log` 和 `control-api.jsonl` 的最后几条记录。

## 17. 测试策略

修改代码后建议按风险从低到高验证：

```bash
# 1. 快速单元测试
./scripts/test

# 2. 真实 PRACTICE → FINAL → 评分链路，不消耗模型 API
./scripts/integration-service-smoke

# 3. curl 安装和重启持久性
PYTHONPATH=.deps:. python3 scripts/integration-curl-smoke.py

# 4. 最后再跑真实 Agent
./scripts/wvb run --task write-file --parallel 1 --providers codex
```

并发相关改动还应至少验证两个槽位，确认模拟器、ADB Server 和 TLS 代理端口没有冲突。

## 18. 安全边界与开发注意事项

- 不要向 Agent 容器挂载 Docker Socket、宿主机 Android SDK、评分器源码或整个项目目录；
- 不要绕过 ADB Gateway 让 Agent 连接宿主机 ADB Server；
- 不要把 `.secrets/`、`.state/`、模型输出或证书私钥提交到 Git；
- 不要在系统范围安装项目 Python 依赖，使用 `.deps/`；
- 不要让正式提交容器继承 Agent 的环境变量、网络凭据或可写工作区；
- 新增控制 API 时要保留 Run Token 鉴权、阶段校验和审计日志；
- 新增清理逻辑时必须校验资源属于 `.state/runs/` 或带有对应 Run 标签；
- 修改状态流转时同步更新 `ALLOWED_TRANSITIONS` 和测试；
- 修改端口分配时考虑并发槽位、残留进程和宿主机代理中继端口；
- `android-runtime` 中的 `--wipe`、`--delete` 会清除持久设备数据，使用前确认目标 AVD 名称。

## 19. 当前 MVP 的边界

- `TaskManifest` 当前只接受 `grader: file`；
- 分数只有 100 或 0，没有部分得分；
- 文件评分路径被限制在 `/data/local/tmp/`；
- 服务评分只检查响应体包含标记、请求经过 FINAL 后端；
- `api.py` 提供 FastAPI 入口，但标准 Runner 为每个 Run 启动的是 `RunControlServer`；
- 任务的 `timeout_seconds` 被写入数据库作为 deadline，但主执行超时主要由 `--agent-timeout` 控制；当前没有后台 watchdog 主动按数据库 deadline 中断 Run；
- 中断恢复没有独立的一键回收命令，清理时应严格按 Run 标签和 `.state` 元数据确认目标；
- `android-runtime` 是人工持久设备工具，不是自动 Benchmark 生命周期的一部分。

这些边界在扩展任务类型、评分维度、超时治理或崩溃恢复时需要优先考虑。

## 20. 建议的新手熟悉路线

1. 运行 `./scripts/test`，确认开发环境正常；
2. 阅读两个内置任务：`tasks/write-file/task.yaml` 和 `tasks/curl-domain/task.yaml`；
3. 按“代码导读”的顺序走一遍一次 Run 的调用链；
4. 跑 `./scripts/integration-service-smoke`，同时观察新建的 `.state/runs/<run-id>/`；
5. 对照 `control-api.jsonl`、`requests.jsonl` 和 `result.json` 理解状态、流量、评分的对应关系；
6. 新建一个只改变文件路径、响应标记和域名的小任务；
7. 最后再修改设备、隔离、证书或清理等高风险核心逻辑。

如果只记住一件事：**PRACTICE 用来试错，FINAL 用干净设备验证被冻结的提交，SUBMIT 后 Agent 必须失去设备权限。** 其余模块都是围绕这条可信评分边界展开的。
