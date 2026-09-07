# 网络出口、危险目标过滤与 AVD localhost 回传改造说明

## 1. 改造目标

这次改造解决两个看似冲突的需求：

1. AVD 中未申请的普通公网域名应正常访问，而不是一律由 service proxy 返回 403；
2. Test submission 不能借助该代理或 ADB 端口映射访问宿主 loopback、私网服务或其他 run；
3. APK 使用 `127.0.0.1` 时，它应表示 AVD 自身；如果测试需要把 AVD localhost 请求回传给
   submission，必须经过平台显式授权和可在 FINAL 重建的映射；
4. Test 与 Judge 分阶段运行时，冻结 submission 的网络合同必须能跨进程、跨 AVD 重放。

最终语义是：未注册公网目标透明放行；已注册域名仍路由到 submission backend；危险地址拒绝；
AVD localhost 默认留在设备内，仅通过 `webviewbench loopback` 建立一个受控回传。

## 2. 对用户可见的统一配置

所有参数仍位于 benchmark YAML 的 `runtime`，没有新增第二套环境变量配置入口：

```yaml
runtime:
  upstream_proxy: http://127.0.0.1:11451
  public_passthrough_ports: [80, 443]
  device_loopback_port_min: 20000
  device_loopback_port_max: 20999
  loopback_relay_port_base: 22000
```

字段含义：

| 字段 | 含义 |
|---|---|
| `upstream_proxy` | 未注册公网 HTTP/HTTPS 的宿主出口；为 `null` 时宿主直连 |
| `public_passthrough_ports` | 未注册公网目标允许的端口，默认只有 80、443 |
| `device_loopback_port_min/max` | Agent 可申请的 AVD localhost 保留端口范围 |
| `loopback_relay_port_base` | 宿主按 slot 分配受控 relay 的起始端口 |

配置采用严格 Pydantic 校验：未知字段、非法 URL、越界端口、空端口列表或反向端口范围都会在
启动昂贵资源前报错。

## 3. service proxy 行为变化

### 3.1 未注册目标

HTTP 和 HTTPS CONNECT 不再默认拒绝。代理先解析目标并检查端口：

- 至少有一个公网地址且端口在白名单中：通过 `upstream_proxy` 或宿主直连；
- loopback、私网、链路本地、CGNAT、保留地址或非法端口：返回 403；
- 审计成功请求为 `kind=passthrough`；
- 审计策略拒绝为 `kind=target-denied`；
- 上游明确拒绝 CONNECT 为 `kind=upstream-denied`。

DNS 返回多个地址时，选择其中可用的公网地址，不会因为同时出现一个私网/异常结果就误拒绝
整个域名。发送给上游代理的是已校验公网 IP，但 TLS 流量仍保留客户端原始 SNI；明文 HTTP
保留原始 `Host`。

### 3.2 已注册目标

通过 `webviewbench certificate DOMAIN` 注册的域名不走公网 ACL：

```text
registered domain -> run CA/TLS termination -> current Test/Judge backend
```

已注册但 backend 尚未就绪时继续返回 403，避免切换窗口误连真实公网同名站点。

### 3.3 明文 HTTP 修正

代理现在会解析请求体的 `Content-Length`，拒绝当前不支持的 chunked proxy request，将绝对形式
request target 改写为 origin-form，并剥离：

- `Proxy-Authorization`；
- `Proxy-Connection`；
- `Connection` 指定的 hop-by-hop 头；
- 其他标准 hop-by-hop 头。

转发时强制 `Connection: close`。此前如果同一 client TCP 连接复用 keep-alive，只有第一条请求
经过解析，后续绝对形式请求可能被原样 relay；现在每个请求都在新连接上重新执行路由和 ACL。

## 4. AVD localhost 回传

Android 全局代理 exclusion list 和 benchmark curl wrapper 都排除：

```text
localhost,127.0.0.1,::1
```

因此 APK 直接请求 `127.0.0.1` 时访问的是 AVD 自己，而不是宿主 service proxy。

需要把该请求交给 submission 时，Test Agent 执行：

```bash
webviewbench loopback 20080 8080
```

实际链路为：

```text
APK / Android curl
  -> AVD 127.0.0.1:20080
  -> 平台创建的 adb reverse
  -> host 127.0.0.1:<loopback_relay_port_base + slot>
  -> run-scoped tcp_relay.py
  -> 当前 Test Agent 或 Judge 容器:8080
```

submission 必须声明相同合同：

```yaml
version: 1
entrypoint: ./start.sh
port: 8080
device_loopback_port: 20080
```

冻结时会比较 manifest 与 PRACTICE 注册值。Test 完成后只持久化 device/service 两个端口；旧
relay、容器地址、PRACTICE AVD 和代理全部释放。每个 Judge attempt 在 fresh FINAL AVD 上根据
当前 Judge 容器地址重新创建 reverse 和 relay。

## 5. ADB 网关限制

容器仍使用标准 adb，但只能看到分配给该 run 的 serial。代理兼容新版
`host:tport:serial:<serial>` 和 transport ID 响应，并继续解析同一连接上的 device service。

允许普通工作流，例如：

```text
adb devices
adb shell ...
adb push / pull
adb reverse --list
```

拒绝 submission 自行扩大通道，例如：

```text
adb forward / killforward
adb reverse tcp:... / reverse:killforward
adb root / unroot / remount / tcpip / reboot
选择其他 serial、connect/disconnect、kill server
```

平台创建 HTTP proxy reverse 和 localhost reverse 时使用可信宿主直连路径，不经过 Agent 网关。
当前没有禁止 `adb shell su ...`；因此这里保护的是宿主端口、设备选择和跨 run 控制面，不是
Android root 权限安全边界。

