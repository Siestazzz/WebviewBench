# WebViewBench 网络运行机制详解

本文从网络视角解释 WebViewBench：一个 run 会创建哪些网络、容器为什么有两张“网卡”、
模型 API 请求如何出网、Test 如何访问控制面、Android/WebView 的 HTTPS 请求如何进入提交
服务，以及 Test submission 持久化后，独立 Judge attempt 如何重建网络和 FINAL 路由。

本文以当前源码为准，同时明确已有隔离保证和当前并未实现的网络限制。

配套文档：

- [完整运行流程](RUNTIME_FLOW_GUIDE.zh-CN.md)
- [核心实现](IMPLEMENTATION_GUIDE.zh-CN.md)
- [ADB 运行机制](ADB_RUNTIME_GUIDE.zh-CN.md)
- [Test/Judge 分阶段运行](BATCH_JUDGE_GUIDE.zh-CN.md)

## 1. 一张图看懂四条网络链路

WebViewBench 不是只有一条“容器网络”。一次 run 同时存在四个用途不同的网络平面：

```text
                                 公网模型 API
                                      ▲
                                      │ Docker bridge / 可选宿主代理 relay
                                      │
                          ┌────────── Test 或 Agent Judge 容器
                          │           （bridge + run-private 双网络）
                          │                         ▲
                          │                         │ submission backend
                          │                         │ <container-private-ip>:port
                          │                         │
run-private Docker 网络   │      ┌──────────────────┴──────────────┐
internal bridge           │      │                                 │
                          ├──► gateway:5037                 gateway:8070
                          │    ADB 过滤网关                 Test 控制 API
                          │      │                                 │
                          │      ▼                                 ▼
                          │   私有 ADB Server                  Orchestrator
                          │      │
                          │      ▼
                          │ Android Emulator
                          │      │
                          │      │ HTTPS CONNECT
                          │      ▼
                          │ device 127.0.0.1:19000
                          │      │ adb reverse
                          │      ▼
                          └── 宿主 0.0.0.0:<19000 + slot>
                               TLS service_proxy
                                      │
                                      └──► 当前 Test/Judge backend
```

四条链路分别是：

1. **模型 API 出网链路**：Test/Judge Agent 容器经默认 Docker `bridge` 访问模型服务；
2. **run 控制链路**：Test 经 run-private gateway 的 8070 调用受 Bearer token 保护的控制 API；
3. **设备控制链路**：Test/Judge 经 gateway 的 5037 访问过滤后的单设备 ADB；
4. **Android HTTPS 数据链路**：Android 经 `adb reverse` 到宿主 TLS proxy，再转发到当前容器。

不能把这四条链路统称为“ADB 网络”或“Docker 内网”：它们的监听地址、认证方式、生命周期
和信任边界都不同。

## 2. 网络对象和端口全景

### 2.1 按 slot 分配的宿主端口

默认值为：

```text
Emulator console = 5580  + slot × 2
private ADB Server = 15037 + slot
model proxy relay = 18080 + slot   # 仅宿主代理是 localhost 时创建
TLS service proxy = 19000 + slot
```

### 2.2 每个 run 网络中复用的固定端口

每个 run 都有独立 Docker network，因此以下端口可以在不同 run 的不同 gateway 上重复：

```text
<run-gateway>:5037  ADB 过滤代理
<run-gateway>:8070  Test 控制 API
```

### 2.3 设备和 submission 端口

```text
Android 设备侧代理：127.0.0.1:19000
submission backend：submission.yaml 中可选的 port
```

`submission.yaml` 中的 `port` 不是要发布到宿主的 Docker published port。平台读取容器在
run-private 网络中的 IP，直接访问：

```text
<container-private-ip>:<manifest-port>
```

因此不使用 Docker `-p`/`ports` 映射。

## 3. run-private 网络如何创建

设备分配时，`HostEmulatorBackend.create_network()` 创建：

```text
name:     wvb-<run-id 前 12 位>
driver:   bridge
internal: true
label:    webviewbench.run_id=<run-id>
```

Docker 为网络分配 subnet 和 gateway。平台读取 gateway 地址，将两个宿主进程绑定到该地址：

