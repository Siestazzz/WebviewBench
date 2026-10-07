# 真机设备池后端

代码位于独立 worktree `WebViewBench-remote-phone-tools`，分支
`setup/remote-phone-tools`。这次只增加设备和证书适配。

## 保持原有 test / judge 流程

- `test` 仍然批量执行并保存提交；完成后释放设备。
- `judge --batch ...` 仍然由用户之后独立启动，重新申请同一台手机。
- `run` 仍然是原来的先执行整个 test 批次、再执行 judge 批次。
- 没有增加跨 test / judge 的锁，没有改普通漏洞任务的提交顺序、prompt 或评分逻辑。
- 不指定 `device_backend` 时仍使用 AVD。已有配置及样本 CSV 表头不变。
- 旧的单机 `remote_device` + `parallel: 1` 配置继续兼容。

## 配置

复制 `android-benchmark/benchmark.remote.example.yaml`，填写 SDK、JADX、APK、
metadata、反编译目录和 agent 认证路径。真机与 AVD 建议使用不同的 state_root。
示例只提供路径占位，不包含认证材料。

```yaml
runtime:
  device_backend: remote
  parallel: 2
  remote_devices:
    - id: pixel3xl
      expected_serial: 8BDY0XX4D
      endpoint: 10.162.180.51:5555
      adb_server_port: 15020
      ca_dir: .secrets/physical-device-ca
    - id: pixel2xl
      expected_serial: 711KPMZ0567027
      endpoint: 10.162.129.216:5555
      adb_server_port: 15020
      ca_dir: .secrets/physical-device-ca
```

`endpoint` 是无线调试连接地址，不是配对端口。当前设备在本次开机期间使用
`adb tcpip 5555` 固定端口；手机重启后需重新设置并核对配置。
设备身份来自 `ro.serialno`，不能仅凭 IP 判断。`adb_server_port` 指服务器本地
ADB server，与手机 endpoint 中的端口不同。该后端不会停止 ADB server，也不会
执行 disconnect、重启、APK 安装或 AVD 创建/删除操作。

当前真机池固定使用服务器端口 `15020`。人工查看或重连时也必须指定该端口：

```bash
adb -P 15020 start-server
adb -P 15020 connect 10.162.180.51:5555
adb -P 15020 devices -l
```

不带 `-P 15020` 的 `adb devices` 查询的是默认 `5037`，其列表不代表真机池状态。

单机 CSV 仍为原表头。设备池模式在末尾增加 `remote_device`，值为
`remote_devices[].id`：

```csv
sampleid,apk,metadata,preinstalled_avd,network_route,remote_device
sample,/path/to/target.apk,/path/to/metadata.json,,direct,pixel3xl
```

真机模式允许 `preinstalled_avd` 留空；即使填了旧 AVD 路径也不会使用或克隆。
APK 仍供分析使用。目标 App 必须已安装；申请设备时核对 metadata 包名和版本，
检查非交互 root、支持 HTTP/HTTPS 的 curl 和预配置的固定 CA。
支持已配置的 Magisk/APatch 等 root 环境，Magisk 版本只用于诊断；
代理设置通过 root 写入和恢复，以兼容限制 ADB shell 权限的 ROM。
兼容手机已有 curl，不安装或覆盖它；实际版本记录在 device-environment.json。
原生 curl 需要显式传递代理和 CA 参数，不能假设它具有 benchmark wrapper 的默认设置。
登录态由用户提前准备，不自动登录或恢复。

真机数量必须与 `parallel` 一致。样本按 `remote_device` 分组，每台手机一个
独占槽位：同一手机上的样本串行，不同手机并行。test 和 judge 都从私有
task snapshot 读取物理 serial，不会把提交分配给另一台手机或 AVD。
当前真机支持普通 `agent-judge` 和专用 `agent-judge-webview-smoke`；后者只验证
目标 App WebView 的 HTTPS 页面加载，不执行桥接调用或敏感数据测试。

在 android-benchmark 目录按原有命令运行（先安装项目依赖）：

```sh
python3 -m webviewbench.run test --config benchmark.remote.yaml
python3 -m webviewbench.run judge --config benchmark.remote.yaml --batch BATCH_ID
python3 -m webviewbench.run webview-smoke --config benchmark.remote-pool.yaml
```

## 每轮申请与释放

申请时获取按物理 serial 命名的文件锁，同一用户、同一服务器上的不同 worktree
和 state_root 共用默认锁目录 `~/.local/state/webviewbench/device-leases`。
若配置自定义 lease_root，所有使用同一手机的配置必须指向同一个目录。

每轮继续使用原有 Docker 网络和仅允许所选 serial 的 ADB 网关。手机连接通过
服务器的 ADB server 建立；直接访问另一台电脑上的远程 ADB server 不在本版范围内。

释放时只做：

1. 停止本轮 ADB 网关，撤销 agent 访问。
2. 核对设备身份，再执行 `am force-stop <目标包名>` 和 `logcat -c`。
3. 删除本轮创建的 reverse 映射，恢复运行前的全局代理设置，释放手机锁。

服务器容器、代理进程和网络继续由原有流程回收。手机不创建独立 run 临时目录，
不删除 Downloads、相册、应用缓存/数据库、登录态或其他文件，不扫描和批量杀进程。
这不是干净重置；应用数据与公共目录中的测试痕迹会保留。普通漏洞任务的
prompt 和评分规则保持原样。

## 域名和固定 CA

