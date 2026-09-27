# 四台真机网络与 VPN 验证

验证日期：2026-09-21。

四台手机的 Wi-Fi、默认路由和校园网 DNS 均正常，公网 IP 可达。原 Pixel 3 XL
上的 Clash 配置已于 2025-10-02 到期，63 个旧节点域名均无法解析；这才是 VPN
不可用的原因，不是四台手机统一出现 DNS 故障。

复用服务器当前有效配置后，适配 Clash for Android 2.5.12 Premium：移除旧核心
不支持的一个 VLESS 节点，并把一个主机别名解析为 IP。最终保留 51 个 Trojan / VMess
节点。配置和 APK 的私密备份位于 `android-benchmark/.secrets/clash-seed/`，该目录
由 Git 忽略，配置内容与凭据不得写入文档或日志。

| 设备 | 当前连接地址 | Clash | VPN | 百度 | Google | GitHub |
|---|---|---|---|---|---|---|
| Pixel 3 XL | `10.162.180.51:5555` | 2.5.12 Premium | `tun0` | 200 | 204 | 200 |
| OnePlus 9 | `10.162.215.87:5555` | 2.5.12 Premium | `tun0` | 200 | 204 | 200 |
| Pixel 3 XL-2 | `10.162.178.9:5555` | 2.5.12 Premium | `tun0` | 200 | 204 | 200 |
| Pixel 2 XL | `10.162.129.216:5555` | 2.5.12 Premium | `tun0` | 200 | 204 | 200 |

四台均已授予 `ACTIVATE_VPN`，Clash 显示运行中。连接测试经 VPN 的 fake-IP DNS
链路完成。未开启 Android 的始终开启 VPN 或阻止无 VPN 连接，避免 Clash 异常时
同时切断无线 ADB；手机重启后若 Clash 未自动恢复，需要重新打开并启动。

OnePlus 原有的 `com.github.kr328.clash.foss` 保留，新增版本包名为
`com.github.kr328.clash`。未卸载旧版或清除其数据。

## Root 暂停状态

2026-09-21，应测试 App 稳定性要求，四台手机的 root 已临时关闭：

- 三台 Pixel 执行 `magisk --stop`，当前 `su` 不存在，Magisk 管理器已禁用。
  该状态持续到下次重启；重启会重新加载 Magisk、模块和 root。
- OnePlus 将 APatch 的 shell 与 App 授权设为拒绝，禁用 APatch 管理器，并禁用
  LSPosed 与 Zygisk Next 后重启。重启后已确认 `su` 不存在且注入进程未运行。
- 四台关闭 root 后均重新启动 Clash，VPN 网络保持正常。

root 关闭期间，真机 benchmark 的 root、系统 CA 和 Magisk curl 模块检查无法通过。
恢复 root 后需要重新核对 MoveCertificate、固定 CA 与 curl，再运行 benchmark。