```text
gateway:5037 -> adb_proxy.py
gateway:8070 -> RunControlServer
```

`internal: true` 表示这个 run-private network 本身不提供普通外网路由。它的主要用途是：

- 让业务容器访问 run 专属 ADB 和控制面；
- 让宿主 TLS proxy 通过容器 private IP 访问提交服务；
- 避免一个 run 通过同一私有网络直接发现另一个 run 的容器。

但业务容器是否能出网还取决于它是否同时连接默认 Docker `bridge`，不能只看这个网络的
`internal` 标志。

## 4. 不同容器实际连接哪些网络

| 容器类型 | 默认 `bridge` | run-private internal | 网络用途 |
|---|---:|---:|---|
| Test Agent | 是 | 是 | 模型 API 出网；ADB、控制面、PRACTICE backend |
| Agent Judge | 是 | 是 | Judge 模型 API 出网；FINAL ADB、FINAL backend |
| File Judge | 否 | 是 | FINAL ADB 和可选 backend；不运行模型 |
| JADX 预反编译 | 否 | 否 | `network_disabled=True` |
| secret/input initializer | 否 | 否 | `network_disabled=True` |

### 4.1 Test Agent 是双网络容器

Test 创建时先指定：

```text
network="bridge"
```

随后在启动前再连接 run-private network。因此它同时拥有：

- 一条经 Docker bridge 的模型 API/一般出网路径；
- 一条到 run-private gateway 和 submission private IP 的内部路径。

### 4.2 Agent Judge 也是双网络容器

Agent Judge 使用相同做法：先接默认 bridge，再连接 run-private network。冻结的 `start.sh`
与 Judge Agent 在同一个容器、同一个 uid、同一组 network namespace 中顺序执行，所以两者
拥有相同网络连接。

这意味着当前实现没有在网络层把“submission 执行阶段”和“Judge 模型阶段”隔开。这个事实
在安全边界章节还会单独说明。

### 4.3 File Judge 只有 run-private 网络

File Judge 创建时直接使用：

```text
network=<run-private-network>
RUN_JUDGE=0
```

它没有显式连接默认 bridge，也不需要模型 API 凭据。其 `start.sh` 仍能访问 FINAL ADB 和作为
HTTPS backend，但不像 Agent Judge 那样由平台提供 bridge 出网路径。

### 4.4 工具容器明确断网

JADX 构建容器以及写入 secret/Judge hidden input volume 的短命 initializer 都设置
`network_disabled=True`。这些容器不参与业务网络，也不能在准备输入时出网。

## 5. 模型 API 出网链路

### 5.1 没有宿主代理时

若宿主进程没有 `HTTPS_PROXY`/`https_proxy`，平台不注入代理环境。Test 或 Agent Judge
通过默认 Docker bridge 的普通 NAT 路径访问 provider API。

### 5.2 宿主代理本身可被容器访问时

若 `HTTPS_PROXY` 指向非 localhost 地址，平台把宿主已有的以下变量按原值传入容器：

```text
HTTP_PROXY HTTPS_PROXY ALL_PROXY NO_PROXY
http_proxy https_proxy all_proxy no_proxy
```

容器能否成功使用该地址取决于 Docker bridge 到代理地址的实际可达性。

### 5.3 宿主代理监听 localhost 时

容器内的 `127.0.0.1` 指向容器自身，不能直接访问宿主 localhost 代理。因此平台：

1. 读取默认 Docker bridge gateway；
2. 在该 gateway 上启动 `tcp_relay.py`；
3. relay 监听 `18080 + slot`；
4. relay 转发到宿主原始 localhost proxy；
5. 把容器的 HTTP/HTTPS/ALL proxy 环境重写成 relay URL。

```text
Agent CLI
  -> http://<docker-bridge-gateway>:<18080 + slot>
  -> tcp_relay.py
  -> 127.0.0.1:<host-proxy-port>
  -> provider API
```

relay 只做 TCP 双向转发，不解析 HTTP、不鉴权、不记录模型请求正文。它的生命周期与对应
Test/Judge 容器调用绑定，容器结束后由 `AgentRunner` 终止。

### 5.4 为什么要向 NO_PROXY 加 run gateway

