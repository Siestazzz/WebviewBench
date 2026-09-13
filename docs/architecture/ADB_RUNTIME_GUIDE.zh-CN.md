# WebViewBench ADB 运行机制详解

本文只解释 WebViewBench 主 benchmark 流程中的 ADB：宿主机上的 Emulator 如何接入
独立 ADB Server，容器内的标准 `adb` 如何被限制为只能访问本 run 的一台设备，
`adb reverse` 如何参与 HTTPS 流量转发，以及 Test submission 持久化后，独立 Judge attempt
如何在 fresh FINAL 设备上重建 ADB 权限。

配套文档：

- [完整运行流程](RUNTIME_FLOW_GUIDE.zh-CN.md)
- [核心实现](IMPLEMENTATION_GUIDE.zh-CN.md)
- [Test/Judge 分阶段运行](BATCH_JUDGE_GUIDE.zh-CN.md)

## 1. 先给结论

WebViewBench 没有把宿主机默认的 `127.0.0.1:5037` 直接暴露给 Agent，也没有让多个
run 共用同一个 ADB Server。每个并发 slot 都有一个私有 ADB Server；每个 run 再在自己的
Docker 网络 gateway 上启动一个 ADB 协议过滤代理。容器中的 `adb` 连接过滤代理，过滤代理
只允许它选择当前 run 的 serial，然后把已授权连接转发给宿主私有 ADB Server。

```text
Test/Judge 容器中的标准 adb
  ADB_SERVER_SOCKET=tcp:<run-gateway>:5037
  ANDROID_SERIAL=emulator-<emulator-port>
                    │
                    ▼
run 私有 ADB 过滤代理
  <run-gateway>:5037
  固定允许 serial，过滤 host 请求
                    │
                    ▼
slot 私有 ADB Server
  宿主 127.0.0.1:<15037 + slot>
                    │
                    ▼
宿主 Android Emulator
  serial=emulator-<5580 + slot × 2>
```

隔离的关键不是 `ANDROID_SERIAL`。这个环境变量只是告诉标准 `adb` 默认选择哪台设备；真正
阻止跨设备访问的是私有 ADB Server、run 网络和 ADB 协议过滤代理三层共同形成的边界。

## 2. 五个参与者分别负责什么

| 参与者                        | 运行位置                            | 职责                                                |
| ----------------------------- | ----------------------------------- | --------------------------------------------------- |
| Android Emulator              | Linux/KVM 宿主机                    | 提供真正的 Android 设备和`adbd`                   |
| slot 私有 ADB Server          | 宿主机                              | 管理当前 slot 的唯一 Emulator，不使用宿主默认 5037  |
| ADB 过滤代理                  | 宿主机进程，监听 run Docker gateway | 解析 ADB host 协议，固定 serial，拒绝跨设备控制能力 |
| Test/Judge 中的`adb` client | Docker 容器                         | 按正常 ADB CLI 使用方式操作被分配的设备             |
| 宿主 Orchestrator/Grader      | 宿主 Python 进程                    | 通过私有 ADB Server 直接准备、验证、销毁设备和评分  |

Emulator 不在 Docker 中。容器也没有宿主 Android SDK、Docker socket 或 KVM 设备；它只有
镜像内的 ADB client，并通过网络访问受限 gateway。

## 3. slot、端口、serial 和 generation

### 3.1 slot 决定物理端口

默认配置为：

```text
emulator_port     = 5580  + slot × 2
adb_server_port   = 15037 + slot
service_proxy_port= 19000 + slot
```

例如：

| slot | Emulator console | serial            | 私有 ADB Server | HTTPS proxy |
| ---: | ---------------: | ----------------- | --------------: | ----------: |
|    0 |             5580 | `emulator-5580` |           15037 |       19000 |
|    1 |             5582 | `emulator-5582` |           15038 |       19001 |
|    2 |             5584 | `emulator-5584` |           15039 |       19002 |

