# 真机固定 CA

真机使用长期保存在服务器上的固定 CA，为每轮测试的新域名签发证书。
手机只需预先安装这一个 CA；后续域名变化不需要重新安装根证书或重启手机。
相关实现位于独立工作树 `WebViewBench-remote-phone-tools`，分支为
`setup/remote-phone-tools`；AVD 仍使用原有的设备申请和证书管理逻辑。
下列命令在仓库根目录执行。

## CA 身份与保存位置

服务器目录为 `android-benchmark/.secrets/physical-device-ca/`，已由 Git 忽略。
目录权限为 `0700`，私钥权限为 `0600`。继续使用已配置的手机时，应保留此目录；
删除工作树前需要安全备份。手机上只保存公开证书，不能复制 CA 私钥。

| 项目 | 值 |
|---|---|
| 证书主体 | `O=WebViewBench, CN=WebViewBench Physical Device Root CA` |
| SHA-256 指纹 | `4F:D7:A9:EA:17:6B:75:5B:C3:D2:B6:6E:2B:7D:92:B2:47:D3:33:F0:81:31:A5:5C:6C:76:65:D9:33:F0:30:A0` |
| Android 主体哈希 | `7efcd9b9` |
| 手机暂存路径 | `/data/local/tmp/cert/7efcd9b9.0` |
| MoveCertificate 处理后的系统路径 | `/system/etc/security/cacerts/7efcd9b9.0` |
| curl 使用的公开 PEM | `/data/local/tmp/webviewbench-root-ca.pem` |

以上指纹对应本次已生成的 CA；在其他环境首次生成的 CA 会有不同指纹。

## 首次配置

先按 [真机工具安装](remote-phone-tools.md) 准备 Magisk 和 MoveCertificate。
`EXPECTED_RO_SERIALNO` 应填写手机实际的 `ro.serialno`，用于防止操作错误设备。

```sh
python3 android-benchmark/scripts/phone-ca.py init
python3 android-benchmark/scripts/phone-ca.py install \
  --serial PHONE_IP:PORT --device-id EXPECTED_RO_SERIALNO
adb -s PHONE_IP:PORT reboot
# 重启后先连接无线调试主页面显示的当前端口，通常无需重新配对。
adb connect PHONE_IP:NEW_PORT
python3 android-benchmark/scripts/phone-ca.py verify \
  --serial PHONE_IP:NEW_PORT --device-id EXPECTED_RO_SERIALNO
```

`install` 只暂存 CA，不自动重启。它会拒绝身份不匹配的设备、模拟器、
非预期的 MoveCertificate 版本和冲突证书。已有 CA 不会被静默重新生成。

## 新域名的证书

可单独签发证书用于诊断：

```sh
python3 android-benchmark/scripts/phone-ca.py issue \
  --domain one.example.com --output android-benchmark/.state/example-run/tls
```

生成的域名证书包含 DNS SAN、`serverAuth` 扩展用途和随机序列号。
证书与域名私钥可供原有服务代理的 `domains` 路由表使用。每轮测试使用独立的
域名私钥和路由，CA 私钥始终留在服务器的私密目录中。

正式真机后端通过 `webviewbench certificate` 等原有接口注册域名，签发的
叶证书有效期为 30 天。上面的独立 `phone-ca.py issue` 诊断命令目前仍使用
365 天有效期，不能据此代替后端的 WebView 兼容性验收。

固定 CA 解决证书信任问题；域名如何进入本轮服务仍由代理和路由配置决定。
忽略系统代理的客户端不会被自动强制转发。

## 独立的端到端验证

构建简单 WebView 应用，并只安装到选定的手机：

```sh
ANDROID_SDK_ROOT=/path/to/sdk bash android-benchmark/tools/ca-smoke/build.sh
adb -s PHONE_IP:PORT install --no-incremental android-benchmark/.state/ca-smoke-build/ca-smoke.apk
PYTHONPATH=/path/to/benchmark-dependencies \
  python3 android-benchmark/scripts/verify-phone-ca.py \
  --serial PHONE_IP:PORT --device-id EXPECTED_RO_SERIALNO
```

构建使用 SDK 平台 `android-36` 和构建工具 `36.0.0`，APK 最低 API 为 29、
目标 API 为 31。验证脚本需要项目依赖 `h11`。它在服务器回环地址的临时端口
启动服务，复用 `ProxyServer`，临时映射手机端口 `19000` 并设置 HTTP 代理。
若该端口已有反向映射，脚本会拒绝覆盖。

验证依次生成两个新域名，检查 curl 包装脚本和使用 Android 默认系统信任的
WebView。第一个成功后才签发第二个，并核对 CA 和手机启动标识 `boot_id`
没有变化。另一个使用无关自签名证书的域名必须触发 WebView SSL 错误。
测试应用会取消 SSL 错误请求，不跳过验证，也没有内置 CA 或自定义信任管理器。

脚本恢复原有全部全局 HTTP 代理字段，只删除自己创建的反向映射，只停止
`org.webviewbench.casmoke`。证据保存在 `.state/phone-ca-validation/<随机标识>/`。
清理失败时会报错，并在 `result.json` 中记录。该脚本持续采集测试应用日志，
不会清空其他应用的日志缓冲区；正式后端释放时的 `logcat -c` 行为见后端文档。

通用 WebView 验证通过，不代表所有业务 App 均兼容。证书固定、自定义信任库
和应用自身代理策略仍需按具体包名及接受 URL 的入口验证。

## Pixel 3 XL 的独立验证记录（2026-09-17）

证据：`android-benchmark/.state/phone-ca-validation/383bb37fd05c0c2e/result.json`。

- 系统 CA 内容与服务器固定 CA 一致。
- `first-383bb37fd05c0c2e.example.com` 的 curl 和默认信任 WebView 检查通过。
- 随后签发的 `second-383bb37fd05c0c2e.example.com` 也通过两项检查。
- 无关自签名证书触发 SSL 错误并被拒绝；该负向用例的代理 TLS 告警符合预期。
- CA 指纹不变，正向检查及最终检查的启动标识均为
  `9af3a07d-5a9c-4fdc-879e-5933e2b3ae85`。
- 原代理已恢复、临时映射已删除、测试应用已停止，清理无错误。

最初验证发现 WebView 启动时存在代理生效时序问题：即便 `ConnectivityManager`
已报告预期代理，立即加载仍可能直接解析 DNS 并失败。测试应用增加了
`ACCESS_NETWORK_STATE` 权限、系统代理日志，并在 WebView 创建后等待 1.5 秒
再加载。证书校验保持启用；写入代理设置不代表新建 WebView 已立即就绪。

## 最新完整流程验证（2026-09-19）

五台设备已完成简单网络任务的 test 和独立 judge，包括新增的 Pixel 2 XL 和
Pixel 3 XL-2。域名 HTTPS、App 启动、WebView 页面和真实 JavaScript 回调均通过，
没有绕过证书校验。正式后端使用 30 天叶证书和 `example.com` 下的测试子域，
避免先前实测遇到的有效期过长及 `.test` 域名非唯一错误。

设备版本、回放结果及清理范围见 [单机真机后端](remote-device-backend.md#验证范围)。