平台总会把当前 `device.docker_gateway` 加入大写和小写 `NO_PROXY`。否则容器访问：

```text
http://<run-gateway>:8070
tcp://<run-gateway>:5037
```

可能被错误送往外部 HTTP proxy。ADB client 不一定遵循 HTTP proxy，但控制 API 使用 curl，
必须明确绕过模型 API 代理。

## 6. Test 控制面的网络路径

`RunControlServer` 只在 Test Agent 存活期间启动，监听：

```text
http://<run-gateway>:8070
```

Test 容器获得：

```text
WEBVIEWBENCH_API=http://<run-gateway>:8070
WEBVIEWBENCH_TOKEN=<per-run bearer token>
```

容器内 `/usr/local/bin/webviewbench` 用 curl 调用六类操作：

```text
GET  /v1/run
GET  /v1/site/requests
POST /v1/certificates
POST /v1/service
POST /v1/loopback
POST /v1/device/final
```

每次请求必须包含：

```http
Authorization: Bearer <run-token>
```

控制面同时依赖两层边界：

- 网络层：只绑定当前 run 的 Docker gateway；
- 应用层：使用高熵 per-run token，并用常量时间比较验证。

控制 API 不监听 `0.0.0.0`，也不在 Judge 阶段运行。Test worker 离开控制服务的 context
manager 后关闭 server，冻结 submission 并清理 Test run；后续 Judge run 不恢复这个控制面。

## 7. Android HTTPS 代理链路的准备

### 7.1 在设备上配置 localhost proxy

每次设备启动完成后，平台执行：

```bash
adb reverse tcp:19000 tcp:<19000 + slot>
adb shell settings put global http_proxy 127.0.0.1:19000
```

Android App/WebView 若遵循系统 HTTP proxy，其 CONNECT 请求会进入设备 localhost:19000，
再由 adbd reverse 到宿主 slot 对应端口。

系统安装的 curl 使用额外 wrapper，明确执行：

```bash
/system/bin/curl.bin --proxy http://127.0.0.1:19000 ...
```

因此 benchmark curl 不依赖 curl 自己读取 Android 全局设置。

### 7.2 宿主 service proxy

`RunServiceManager.start_proxy()` 为每个 run 启动一个宿主 Python 进程：

```text
service_proxy.py --port <19000 + slot> --route route.json --audit requests.jsonl
```

当前 `service_proxy.py` 的默认 listen host 是：

```text
0.0.0.0
```

所以它不是只绑定 loopback 或 run gateway；实际外部可达性还取决于宿主防火墙、路由和运行
环境。这是当前实现需要明确知道的暴露边界。

### 7.3 已申请域名重路由，其他域名透明放行

代理接受 HTTPS 使用的 HTTP `CONNECT`，也接受普通 HTTP proxy 请求。HTTPS 客户端把目标域名
直接交给 proxy：

```http
CONNECT example.test:443 HTTP/1.1
```

service proxy 用 CONNECT target 中的 domain 查 `route.json`：

- 域名已通过 `webviewbench certificate` 申请时，连接已经记录的 Test/Judge backend IP；
- 域名未申请时，若配置 `runtime.upstream_proxy`，通过该 HTTP 上游代理建立隧道；否则直接
  连接原始域名和端口。两种情况都不终止目标 TLS；仅允许
  `runtime.public_passthrough_ports` 中的端口，且 DNS 结果必须至少包含一个公网地址；
- 域名已申请但 backend 尚未就绪时返回 403，绝不回退到真实公网域名。

因此，申请域名不需要通过公共 DNS 解析到 Test/Judge 容器，也不会把 submission 暴露成同名
公网服务；未申请域名则保留 Android 正常访问公网的能力。

注意，这只适用于真正使用 HTTP proxy 的客户端。绕过系统 proxy 的原始 socket、UDP 或自行
实现的网络栈，不会自动进入这条 CONNECT/TLS 审计链路。

## 8. 域名、CA 和 TLS 终止

### 8.1 域名注册

Test 调用：

```bash
webviewbench certificate DOMAIN
```

平台会规范化域名并拒绝：

- IP 地址；
- wildcard；
- `localhost`、`.local`、`.internal`；
- Docker/ADB 内部服务名；
- 非完整域名或非法 label。