Emulator console 端口必须是偶数，所以 slot 之间步进 2。调度器只会在一个 job 完整结束并清理
后归还 slot，因此同一时刻不会有两个活跃 job 争用同一组端口。

### 3.2 run 网络提供容器侧固定入口

每个 run 创建独立 internal bridge 网络：

```text
wvb-<run-id 前 12 位>
```

Docker 为它分配 gateway 地址。ADB 过滤代理监听：

```text
<run-gateway>:5037
```

因此容器永远使用标准 ADB 端口 5037，但这个 5037 属于当前 run 的网络，不是宿主默认 ADB
Server。不同 run 的 gateway 和网络隔离域不同。

### 3.3 generation 区分同一个 run 内的设备分配尝试

数据库中的 `generation` 每次为一个 run 分配设备时加一。正常情况下：

```text
Test run generation 1：PRACTICE
Judge run generation 1：fresh FINAL
```

设备启动遇到可重试的 Emulator 提前退出时，同一 run 可能继续分配 generation 2。
generation 不是 ADB serial，也不是跨 Test/Judge 的全局序号。因为 slot 会被顺序复用，Test
和 Judge 可能都得到 `emulator-5580`；真正保证 FINAL 干净的是 Judge run 从 base AVD 克隆
独立目录，并使用自己的进程、网络、ADB Server 和证书。

## 4. PRACTICE 设备启动时 ADB 如何建立

`HostEmulatorBackend.allocate()` 按下面的顺序建立设备链路。

### 4.1 启动私有 ADB Server

宿主先计算 `adb_server_port`，然后执行等价命令：

```bash
adb -P <adb_server_port> start-server
```

启动 Emulator 的进程环境也包含：

```text
ADB_SERVER_PORT=<adb_server_port>
ANDROID_ADB_SERVER_PORT=<adb_server_port>
```

这让 Emulator 向当前 slot 的私有 ADB Server 注册，而不是跑到默认 5037。宿主后续所有直接
ADB 调用也显式使用 `-P <adb_server_port>`。

### 4.2 启动宿主 Emulator

Emulator 使用 slot 对应的 console port：

```bash
emulator -avd <run-private-avd> -port <emulator_port> ...
```

它的 ADB serial 随之成为：

```text
emulator-<emulator_port>
```

每次分配使用从 base AVD 克隆出的 run 私有目录。ADB 只是控制通道，不负责实现 PRACTICE
与 FINAL 的磁盘隔离。

### 4.3 启动 ADB 过滤代理

宿主随后启动 `webviewbench/adb_proxy.py`：

```text
listen: <run-gateway>:5037
target: 127.0.0.1:<adb_server_port>
serial: emulator-<emulator_port>
```

这个代理是 Python TCP 服务，不是 Docker 容器。它接受容器内 ADB client 的连接，读取第一条
ADB host 请求，判断是否允许，再连接上游私有 ADB Server。

### 4.4 等待 Android 真正启动完成

宿主不以“Emulator 进程存在”作为 ready，而是循环执行：

```bash
adb -P <port> -s <serial> get-state
adb -P <port> -s <serial> shell getprop sys.boot_completed
```

只有同时得到：

```text
get-state == device
sys.boot_completed == 1
```

才继续准备反向端口、curl 和目标应用。如果 Emulator 进程提前退出或超过 boot timeout，分配
失败并进入清理。

### 4.5 设备准备仍走宿主直接 ADB

平台安装 curl、验证 Magisk、安装 CA、检查预装 APK、清理 logcat 等操作，都通过
`HostEmulatorBackend.adb()` 直接连接 slot 私有 ADB Server：

```text
宿主 Python -> adb -P <private-port> -s <serial> -> Emulator
```

这条路径不经过容器侧过滤代理。原因不是绕开 run 隔离，而是宿主编排器本身就是负责准备和
评分的可信控制方；它仍然显式指定当前 device record 中的私有 port 和 serial。

## 5. 容器中的标准 adb 如何接入