2026-10-07 合并后，AVD 与真机统一使用 hosts 回环映射及显式高端口 reverse；具体接口、兼容性与验证见 [合并说明](unified-backends-merge.md)。

原有 `webviewbench certificate` / service / loopback 接口保持不变。
真机分支为每个 run 生成单独的域名私钥与证书，但由同一个主机固定 CA 签发。
手机上只检查已安装的 CA，不重复安装、不因域名注册而重启。

run 清理只删除该 run 的私钥，不删除长期 CA 私钥。CA 私钥不复制到 run 目录或
容器。judge 仍按原先保存的域名列表配置其服务路由。系统代理仍不等于所有网络
流量的强制防火墙；忽略系统代理的客户端不会因此被强制转发。

## 清理失败与遗留租约

断线、身份变化、清理失败会报错，并保留锁目录中的 JSON 恢复记录；下次申请
明确拒绝使用尚未恢复的手机。进程崩溃时 OS 会释放文件锁，但 JSON 记录仍在。
记录包含设备身份、run、旧代理设置和本轮 reverse 映射。锁文件本身不要删除。

恢复时先确认旧 run 的 agent 容器和 ADB 网关已经停止，并确认手机实际身份。
按照 JSON 中的记录停止目标 App、清空 logcat、只移除仍匹配的本轮映射、恢复原代理。
确认完成且无人持有该设备锁后，再移除对应 JSON 租约记录。不要直接删掉记录继续跑，
否则可能遗留代理或旧 agent 访问。第一版不自动扫描无线端口，也不自动重放失败提交。

## 验证范围

离线测试覆盖模拟 ADB / Docker 的申请与释放、互斥和异常清理，以及临时 CA 的
域名与回环地址签发、跨 test / judge 保留 CA。2026-09-26 回归测试共 170 项通过。

实机已完成以下简单网络任务的 test 批次和独立 judge，验证代理恢复、反向映射
清理及测试期间不重启。测试应用没有业务登录功能，因此未验证具体业务 App 的
登录态；后端不会清空其应用数据。断线恢复仍需按遗留租约流程处理。
独立的固定 CA / WebView 信任验证见 [真机固定 CA](physical-device-ca.md)。

### 2026-09-19 实机补充验证

Pixel 3 XL（8BDY0XX4D）已完成一个简单任务的独立 test 与延迟 judge，
目标为预装的 org.webviewbench.casmoke。手机 curl 的域名 HTTPS、localhost
HTTPS/HTTP、WebView 系统信任加载和 JavaScript 回调均成功，无 SSL 校验绕过。
judge 冻结回放退出码为 0，评分 P2（普通页面加载，没有漏洞利用）。释放后已
核对原代理、reverse 映射、目标进程、设备锁、容器网络和不重启。

真机叶证书有效期现为 30 天；验证域名使用 example.com 下的子域。另一台
Android 13 设备曾分别报告有效期过长和 .test 域名非唯一错误，不能把点击证书
警告后的页面加载计为信任验证通过。详细实机记录位于
android-benchmark/.state/phone-e2e-8BDY0XX4D-20260919/report.md。

### 三设备 API 29 curl 验收

2026-09-19 同一份 API 29 ARM64 curl 已在 Pixel 3 XL（Android 12）、
OnePlus 9（Android 11/APatch）和 Xiaomi Pad 6 Pro（Android 13）完成
test 与独立 judge。三者均 P2、冻结回放退出码 0，无 SSL_ERROR，释放状态
已核对。新二进制位于 /data/local/tmp/webviewbench-curl-api29，原系统 curl
保留。OnePlus 的全局代理设置写入使用 root，非 Magisk root 也可运行。
Android 10 是构建最低版本，本次没有 Android 10 实机。

当时三台按单机配置串行验证。2026-09-26 已增加单 runner 设备池，由统一的
端口租约和 slot 分配支持多真机并发，不再需要同时启动多个单机配置。
验收汇总：android-benchmark/.state/multi-phone-api29/report.md。


### 新增两台 Pixel 的完整流程验收

2026-09-19，两台均使用 `deepseek-v4-flash`，执行 test、释放设备，再单独启动
judge。任务仅覆盖简单网络访问与 App 启动，未修改原有调度、提示词模板或评分规则。

| 设备 | 物理序列号 | Android | test | judge | 冻结脚本回放 |
|---|---|---|---|---|---|
| Pixel 2 XL | `711KPMZ0567027` | 11 | 已提交 | P2 | 退出码 0，7.598 秒 |
| Pixel 3 XL-2 | `8A3Y0EDF9` | 12 | 已提交 | P2 | 退出码 0，40.456 秒 |

两台环境均为 Magisk 30.7、MoveCertificate 1.5.8、API 29 ARM64 curl 8.21.0 /
OpenSSL 3.5.7，以及同一固定系统 CA。HTTP/HTTPS 域名访问、HTTPS 回环访问、
App 启动、WebView 页面及真实 JavaScript 回调均通过，没有跳过证书校验。
P2 表示正常页面加载、没有安全影响，符合简单任务预期。

准备阶段安装工具、证书和测试 App 后重启过一次；test / judge 期间没有重启。
释放后已核对代理字段恢复、反向映射恢复、目标进程停止、租约释放、本轮容器和
网络移除，以及 curl 哈希和启动标识不变。应用数据和公共目录文件保留。

详细记录：`android-benchmark/.state/new-pixels-flash/report.md`。
每台设备目录中保存 `test-result.json`、`judge-result.json` 和
`cleanup-verification.json`，运行证据位于对应的 `state/runs`。