### 8.2 每个 run 独立 CA

平台为 run 创建一套 CA，并按注册域名签发 leaf certificate。Test run 的 CA 被安装进
PRACTICE Android；Test 提交时只把已注册域名保存到 `submission-context.json`，不持久化
可供 Judge 复用的私钥。每个 Judge run 会为这些域名重新生成自己的 CA/leaf 证书，并安装到
fresh FINAL Android。

route 中保存 leaf cert/key 路径：

```json
{
  "domains": {
    "example.test": {
      "cert": "/host/run/.../example.test.cert.pem",
      "key": "/host/run/.../example.test.key.pem"
    }
  },
  "backend": null
}
```

service proxy 收到 CONNECT 后返回 `200 Connection Established`，使用对应 leaf certificate
作为 TLS server 与 Android 客户端握手。它终止 TLS，再把解密后的 HTTP 流量转发给内部
backend。

这是一条 run 内的受控 MITM 链路，不是到真实域名服务器的端到端 TLS。私钥在 run cleanup
时删除。

## 9. PRACTICE backend 如何注册

Test submission 服务必须先在容器中监听 manifest 计划使用的端口，然后调用：

```bash
webviewbench service PORT
```

平台执行：

1. 校验端口范围；
2. 按 run label 查找正在运行的 Test Agent 容器；
3. 要求恰好找到一个；
4. 读取该容器在 run-private network 中的 IP；
5. 把 `route.json.backend` 写成 `<private-ip>:PORT`。

典型 route：

```json
{
  "domains": {
    "example.test": {
      "cert": "/host/run/.../example.test.cert.pem",
      "key": "/host/run/.../example.test.key.pem"
    }
  },
  "backend": {
    "host": "172.30.0.3",
    "port": 8080,
    "mode": "practice-test-agent",
    "container": "wvb-claude-..."
  }
}
```

平台不探测端口是否已经监听，也不等待 `/healthz`。如果 Agent 先注册、后启动服务，请求可能
在窗口期内得到连接错误。推荐顺序是：

```text
服务开始监听 -> 本地确认 -> webviewbench service PORT -> 从 Android 发请求
```

## 10. 一次 PRACTICE HTTPS 请求的完整过程

假设已注册 `example.test` 和 Test 容器的 8080：

```text
1. Android App/WebView 请求 https://example.test/path
2. Android 全局 proxy 产生 CONNECT example.test:443
3. 请求进入设备 127.0.0.1:19000
4. adb reverse 转到宿主 127.0.0.1:<19000 + slot>
5. service_proxy 读取最新 route.json
6. proxy 检查 domain 已注册且 backend 非空
7. proxy 使用 run leaf cert 与 Android 完成 TLS 握手
8. proxy 解析 TLS 内的 HTTP/1 请求与消息边界
9. proxy 连接 Test private IP:8080
10. proxy 流式转发 request/response body，保持客户端长连接
11. proxy 逐请求向 requests.jsonl 写入 domain、request line、scheme 和 backend
```

未注册域名根据 samples CSV 的 `network_route` 选择出口：`direct` 直连，
`upstream` 通过 `runtime.upstream_proxy`。该字段只控制 App 公网流量；
Agent 调用模型的 HTTP(S) 代理保持独立。未注册请求不写请求审计，代理不会为它签发证书或终止 TLS。
“域名已经注册但 backend 为 null”时返回 HTTP 403，避免申请域名
在切换阶段意外泄漏到真实公网。上游代理拒绝 CONNECT 的 `kind=upstream-denied` 诊断写入 proxy console；TLS、
socket、route 解析错误同样写入 proxy console 诊断日志，不进入 requests.jsonl。

上游代理必须在统一 YAML 中显式配置，不从 `HTTP_PROXY`/`HTTPS_PROXY` 环境变量隐式继承：

```yaml
runtime:
  upstream_proxy: http://127.0.0.1:7897  # 不需要时设为 null
  public_passthrough_ports: [80, 443]
  device_loopback_port_min: 20000
  device_loopback_port_max: 20999
  loopback_relay_port_base: 22000
```