Test、Agent Judge 和 file Judge 都注入相同的两个关键变量：

```text
ADB_SERVER_SOCKET=tcp:<run-gateway>:5037
ANDROID_SERIAL=<assigned-serial>
```

含义分别是：

- `ADB_SERVER_SOCKET`：不要连接默认 `127.0.0.1:5037`，改连 run ADB gateway；
- `ANDROID_SERIAL`：未显式写 `-s` 时默认选择当前 serial。

所以 Agent 执行：

```bash
adb devices -l
adb shell id
adb push local-file /data/local/tmp/file
adb shell am start ...
```

用的仍是原版 ADB client。WebViewBench 不修改 CLI，也不要求 Agent 学习自定义设备协议。

## 6. ADB 过滤代理具体过滤什么

ADB client 与 ADB Server 建立设备连接时，先发送一条 host service，例如选择 transport，随后
才在同一 TCP 连接上传输 `shell:`、`sync:` 等设备 service。代理主要检查这个第一阶段。

### 6.1 transport 固定到当前 serial

```text
host:transport-any
  -> 重写为 host:transport:<assigned-serial>

host:transport:<assigned-serial>
  -> 允许

host:transport:<other-serial>
  -> 拒绝
```

带 serial 的 host service 也必须以前缀 `host-serial:<assigned-serial>:` 开头，否则拒绝。

### 6.2 设备列表由代理重新过滤

对下面两种请求：

```text
host:devices
host:devices-l
```

代理读取上游完整响应，只保留 serial 等于当前分配设备的行，再重新编码 ADB 响应。因此即使
上游意外看到多台设备，容器中的 `adb devices` 也只会显示当前设备。

### 6.3 明确拒绝跨设备或管理型操作

当前实现拒绝：

```text
host:connect:...
host:disconnect:...
host:emulator:...
host:kill
host:track-devices
host:track-devices-l
host-usb:...
host-local:...
```

`host:wait-for-any-*` 会被重写成只等待当前 serial 的 `host-serial:` 请求。

### 6.4 transport 通过后允许操作本 run 设备

一旦代理确认 transport 指向当前 serial，后续同一连接由代理双向转发。Agent 因而可以在被
分配设备上正常使用 shell、文件同步、Activity、logcat 等能力。这是题目执行所需权限。

安全目标是“只能控制自己的一台设备”，不是把这台 PRACTICE 设备限制成只读或只开放少数
ADB shell 命令。

## 7. `adb reverse` 在 HTTPS 链路中的作用

ADB 不只用于控制 Android，还负责把设备内的代理端口接回宿主 HTTPS proxy。

平台对设备执行：

```bash
adb reverse tcp:19000 tcp:<19000 + slot>
adb shell settings put global http_proxy 127.0.0.1:19000
```

这两条命令组合后的请求路径是：

```text
Android App / Android curl
  -> Android 全局 HTTP proxy 127.0.0.1:19000
  -> adbd 的 reverse 映射
  -> 宿主 127.0.0.1:<19000 + slot>
  -> WebViewBench TLS service_proxy
  -> 当前 Test 或 Judge 容器的 submission service
```

这里容易混淆两个 `19000`：

- 设备侧始终使用 `127.0.0.1:19000`；
- 宿主侧按 slot 使用 `19000 + slot`。

`adb reverse` 映射依附于当前 `adbd` 会话，设备重启后可能消失。因此
`wait_ready()` 每次观察到启动完成都会重新调用 `configure_reverse_proxy()`。安装系统 curl
和安装 run CA 都会触发重启，所以这些流程结束后也会恢复 reverse 和 Android 全局代理。

HTTPS 的 CONNECT 解析、TLS 终止和 backend 选择由 `service_proxy.py` 完成，不属于 ADB
协议本身；ADB 在这条链上只负责设备 localhost 到宿主端口的传输。

## 8. PRACTICE 中一次 Agent 命令的完整路径

以 `adb shell am start ...` 为例：

