# 远程 Android 模拟器使用说明

本文中的相对路径和命令均以仓库的 `android-runtime/` 目录为工作目录。

服务器地址：`d3008@10.176.46.14`

服务器脚本目录由仓库位置决定：

```text
<WebViewBench 仓库>/android-runtime
```

## 当前 API 31 base

`avds/base/webviewbench_api31_base.avd` 使用官方
`system-images;android-31;google_apis;x86_64` 的 system、vendor 和 kernel，
仅用 rootAVD 持久化 patch 了 AVD 本地 ramdisk。当前预装：

- Magisk v30.7，shell UID 2000 已授权 `su`
- MoveCertificate v1.5.8
- 官方镜像自带的 `libndk_translation.so`，没有 Houdini
- Data 分区 10 GiB，SD Card 配置 2 GiB

输入、发布镜像哈希和验证结果见 `sources.magisk307-cert.lock.json`。构建工具为：

```text
tools/build_api31_magisk307_cert_base.sh
tools/seed_and_verify_api31_magisk307_cert_base.sh
```

此前构建的 Magisk 26.4 + WSA Houdini64 base 完整保存在
`avds/base/webviewbench_api31_base.houdini.avd`，其输入和输出哈希见
`sources.houdini.lock.json`，构建脚本仍保留：

```text
tools/build_api31_houdini_base.sh
tools/seed_and_verify_api31_houdini_base.sh
```

Houdini 版本目前不再作为正式 base。原始官方 base 仍保存在
`avds/base/webviewbench_api31_base.stock.avd`。已经存在的 AVD 不会随 base
切换而改变；只有之后创建的新 AVD 才会使用当前 Magisk 30.7 base。

## 命令行写入抓包 CA

MoveCertificate 接受 DER 格式、以 OpenSSL 旧 subject hash 命名的证书。写入后需重启：

```bash
HASH=$(openssl x509 -inform PEM -subject_hash_old -in cacert.pem -noout)
openssl x509 -in cacert.pem -outform DER -out "$HASH.0"
adb push "$HASH.0" "/data/local/tmp/cert/$HASH.0"
adb reboot

# 重启完成后验证
adb shell su -c ls -l "/system/etc/security/cacerts/$HASH.0"
```

发布前使用临时 CA 完成了“命令行写入、重启后系统目录可见、拉回字节一致”
验证，并已从正式 base 清除该测试 CA。

## 1. 在服务器启动模拟器

```bash
cd <WebViewBench 仓库>/android-runtime
./start_device.sh <avd-name>
```

例如：

```bash
./start_device.sh openclaw_demo_20260811T112403Z
```

- AVD 不存在时会自动创建。
- AVD 已存在时默认使用 Quick Boot 热启动。
- 应用、账号、用户数据和 snapshot 都会保留。

其他启动方式：

```bash
# 不加载旧 snapshot，但关机时仍保存一个新 snapshot
./start_device.sh <avd-name> --cold-boot

# 清空用户数据和旧 snapshot 后冷启动（谨慎使用）
./start_device.sh <avd-name> --wipe
```

## 2. 在本机打开模拟器屏幕

服务器设备启动完成后，在本目录运行：

```powershell
.\start-remote-scrcpy.ps1 <avd-name>
```

例如：

```powershell
.\start-remote-scrcpy.ps1 openclaw_demo_20260811T112403Z
```

脚本会自动读取服务器端口、建立 SSH 隧道并打开 scrcpy。

关闭 scrcpy 或对应 PowerShell 窗口只会断开本机连接，不会关闭服务器模拟器。

## 3. 在服务器停止模拟器

```bash
# 正常关机，保存 Quick Boot snapshot 和用户数据
./stop_device.sh <avd-name>

# 关机并永久删除整个 AVD、用户数据和 snapshot
./stop_device.sh <avd-name> --delete
```

例如：

```bash
./stop_device.sh openclaw_demo_20260811T112403Z
```

正常停止会清理进程、ADB server、端口、日志、PID、锁和运行元数据，但保留 AVD 数据与 snapshot。

## 常用完整流程

服务器：

```bash
cd <WebViewBench 仓库>/android-runtime
./start_device.sh openclaw_demo_20260811T112403Z
```

本机：

```powershell
.\start-remote-scrcpy.ps1 openclaw_demo_20260811T112403Z
```

使用结束后，在服务器执行：

```bash
./stop_device.sh openclaw_demo_20260811T112403Z
```