当前只接受不带用户名、密码、路径或 query 的 `http://host:port`。这样认证信息不会进入配置快照
或运行状态；需要认证的上游应通过本机无认证 relay 暴露给 benchmark。

公网 ACL 会拒绝 loopback、私网、链路本地、CGNAT、保留地址和不在白名单中的端口，并记录
`kind=target-denied` 到 proxy console，不写请求审计。使用上游代理时，本机先验证域名至少解析到一个
公网地址，再把原始域名交给上游解析，避免本地受限 DNS 将国外站点解析到错误地址。普通 HTTP 会剥离
`Proxy-Authorization`、`Proxy-Connection` 和其他 hop-by-hop 头，并强制单请求连接关闭；
因此 keep-alive 的后续请求不会未经解析地穿过代理。

### 10.1 AVD localhost 的受控回传

Android 全局代理和系统 curl wrapper 都排除 `localhost,127.0.0.1,::1`，所以 App 请求
`127.0.0.1` 默认访问 AVD 自身，不会被 service proxy 解释成宿主 loopback。需要模拟“APK
访问本机服务”时，Test Agent 先让服务监听在自己的容器端口，再调用：

```bash
webviewbench loopback 20080 8080
```

平台只允许 `device_loopback_port_min..device_loopback_port_max` 内一个映射，并通过可信宿主
ADB 创建 `AVD tcp:20080 -> host run-scoped HTTP/HTTPS 审计入口 -> 当前容器 HTTP tcp:8080`。
同一设备端口支持 HTTP 与 HTTPS；TLS 由平台使用包含 loopback IP SAN 的 run 证书终止，
安装 CA 可能重启设备。公共 `tcp_relay.py` 和 ADB 代理保持独立。提交清单同时声明
`device_loopback_port: 20080` 和 `port: 8080`；冻结时二者必须与 PRACTICE 注册一致，延迟 Judge
再在全新 FINAL AVD/容器上按持久化端口重建，绝不持久化旧容器 IP 或 relay 进程。

Agent 所见 ADB gateway 允许普通 `shell/push/pull`，但拒绝自建/删除 forward/reverse、
`root/unroot/remount/tcpip/reboot` 等服务。`su` 当前没有被禁止，不能把这一层描述为 Android
root 权限隔离边界。

## 11. route.json 为什么能动态更新

`route.json` 是宿主控制面与长期运行的 service proxy 之间的数据接口。每次写入都采用：

```text
route.tmp -> write complete JSON -> replace route.json
```

service proxy 每接受一个新连接都会重新读取文件，因此同一个活跃 run 内无需重启 proxy 就能
完成 backend 更新：

```text
Test run：backend=null -> PRACTICE Test backend
Judge run：backend=null -> GRADING Judge backend
```

原子 replace 防止 proxy 读到只写了一半的 JSON。它不保证 backend 已 ready，只保证读取到一份
完整配置。Test 和 Judge 使用不同 run ID、不同 `route.json` 和不同 service proxy；不存在把
Test route 文件原地切换给延迟 Judge 的过程。

## 12. SUBMITTED 到独立 Judge run 的网络重建

### 12.1 Test final 成功后

平台冻结 submission 并立即终止 PRACTICE ADB proxy。Test 最多再存活约 5 秒，但已不能通过
ADB gateway 操作设备。随后：

- Test 容器被删除；
- Test 的模型 proxy relay 被停止；
- Test 控制 API 被关闭；
- PRACTICE Emulator 和私有 ADB Server 被销毁；
- Test service proxy 被停止，私钥被删除；
- Test run-private Docker network 被删除；
- 冻结 submission、域名列表、route 和 requests audit 等磁盘证据保留。

此时 Test run 进入 `SUBMITTED`，没有活的 gateway、backend 或代理可供后续 Judge 依赖。

### 12.2 Judge run 的 fresh FINAL 网络

`wvb judge --batch <batch_id>` 为每个 attempt 创建新的 Judge run。它从当前 Judge 调度器取得
slot，创建新的 run-private network、ADB proxy 和 service proxy，克隆 fresh FINAL AVD，
重新建立 `adb reverse`。平台读取源 Test run 的域名列表，在 Judge run 下生成新 CA 和 leaf
证书并安装到 FINAL；源 Test 的 CA、gateway 和 route 都不会复用。