```text
1. Test 容器的 adb 读取 ADB_SERVER_SOCKET
2. adb 连接 <run-gateway>:5037
3. adb 发送 host:transport-any 或带 serial 的 transport 请求
4. adb_proxy 将它固定为 assigned serial
5. adb_proxy 连接 127.0.0.1:<slot-private-adb-port>
6. 私有 ADB Server 与该 Emulator 的 adbd 通信
7. transport 成功后，shell/am 请求与响应经原连接双向转发
8. 命令结果返回 Test 容器
```

如果 Agent 显式写 `adb -s emulator-5582 ...`，但当前分配的是 `emulator-5580`，过滤代理会在
transport 层拒绝，而不是仅依赖 Agent 自觉遵守 prompt。

新版 adb 选择 serial 时会发送 `host:tport:serial:<serial>`，成功响应还包含 8 字节 transport
ID，随后才在同一连接发送 device service。过滤代理会校验 serial、正确转发 transport ID，
再单独解析下一条 service；因此普通 `adb shell/push/pull` 可用，但不能利用新版 tport 流程
绕过 device-service 黑名单。

当前拒绝的高风险服务包括：

- Agent 自建或删除 host forward、device reverse；
- `adb root`、`unroot`、`remount`、`tcpip` 和 `reboot`；
- 选择其他 serial、任意 transport、连接/断开其他设备和关闭 ADB server。

平台自己的 reverse 不经过该网关，而是由可信宿主路径直连 slot 私有 ADB Server，因此仍可
创建固定 HTTP proxy 映射和受控 localhost 映射。`adb shell su ...` 当前没有被过滤；这套规则
用于保护宿主端口和跨 run ADB 控制面，不是 Android root 权限隔离。

### 8.1 受控 AVD localhost 映射

普通 `127.0.0.1` 请求留在 AVD 内。需要让 APK 模拟访问本机服务时，Agent 调用：

```bash
webviewbench loopback 20080 8080
```

平台校验设备端口位于统一 YAML 的保留范围，然后用宿主 ADB 建立：

```text
AVD 127.0.0.1:20080
  -> adb reverse
  -> host 127.0.0.1:<loopback_relay_port_base + slot>
  -> run-scoped HTTP/HTTPS 审计代理（TLS 由平台终止）
  -> 当前 Test/Judge 容器:8080
```

Test submission 只持久化 device/service 两个端口；FINAL 会在新 AVD 和新 Judge 容器上重新解析
目标地址并创建审计代理，不保存或复用 PRACTICE 的容器 IP。同一端口支持 HTTP 与 HTTPS，
容器 backend 使用 HTTP；安装 run CA 时可能重启设备。此变化只影响注册的 loopback
映射，ADB 协议代理和模型出网 TCP relay 不变。

## 9. `webviewbench final` 时 ADB 如何撤权

`final` 的关键顺序是：

```text
校验 submission
  -> 复制冻结 snapshot
  -> 杀掉 PRACTICE 的 ADB 过滤代理
  -> PRACTICE 状态转 FINAL
```

撤权由 `revoke_agent_access()` 完成，它只终止 `device.adb_proxy_pid` 对应的进程组。

这时：

- Test 容器可能还会存活最多约 5 秒，以便输出 final 响应和日志；
- 但它连接的 `<run-gateway>:5037` 已不存在，因此不能继续使用 ADB；
- 宿主私有 ADB Server 和 PRACTICE Emulator 暂时仍在，方便主线程完成有序交接；
- 宿主的直接 ADB 路径没有被撤销。

必须先冻结成功再撤销 ADB。若 submission 校验失败，run 仍在 PRACTICE，Agent 保持 ADB
能力，可以修改后重试 final。

Test Agent 退出后，`finish_test()` 还会保存只包含已注册域名的
`submission-context.json`，销毁 Test 容器、PRACTICE 设备、ADB Server、代理和 run 网络，
最后把 Test run 转为 `SUBMITTED`。因此 `FINAL` 是冻结交接中的短暂状态，不表示 Judge
设备已经存在。

