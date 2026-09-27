# ARM64 真机工具安装

本文说明如何在已取得 root、使用 Magisk 的 ARM64 手机上安装
MoveCertificate 1.5.8 和 curl 8.21.0。新增两台 Pixel 使用 Magisk 30.7。
安装脚本不会修改测试调度、设置全局代理、清空应用数据或停止 AVD。
固定 CA 的配置见 [真机固定 CA](physical-device-ca.md)，日常测试见
[单机真机后端](remote-device-backend.md)。下列命令在仓库根目录执行。

## 构建与下载

```sh
ANDROID_ABI=arm64-v8a JOBS=2 bash android-benchmark/scripts/build-android-curl.sh
```

构建脚本固定了源码版本和校验值。ARM64 构建使用 NDK r27c、Android API 29
（Android 10）和 OpenSSL 3.5.7；默认的 x86_64 AVD 构建仍使用 API 31。

从上游下载 [MoveCertificate 1.5.8](https://github.com/ys1231/MoveCertificate/releases/download/v1.5.8/MoveCertificate-v1.5.8.zip)，
保存到 `android-benchmark/.state/phone-setup/downloads/MoveCertificate-v1.5.8.zip`。
预期 SHA-256 为：

```text
a120b45630b1b94975060d0ef4a35f4219860ab7b42d62302c6615ce33ae1fbb
```

## 安装与核对

手机需要提前完成 Magisk 的 root 安装，并允许 ADB shell 非交互使用 root。
这里的脚本只安装模块，不负责首次取得 root。
将以下占位地址替换成手机无线调试主页面的连接地址；连接端口与配对端口不同。

```sh
python3 android-benchmark/scripts/prepare-phone-tools.py \
  --serial PHONE_IP:CONNECT_PORT \
  --move-certificate android-benchmark/.state/phone-setup/downloads/MoveCertificate-v1.5.8.zip
adb -s PHONE_IP:CONNECT_PORT reboot
# 重启后可能需要重新开启无线调试，并使用新的连接端口。
adb connect PHONE_IP:NEW_CONNECT_PORT
python3 android-benchmark/scripts/prepare-phone-tools.py \
  --serial PHONE_IP:NEW_CONNECT_PORT --verify
```

安装脚本始终显式选择设备，拒绝模拟器，并核对本地文件和上传文件的哈希。
它不会执行 `kill-server`、切换 ADB 连接模式或自动重启。同 ID 的已有模块会更新。
可先完成模块和固定 CA 的准备，再统一重启并分别核对。

curl 模块 ID 为 `webviewbench_curl`，与模拟器一致。它通过 Magisk 挂载提供
`/system/bin/curl.bin` 和 `/system/bin/curl`。后者复用模拟器的包装脚本，
预加载 `/system/lib64/libnetd_client.so`；当
`/data/local/tmp/webviewbench-root-ca.pem` 存在时使用该 CA，默认代理为
`127.0.0.1:19000`。

在测试建立 ADB 反向端口映射和服务代理之前，通过该包装脚本发起的普通远程
HTTP 请求可能失败。`curl --version` 不需要代理。若要专门检查直连，可使用
`curl --proxy '' URL`。

模块安装成功只说明工具已就绪；还需要安装固定 CA 并验证 HTTPS 和 WebView。
CA 私钥始终保存在服务器，手机只接收公开证书。

## 已构建的 ARM64 文件

文件位于 `android-benchmark/assets/android/arm64-v8a/curl`。

| 项目 | 值 |
|---|---|
| SHA-256 | `748e422c0c15e3f519ea1d0d9b08697d8a301d9f8e5f8e8279d6732a540b8457` |
| 架构与解释器 | AArch64，`/system/bin/linker64` |
| 动态依赖 | Android `libz.so`、`libdl.so`、`libc.so` |
| TLS | OpenSSL 3.5.7，链接在可执行文件内 |
| 最低构建版本 | Android API 29，ELF 的 Android 标记已核对 |

## 已有 curl 的手机

真机运行后端可以使用手机已有的 curl，不会自动安装或覆盖。它要求非交互 root、
curl 的 HTTP/HTTPS 支持以及已配置的固定 CA；支持预先配置好的 Magisk、APatch
等 root 环境。全局代理通过 root 写入和恢复，以兼容限制普通 shell 权限的 ROM。

工具安装脚本专用于 Magisk 模块，不会向 APatch 安装 Magisk 模块。
它接受 Android API 29 及以上，通过 root 检查 Magisk，不强制要求 30.7。
若只想验证新版 curl 而保留已有系统版本，可单独上传：

```sh
adb -s PHONE_IP:PORT push android-benchmark/assets/android/arm64-v8a/curl /data/local/tmp/webviewbench-curl-api29
adb -s PHONE_IP:PORT shell chmod 755 /data/local/tmp/webviewbench-curl-api29
adb -s PHONE_IP:PORT shell /data/local/tmp/webviewbench-curl-api29 --version
```

这个独立二进制不带包装脚本的默认参数。测试已注册的 HTTPS 域名时，需要显式
指定代理和 CA，例如：

```sh
adb -s PHONE_IP:PORT shell /data/local/tmp/webviewbench-curl-api29 \
  --proxy http://127.0.0.1:19000 \
  --cacert /data/local/tmp/webviewbench-root-ca.pem https://REGISTERED_DOMAIN/
```

以上请求需要对应测试服务和端口映射正在运行。

## 实机验证记录

2026-09-16，首台 Pixel 3 XL 重启后，模块均已启用，curl 二进制与包装脚本的
哈希匹配，版本为 curl 8.21.0 / OpenSSL 3.5.7。通过临时 ADB 反向映射和显式
临时 CA 完成了 HTTPS 请求，随后移除了临时证书和映射。这次检查只验证 curl，
不代表 Android 系统或目标应用已信任 CA。

2026-09-19，API 29 ARM64 curl 已在以下设备完成简单网络任务的 test 和独立 judge：

| 设备 | Android 版本 | root 环境 |
|---|---|---|
| Pixel 3 XL | 12 | Magisk 30.7 |
| OnePlus 9 | 11 | APatch |
| Xiaomi Pad 6 Pro | 13 | Magisk 26.4-kitsune-2 |
| Pixel 2 XL | 11 | Magisk 30.7 |
| Pixel 3 XL-2 | 12 | Magisk 30.7 |

前面三台使用单独上传的 API 29 二进制，保留原系统 curl；新增两台 Pixel 安装了
curl 模块和 MoveCertificate 1.5.8。五台均完成回放和释放状态核对，详细记录见
[后端实机验证](remote-device-backend.md#验证范围)。
Android 10 是构建最低版本，尚未在 Android 10 实机上验证。

模块或系统证书首次安装后需要重启；正常 test / judge 不需要每轮重启。
无线调试端口变化后需更新连接地址，当前后端不自动发现新端口。