### 12.3 Judge backend 的建立顺序

Agent Judge 的当前顺序是：

```text
create Judge container on bridge
  -> connect run-private network
  -> container.start()
  -> Docker 分配 private IP
  -> route_container() 读取非空 IP
  -> route.json backend=final-judge
```

必须在 `container.start()` 后读取 IP。created-but-not-started 容器的 IP 可能为空；当前代码
遇到空 IP 会显式抛 `SubmissionError`。

但 `container.start()` 与容器 entrypoint 并发，所以不能保证 backend route 一定先于
`start.sh` 的第一条指令写好，也不保证 manifest port 已监听。需要接受入站请求的 `start.sh`
必须自行启动服务并等待 ready。

### 12.4 submission 未声明 port

若冻结 manifest 没有 `port`：

```text
route.json.backend = null
```

start.sh 仍可通过 ADB 完成纯设备任务，但所有需要 submission backend 的 CONNECT 请求都会
被 proxy 拒绝。

## 13. FINAL 宿主探针如何确认请求确实进入 Judge

file grader 可从宿主经本 Judge run 的 service proxy 执行等价请求：

```bash
curl \
  --proxy http://127.0.0.1:<19000 + slot> \
  --cacert <run-ca.pem> \
  https://<registered-domain>/__webviewbench_grader__
```

评分不只检查 curl 返回码和 body，还检查 `requests.jsonl` 是否存在：

```json
{
  "kind": "request",
  "domain": "example.test",
  "backend": {"mode": "final-judge"}
}
```

这能区分“响应内容碰巧正确”和“请求确实经过 FINAL Judge backend”。它不是完整流量证明或
pcap，只是应用层路由审计。

## 14. 请求审计记录什么、不记录什么

文件位置：

```text
.state/runs/<run-id>/service/requests.jsonl
```

只记录 Agent 已注册入口的 HTTP/1 请求（包含请求头与正文）：

- `kind=request, route_type=domain`：已注册域名的 HTTP 或 HTTPS 请求。
- `kind=request, route_type=loopback`：注册 loopback 端口的 HTTP 或 HTTPS 请求。

每条包含 timestamp、scheme、authority、method、path、request line 和 backend，loopback
还包含 device_port。记录表示平台已连接 backend 并开始转发，不表示响应成功或漏洞成功。
未注册公网流量不写审计；拒绝、TLS 和协议错误进入独立 console 诊断日志。

`webviewbench requests` 默认读取尾部最多 200 条，内部接口上限 1000 条。Judge 若发现该文件，
会只读挂载到 `/run/requests.jsonl`。

当前审计不是抓包系统：

- 保存请求正文（单次请求上限 100 MiB），不保存响应正文；
- 不记录所有 TCP 字节；
- 不观察绕过 proxy 的 Android 网络；
- 不替代 FINAL 设备上的独立行为验证。

请求记录的 `headers` 是保留重复项的原始请求头列表；`body` 按 `body_encoding`（UTF-8 或 Base64）解码，`body_bytes` 为捕获字节数，`body_complete` 表示正文是否完整，`trailers` 保存分块请求尾部头。正文去除 HTTP 分块传输帧，不解压 Content-Encoding；响应内容和升级后的 WebSocket 数据不记录。

## 15. 当前网络安全边界

### 15.1 已有保证

- 每个 run 有独立 internal Docker network；
- 容器通过 private IP 路由 submission，不发布 Docker host port；
- ADB gateway 和控制 API 绑定到当前 run gateway；
- 控制 API 还要求 per-run Bearer token；
- ADB 在协议层固定到单一 serial；
- HTTPS proxy 只为已注册域名终止 TLS；
- 每个 run 使用独立 CA 和 leaf private key；
- route 更新使用原子替换；
- Judge backend 只在容器启动并获得非空 private IP 后写入；
- JADX 和 secret/input initializer 明确断网；
- Test/Judge 容器结束后，对应 localhost model-proxy relay 会被终止。

### 15.2 `internal` 不等于业务容器完全断网