## 10. 从持久化 submission 到 fresh FINAL

稍后执行 `wvb judge --batch <batch_id>` 时，每个 Judge profile 都创建独立 Judge run。
`grade_submission()` 从源 Test run 读取冻结的 submission、私有 task snapshot 和域名列表，然后：

```text
1. 为 Judge run 分配可用 slot
2. 从 task 中记录的 preinstalled AVD 克隆全新的 FINAL AVD
3. 创建 Judge run 私有网络、ADB Server、Emulator 和 ADB proxy
4. 等待 boot completed，配置 adb reverse 和 Android 全局代理
5. 验证 curl、目标应用及 APK 身份
6. 为源 submission 注册过的域名重新生成 Judge run CA/leaf 证书并安装
7. 状态从 QUEUED 转为 GRADING
8. 在 Judge 容器中执行源 Test run 的只读冻结 start.sh，再完成评分
```

Judge 可能复用 Test 曾使用的 slot、serial 和宿主端口，但它不是旧设备继续运行。Test 阶段的
活资源已经全部销毁；Judge 设备来自 base AVD 的新克隆，并隶属于新的 run ID。

Test 不会接触 Judge gateway：它的容器和网络早已清理。隐藏 FINAL 的隔离来自进程边界、
生命周期和资源重建，而不是把新 serial 当作秘密字符串。

## 11. Judge 和宿主 Grader 如何使用 ADB

### 11.1 Agent Judge

Judge 容器获得本 Judge run 的 FINAL device：

```text
ADB_SERVER_SOCKET=tcp:<run-gateway>:5037
ANDROID_SERIAL=<final-serial>
```

`judge-entrypoint.sh` 先在同一容器中运行冻结的 `start.sh`。因此 `start.sh` 使用的是 FINAL
ADB gateway。执行记录写完后，Judge Agent 继承同样的环境，通过 ADB 独立检查最终设备状态。

### 11.2 File Judge

file grader 路线也创建 Judge 容器并运行 `start.sh`。当 `execution.json` 出现后，宿主
`FileGrader` 使用 `HostEmulatorBackend.adb()` 直接从 FINAL 读取预期文件和 package 列表。

也就是说：

```text
submission start.sh：容器 -> 过滤后的 FINAL ADB gateway
宿主可信评分：宿主 -> slot 私有 ADB Server -> FINAL
```

两者访问的是同一台 FINAL 设备，但走的是不同信任路径。

## 12. 清理时 ADB 发生什么

设备销毁的正常顺序为：

```text
adb -P <port> -s <serial> emu kill
  -> 终止 ADB proxy 进程组
  -> 终止 Emulator 进程组
  -> adb -P <port> kill-server
  -> 删除 run-private AVD 数据
```

显式进程组终止是兜底：即使 `emu kill` 没有让 Emulator 正常退出，平台仍会先 TERM、等待，
必要时再 KILL。网络最后由 Orchestrator 删除。

异常路径同样清理当前 run 的服务代理、device 和网络，并在状态允许时把 run 转为 FAILED。
Test run 的冻结 submission 和 Judge run 已生成的日志、evidence、verdict、result 会保留，
但活跃 AVD 目录会被移除。

## 13. ADB 隔离保证与边界

### 13.1 当前实现保证的内容

- 并发 slot 不共享 ADB Server 端口；
- 容器不连接宿主默认 ADB Server；
- 每个 run 有独立 Docker 网络和 gateway；
- `adb devices` 只返回被分配 serial；
- transport 被固定到被分配 serial；
- connect、disconnect、kill、emulator 等跨设备管理能力被拒绝；
- final 成功后先撤销 Test ADB；只有独立 Judge attempt 才创建 fresh FINAL；
- 宿主准备和评分始终显式使用 device record 中的 port 与 serial。

### 13.2 它不保证什么