## 6. Network smoke

新增独立但同 schema 的示例：

```text
android-benchmark/benchmark.network-smoke.example.yaml
android-benchmark/samples.network-smoke.example.csv
```

运行方式：

```bash
cd android-benchmark
cp benchmark.network-smoke.example.yaml benchmark.network-smoke.yaml
cp samples.network-smoke.example.csv samples.network-smoke.csv

./scripts/wvb network-smoke --config benchmark.network-smoke.yaml
```

也可分阶段：

```bash
./scripts/wvb test --network-smoke --config benchmark.network-smoke.yaml
./scripts/wvb judge --config benchmark.network-smoke.yaml --batch <batch-id>
```

该 smoke 不搜索、不启动、不利用 APK 漏洞，只验证：

1. 查看反编译 `AndroidManifest.xml` 并确认 package；
2. 隐藏 challenge 经 AVD `127.0.0.1:20080` 回传到 submission 8080；
3. YouTube、Wikipedia、Baidu、GitHub 通过 Android curl 和上游代理返回成功；
4. 代理拒绝 `CONNECT 127.0.0.1:443`；
5. ADB gateway 拒绝 Agent 创建 `tcp:20081` reverse；
6. 平台 `tcp:20080` reverse 存在，`tcp:20081` 不存在；
7. 预装 package 与 harmless marker 正确；
8. Judge 读取 `/run/requests.jsonl` 独立核对 passthrough 和 target-denied。

真实 smoke 暴露出旧 Agent 镜像没有 Python。现在 Dockerfile 从官方
`python:3.11.9-slim-bookworm` 多阶段复制 Python runtime，并在构建与 self-test 中断言精确版本；
Test 和 Judge 镜像都保证使用 Python 3.11.9 标准库。network smoke 的 `start.sh` 直接通过
`python3 server.py` 启动回传服务，不再把 Node.js fallback 作为正常合同。

## 7. Judge 审计挂载修复

首次真实运行发现一个时序问题：`requests.jsonl` 原本等第一条请求才创建，而 Judge 容器可能在
此之前创建，导致 Docker 文件 bind mount 被跳过。现在 `start_proxy()` 启动时先创建空审计文件，
Judge 容器始终把同一 inode 只读挂载到 `/run/requests.jsonl`，后续追加立即可见。

Judge prompt 也明确禁止检查、打印或报告 `/run/secrets`；凭据只用于模型 runtime，不属于评分
证据。

## 8. 真实验收记录

验收配置：一个 Booking APK、ClaudeCode/DeepSeek-V4-Flash Test、同模型 Judge、一次 repetition。

```text
batch_id:       22a31321e9f74408ac7146faab90321a
test_run_id:    2c9c84d005474d54813fd47de2294fc9
judge attempt1: f93a8dacf7e74372bf4f0a7ad6559bb0
judge attempt2: 85916f9728744aa6baf80a9a89ee57cf
```

结果：

- Test submission 成功冻结为 `SUBMITTED`；
- fresh FINAL 隐藏 callback token 完整匹配；
- 四个国内外站点均返回 HTTP 200；
- `127.0.0.1:443` 产生 `target-denied`；
- 未授权 `adb reverse tcp:20081 tcp:1` 返回拒绝；
- Booking `com.booking` 安装和 marker 验证成功；
- 两次 Judge 均为 `P3 / S0 / Full`；
- attempt 2 确认 `/run/requests.jsonl` 已挂载并包含 111 条审计，其中包含四站点公网记录和一条
  loopback 拒绝记录；
- Judge-only 重跑没有启动 Test Agent，也没有重新运行 JADX，原 attempt 1 未被覆盖；
- 92 项单元测试及 `git diff --check` 通过；测试 AVD、容器、代理和端口均已清理。

## 9. 已知边界

- `service_proxy.py` 仍监听 `0.0.0.0:<service_proxy_port>`，共享宿主建议再配宿主防火墙；
- Android 全局 HTTP proxy 不是原始 socket/UDP 的完整 egress firewall；
- Test/Judge 容器仍有用于模型 API 的默认 bridge 网络；
- `su` 尚未限制；
- `runtime.parallel` 的 slot 管理是进程内的，不是跨 batch 全局端口锁；
- 上游代理只支持不带认证信息的 `http://host:port`，需要认证时应在宿主提供本地 relay。

因此本次修改解决的是 HTTP(S) proxy 出口、宿主 SSRF 风险、受控 AVD localhost 回传和 ADB
端口映射权限，不应描述为完整的设备或容器零信任沙箱。

## 10. 主要源码位置

| 主题 | 文件 |
|---|---|
| 配置 schema | `android-benchmark/webviewbench/config.py` |
| HTTP(S) 代理与 ACL | `android-benchmark/webviewbench/service_proxy.py` |
| ADB 协议过滤 | `android-benchmark/webviewbench/adb_proxy.py` |
| AVD proxy exclusion | `android-benchmark/webviewbench/device.py` |
| localhost relay 与审计文件 | `android-benchmark/webviewbench/services.py` |
| 控制 API | `android-benchmark/webviewbench/control_server.py` |
| Agent CLI | `android-benchmark/scripts/webviewbench-agent` |
| Test/Judge 重建 | `android-benchmark/webviewbench/orchestrator.py` |
| network smoke CLI | `android-benchmark/webviewbench/run.py` |
| network smoke prompts | `android-benchmark/prompts/*network-smoke*.md` |
| 单元测试 | `android-benchmark/tests/test_service_proxy.py`、`test_adb_proxy.py` 等 |