Test 和 Agent Judge 同时连接默认 Docker bridge，所以它们仍有平台提供的出网路径。
run-private network 的 `internal=True` 只限制那张网络本身，不会覆盖第二张 bridge 网卡。

因此当前实现不能声称：

```text
Test 无法访问公网
Agent Judge 的 start.sh 无法访问公网
```

File Judge 只有 private network，才没有这条显式 bridge 路径。

### 15.3 Agent Judge 的 submission 与 Judge 共享网络

Agent Judge 容器先运行不可信冻结 `start.sh`，再启动 Judge Agent；二者同 uid、同 mount、同
network namespace。由于 Judge 容器连接 bridge，`start.sh` 也继承该连接和代理环境。

所以当前隔离强项是“Test 容器与 Judge 容器分离、FINAL fresh、snapshot 只读”，不是
“submission 进程与 Judge 进程网络隔离”。如果威胁模型要求 submission 不能出网或不能接触
Judge 网络环境，需要额外拆分执行容器、网络 namespace 或实施 egress policy；当前代码没有
做到这一层。

### 15.4 service proxy 当前监听所有宿主接口

`service_proxy.py` 默认绑定 `0.0.0.0:<19000 + slot>`，且数据面没有 Bearer token。它不是只
允许 adb reverse 来源；不过未注册目标仍受公网地址和端口 ACL 限制，不能把该代理直接用于
访问宿主 loopback、Docker 私网或链路本地地址。

在不可信局域网或共享宿主场景，仍应依赖宿主防火墙限制这些端口，或后续把监听地址收紧到
专用接口。当前代码本身没有验证 client source 必须来自 adbd reverse。

### 15.5 model proxy relay 是 bridge 级入口

localhost proxy relay 监听默认 Docker bridge gateway 的 `18080 + slot`，没有应用层认证。
理论上同一宿主 bridge 上的其他容器若知道地址和端口也可能访问。它依赖短生命周期、宿主
Docker 信任边界和 slot 端口隔离，不是 per-run private network 内的强认证服务。

### 15.6 Android 全局 proxy 不是完整防火墙

它只能影响遵循 Android HTTP proxy 的客户端。系统 curl wrapper 被明确强制走 proxy，但目标
App 可以使用忽略 proxy 的网络库、原始 socket 或非 HTTP 协议。`requests.jsonl` 中没有记录
不等于设备完全没有联网。

### 15.7 端口 slot 只在单次阶段调度器内协调

一次 `wvb test` 的 Test worker 和一次 `wvb judge` 的 Judge submission worker，分别在各自
进程内用 slot queue 避免端口冲突。同一 batch 的 `judge.lock` 只防止两个进程同时评分该批次；
它不是全局端口锁。两个不同 batch 或 Test/Judge 进程若同时从 slot 0 启动，仍可能争用
Emulator、ADB Server、relay 或 service proxy 端口。

## 16. 常见误解

### “run-private 是 internal，所以 Agent 不能上网”

不正确。Test 和 Agent Judge 还有默认 bridge 网络。

### “测试域名必须配宿主 DNS 或 `/etc/hosts`”

不需要。使用 HTTP proxy 时，CONNECT target 自带域名，proxy 用 route.json 直接选择 backend。

### “service PORT 会发布一个宿主端口”

不正确。平台记录容器 private IP 和内部端口，不使用 Docker published port。

### “注册 service 后平台会等到它健康”

不正确。PRACTICE Test run 和 GRADING Judge run 都不做 submission 端口健康等待。

### “安装 CA 后请求仍是端到端 TLS 到真实域名”

不正确。run proxy 使用 leaf certificate 终止 TLS，再把明文 HTTP 转发到 submission backend。

### “requests.jsonl 是完整网络 trace”

不正确。它是 CONNECT/TLS backend 的请求行审计，不是 pcap，也看不到绕过 proxy 的流量。

## 17. 排障清单

### 17.1 查看容器网络

```bash
docker network inspect wvb-<run-id-prefix>
docker inspect <test-or-judge-container>
```

重点确认：

- run network 是否 `Internal: true`；
- Test/Agent Judge 是否同时出现在 `bridge` 和 run network；
- backend container 在 run network 中是否有非空 IP；
- route.json 中 IP 是否与 Docker inspect 一致。