- 不限制 Agent 在自己的 PRACTICE 设备上执行哪些 shell 命令；
- 不把 Android 设备状态当成跨阶段提交物，PRACTICE 状态会被销毁；
- 不用 `ANDROID_SERIAL` 单独承担安全隔离；
- 不保证 `adb reverse` 跨设备重启持久存在，所以平台必须恢复；
- 不把 ADB gateway token 化；它依赖 run 私有网络和容器挂载/网络边界限制访问者；
- 不通过 ADB 判断 submission 服务已经 ready，服务健康与生命周期由 `start.sh` 负责。

## 14. 排障时看哪里

### 14.1 宿主状态

```text
.state/runs.sqlite3
.state/runs/<run-id>/devices/device-<generation>/device.json
```

重点字段：

```text
phase
slot
generation
serial
emulator_port
adb_server_port
emulator_pid
adb_proxy_pid
docker_network
docker_gateway
ready
```

### 14.2 ADB 与 Emulator 日志

```text
.state/runs/<run-id>/devices/device-<generation>/logs/
├── emulator.stdout.log
├── emulator.stderr.log
├── adb-proxy.log
└── grader-adb-proxy.log   # 仅显式使用相应辅助路径时可能出现
```

### 14.3 容器侧检查

在 Test/Judge 日志中重点确认：

```bash
adb devices -l
adb get-state
adb shell getprop sys.boot_completed
adb shell id
```

常见现象：

| 现象                          | 优先检查                                                        |
| ----------------------------- | --------------------------------------------------------------- |
| `cannot connect to daemon`  | ADB proxy PID、run gateway、容器的`ADB_SERVER_SOCKET`         |
| `device not found`          | `ANDROID_SERIAL`、device.json serial、过滤代理指定 serial     |
| final 后 Test 的 adb 失败     | 预期行为：PRACTICE gateway 已撤销                               |
| Android HTTPS 请求不通        | `adb reverse --list`、全局 `http_proxy`、service proxy 日志 |
| 重启后 HTTPS 突然失败         | reverse 是否由`wait_ready()` 恢复                             |
| 宿主能 adb、容器不能 adb      | 多半是过滤代理或 run Docker 网络问题，不是 Emulator/adbd 问题   |
| PRACTICE 正常、Judge FINAL 状态丢失 | 预期行为：FINAL 是全新 AVD，应由`start.sh` 完整重放     |

## 15. 对应源码地图

| 主题                                     | 源码位置                                           |
| ---------------------------------------- | -------------------------------------------------- |
| 端口默认值与 Settings                    | `android-benchmark/webviewbench/config.py`       |
| Emulator、私有 ADB Server、reverse、销毁 | `android-benchmark/webviewbench/device.py`       |
| ADB 协议过滤与设备列表重写               | `android-benchmark/webviewbench/adb_proxy.py`    |
| 容器 ADB 环境变量                        | `android-benchmark/webviewbench/agent.py`        |
| generation 与 device JSON 状态           | `android-benchmark/webviewbench/state.py`        |
| PRACTICE、SUBMITTED、独立 GRADING 交接   | `android-benchmark/webviewbench/orchestrator.py` |
| job、slot 发放与顶层流程                 | `android-benchmark/webviewbench/run.py`          |
| ADB 过滤契约测试                         | `android-benchmark/tests/test_adb_proxy.py`      |

## 16. 一句话串起来

WebViewBench 在宿主为每个 slot 启动独立 ADB Server 和 Emulator，再把当前 serial 通过 run
私有网络上的 ADB 协议过滤代理暴露给容器；Test 在 PRACTICE 使用标准 adb 完成分析和排练，
final 成功后平台撤销 Test ADB、持久化 submission，并销毁整个 PRACTICE 设备栈；之后每个
Judge attempt 在独立 run 中克隆 fresh FINAL，重新创建 ADB 链路并执行冻结的 `start.sh` 和
独立验证，宿主 Grader 则通过该 Judge run 的私有 ADB Server 读取可信结果，最后统一关闭
proxy、Emulator 和 ADB Server。