### 17.2 查看宿主监听

```bash
ss -ltnp
```

重点端口：

```text
15037 + slot  private ADB Server
18080 + slot  可选模型 proxy relay
19000 + slot  TLS service proxy
run gateway:5037  ADB proxy
run gateway:8070  Test control API
```

### 17.3 查看 route 和网络审计

```text
.state/runs/<run-id>/service/route.json
.state/runs/<run-id>/service/requests.jsonl
.state/runs/<run-id>/service/proxy-console.log
.state/runs/<run-id>/logs/control-api.jsonl
.state/runs/<run-id>/logs/proxy-relay.log
.state/runs/<run-id>/judge-logs/proxy-relay.log
```

### 17.4 典型故障对应关系

| 现象 | 优先检查 |
|---|---|
| Agent 模型 API 连接失败 | bridge 网络、代理环境、`proxy-relay.log`、宿主 HTTPS_PROXY |
| `webviewbench status` 超时 | run gateway:8070、NO_PROXY、control server 生命周期 |
| Android CONNECT 得到 403 | 该 domain 已注册，但当前 route backend 为空 |
| TLS 证书错误 | CA 是否安装到当前 generation、leaf domain、设备时间 |
| `[Errno -5]` 或 backend host 为空 | Judge 是否先 start 再 route、private IP 是否分配 |
| connection refused | backend port 未监听或服务提前退出；平台不做健康等待 |
| PRACTICE 可用、Judge FINAL 不可用 | start.sh 是否自包含、manifest port、Judge route mode |
| 宿主 probe 成功但 Android 不通 | adb reverse、Android global proxy、客户端是否遵循 proxy |
| requests audit 没记录 | 请求可能未走 proxy，或在 CONNECT/TLS 前就失败 |
| 两个独立 benchmark 同时异常 | 检查 slot 宿主端口是否跨进程冲突 |

## 18. 对应源码地图

| 网络主题 | 源码位置 |
|---|---|
| run-private network 创建 | `android-benchmark/webviewbench/device.py` |
| ADB gateway | `android-benchmark/webviewbench/adb_proxy.py` |
| Android proxy 与 adb reverse | `android-benchmark/webviewbench/device.py` |
| Test/Judge 网络连接和模型 proxy relay | `android-benchmark/webviewbench/agent.py` |
| 模型出网 TCP relay | `android-benchmark/webviewbench/tcp_relay.py` |
| loopback HTTP/HTTPS 审计入口 | `android-benchmark/webviewbench/loopback_proxy.py` |
| HTTP/1 转发与请求审计 | `android-benchmark/webviewbench/http_audit.py` |
| Test 控制 API | `android-benchmark/webviewbench/control_server.py` |
| 域名、backend route、宿主 probe | `android-benchmark/webviewbench/services.py` |
| CONNECT、TLS 终止和请求审计 | `android-benchmark/webviewbench/service_proxy.py` |
| run CA 和 leaf certificate | `android-benchmark/webviewbench/certificates.py` |
| SUBMITTED/Judge 网络重建 | `android-benchmark/webviewbench/orchestrator.py` |
| Android curl 强制代理 wrapper | `android-benchmark/assets/android/x86_64/curl-wrapper` |

## 19. 一句话总结

WebViewBench 用 run-private internal network 承载 ADB、Test 控制面和 submission backend，
用默认 Docker bridge 承载 Test/Agent Judge 的模型 API 出网，用 `adb reverse` 把 Android 的
localhost HTTP proxy 接到宿主 TLS service proxy，再由动态 route.json 把解密后的请求在
Test run 的 PRACTICE 指向 Test backend、在独立 Judge run 的 FINAL 指向 Judge backend；
未申请域名由 service proxy 通过可选上游代理或直连方式透明访问原目标，只有申请域名会被
重路由和 TLS 终止；
Test 提交后所有活网络资源都会释放，Judge 按持久化域名重建新网络和证书。这套设计实现了
run 级地址隔离、单设备 ADB 和可审计的 HTTPS 重路由，但当前并未实现业务容器严格断网、
submission 与 Agent Judge 的网络隔离、service proxy 的来源认证或跨进程全局端口锁。
