# Android 12 Google APIs AVD + Magisk 30.7 + MoveCertificate 构建报告

生成日期：2026-08-23  
目标目录：`/home/d3008/phy/workspace/WebViewGPT/WebViewBench/android-runtime`

## 1. 最终产物

正式 base 位于：

```text
avds/base/webviewbench_api31_base.avd
```

它不是重新编译或重打包出来的单个 Android `system.img`，而是一个可直接被现有
`start_device.sh` 复制的 AVD content directory：

- system、vendor、kernel 继续引用官方 `system-images;android-31;google_apis;x86_64`；
- base 内保存 rootAVD patch 后的本地 `ramdisk.img`；
- base 内保存已经初始化 Magisk、安装 MoveCertificate 的 userdata/QCOW2；
- 没有修改全局 Android SDK 镜像；
- 没有安装 Houdini，Native Bridge 仍为官方 `libndk_translation.so`；
- 新实例仍通过原来的 `start_device.sh <name>` 创建和启动。

最终主要配置：

| 项目 | 值 |
|---|---|
| Android | 12 / API 31 |
| 镜像 | Google APIs x86_64 |
| Magisk | 30.7 |
| MoveCertificate | 1.5.8，模块 ID `MoveCertificate` |
| CPU | 4 核 x86_64 |
| RAM | 4096 MiB |
| Data | 10 GiB；实测 `/data` 为 10,167,132 KiB |
| SD Card 配置 | 2 GiB |
| 屏幕 | 720×1280、320 dpi、60 Hz |
| GPU | `swiftshader_indirect` |
| SELinux | Enforcing |

当前 base 文件的关键哈希记录在 `sources.magisk307-cert.lock.json`。本次发布记录为：

```text
ramdisk.img SHA-256:
22bcd671d92bd10083fcc81a5661f70749c842c3e03dea06c30063f865324a25

userdata-qemu.img SHA-256:
c461cb4ab7bfd2b6672e1f30d12f776a51bfae290a68dc67fba2d18489942eea

userdata-qemu.img.qcow2 SHA-256:
b9b7c725c7dfe883237a3f5e8917edeb68a6d81f223d7ee1b57233503c6829a2

config.ini SHA-256:
3b822ff04f61fa91187d230360645830f8ed25b15c95a6ffe173106df59d3855
```

## 2. 输入及固定版本

### 2.1 Android SDK 镜像

```text
包名: system-images;android-31;google_apis;x86_64
路径: /home/d3008/phy/workspace/languages/Android/Sdk/system-images/android-31/google_apis/x86_64
```

固定哈希：

```text
system.img  e4a4b34368059fa84ddc3cfda6763e5bed032c6399baa20ae5a68029be861cf3
vendor.img  39f055f1e8cc6a09fdc116dde396a17e041f8bc7526a487fee4c06c755c9f205
ramdisk.img bc6aeafd4d38023b1fd184767eec4b1309a934704c4c2bace3300258b51b46c4
kernel      68cb20553a2146494dfc7946f5de743efe860412e262d1f44c7001ac7978d74d
```

构建脚本还要求原始 AVD 模板存在：

```text
avds/base/webviewbench_api31_base.stock.avd
```

该目录只负责提供已有的 Pixel 4 AVD 配置模板；system/vendor/kernel 最终仍来自上述
SDK system-image。

### 2.2 Magisk 30.7

下载地址：

```text
https://github.com/topjohnwu/Magisk/releases/download/v30.7/Magisk-v30.7.apk
```

SHA-256：

```text
e0d32d2123532860f97123d927b1bb86c4e08e6fd8a48bfc6b5bee0afae9ebd5
```

### 2.3 MoveCertificate 1.5.8

下载地址：

```text
https://github.com/ys1231/MoveCertificate/releases/download/v1.5.8/MoveCertificate-v1.5.8.zip
```

SHA-256：

```text
a120b45630b1b94975060d0ef4a35f4219860ab7b42d62302c6615ce33ae1fbb
```

ZIP 内 `module.prop` 必须包含：

```ini
id=MoveCertificate
version=v1.5.8
```

### 2.4 rootAVD

构建时使用的固定 commit：

```text
613caa44371f85e1a461bc030e07ddc2d71afe32
```

构建时 checkout 位于：

```text
/HDD/d3008/webviewbench-android12-houdini/src/rootAVD
```

该 checkout 当前已不在磁盘上，复现前需要重新获取：

```bash
mkdir -p /HDD/d3008/webviewbench-android12-houdini/src
git clone https://github.com/newbit1/rootAVD.git \
  /HDD/d3008/webviewbench-android12-houdini/src/rootAVD
git -C /HDD/d3008/webviewbench-android12-houdini/src/rootAVD \
  checkout 613caa44371f85e1a461bc030e07ddc2d71afe32
chmod +x /HDD/d3008/webviewbench-android12-houdini/src/rootAVD/rootAVD.sh
```

如果该 commit 在上游不再可达，应从可信归档恢复相同 commit，并核对
`git rev-parse HEAD`；不要直接用最新 master 代替，否则结果不可复现。

## 3. 主机依赖

本次构建环境中使用：

```text
ADB             1.0.41 / platform-tools 37.0.0-14910828
7-Zip           23.01
jq              1.7
OpenSSL         3.0.13
Git             2.43.0
```

还需要：

- Android Emulator 和 API 31 Google APIs x86_64 system-image；
- `bash`、`curl`、`sha256sum`、`sed`、`grep`、`awk`、`cmp`；
- 主机支持运行 x86_64 Android Emulator；
- `/HDD/d3008` 有足够空间保存下载、staging 和旧 base 归档；
- staging 使用的端口没有被其他 Emulator/ADB server 占用。

本项目默认工具 SDK：

```text
/home/d3008/phy/workspace/languages/Android/Sdk
```

## 4. 准备下载缓存

```bash
export WVB_ANDROID_CERT_WORK_ROOT=/HDD/d3008/webviewbench-api31-magisk307-cert
mkdir -p "$WVB_ANDROID_CERT_WORK_ROOT/downloads" \
         "$WVB_ANDROID_CERT_WORK_ROOT/output" \
         "$WVB_ANDROID_CERT_WORK_ROOT/logs"

curl -fL \
  https://github.com/topjohnwu/Magisk/releases/download/v30.7/Magisk-v30.7.apk \
  -o "$WVB_ANDROID_CERT_WORK_ROOT/downloads/Magisk-v30.7.apk"

curl -fL \
  https://github.com/ys1231/MoveCertificate/releases/download/v1.5.8/MoveCertificate-v1.5.8.zip \
  -o "$WVB_ANDROID_CERT_WORK_ROOT/downloads/MoveCertificate-v1.5.8.zip"

sha256sum \
  "$WVB_ANDROID_CERT_WORK_ROOT/downloads/Magisk-v30.7.apk" \
  "$WVB_ANDROID_CERT_WORK_ROOT/downloads/MoveCertificate-v1.5.8.zip"
```

必须得到第 2 节中的两个哈希。构建脚本也会再次强制校验，不匹配会立即退出。

## 5. 第一阶段：生成干净 staging base

执行：

```bash
cd /home/d3008/phy/workspace/WebViewGPT/WebViewBench/android-runtime
export WVB_ANDROID_CERT_WORK_ROOT=/HDD/d3008/webviewbench-api31-magisk307-cert
./tools/build_api31_magisk307_cert_base.sh
```

脚本执行以下工作：

1. 从 `webviewbench_api31_base.stock.avd` reflink/copy 出 staging；
2. 删除 staging 中可能存在的本地 system、vendor、kernel，确保继续引用官方 SDK；
3. 从官方 API 31 system-image 复制干净 `ramdisk.img` 和 `userdata.img`；
4. 删除旧 userdata、QCOW2、snapshot、lock、运行日志等状态；
5. 把配置设为：

   ```ini
   image.sysdir.1 = system-images/android-31/google_apis/x86_64/
   disk.dataPartition.size = 10737418240
   sdcard.size = 2 GB
   fastboot.forceColdBoot = yes
   fastboot.forceFastBoot = no
   ```

6. 写出输入版本和哈希到：

   ```text
   /HDD/d3008/webviewbench-api31-magisk307-cert/output/sources.lock.json
   ```

输出 staging：

```text
/HDD/d3008/webviewbench-api31-magisk307-cert/output/webviewbench_api31_base.avd
```

重要：Data 的 10 GiB 必须在首次启动和 Magisk seed 之前设置。不要在已经 seed 的
6 GiB userdata/QCOW2 上仅修改 `config.ini`；Emulator 可能重新初始化数据层，造成
`/data/adb` 中的 Magisk 和模块消失。

## 6. 第二阶段：root、安装模块、验证并发布

执行：

```bash
cd /home/d3008/phy/workspace/WebViewGPT/WebViewBench/android-runtime
export WVB_ANDROID_CERT_WORK_ROOT=/HDD/d3008/webviewbench-api31-magisk307-cert

./tools/seed_and_verify_api31_magisk307_cert_base.sh \
  --rootavd /HDD/d3008/webviewbench-android12-houdini/src/rootAVD \
  --publish
```

默认隔离资源：

```text
AVD 名:      webviewbench_api31_magisk307_staging
Emulator:    emulator-5560
ADB server:  TCP 15401
启动超时:   480 秒
```

如有冲突，可传入其他未占用端口：

```bash
./tools/seed_and_verify_api31_magisk307_cert_base.sh \
  --rootavd /HDD/d3008/webviewbench-android12-houdini/src/rootAVD \
  --emu-port 5580 \
  --adb-port 15421 \
  --publish
```

### 6.1 首次 stock boot

脚本先冷启动 staging，验证：

- `ro.build.version.sdk=31`；
- `hardware-qemu.ini` 中 system/vendor 指向官方 SDK；
- ramdisk 指向 staging AVD 自己的 `ramdisk.img`。

### 6.2 用 rootAVD patch ramdisk

为了强制使用 v30.7，而不是让 rootAVD 在线选择其他版本，脚本执行：

```bash
cp Magisk-v30.7.apk "$ROOTAVD_DIR/Magisk.zip"
cp Magisk-v30.7.apk "$ROOTAVD_DIR/Apps/Magisk.apk"
```

然后构造只包含 platform-tools 和 staging ramdisk 的临时 SDK 目录，并运行：

```bash
ANDROID_HOME="$ROOTAVD_SDK" \
ANDROID_AVD_HOME="$STAGE_HOME" \
ANDROID_ADB_SERVER_PORT=15401 \
ANDROID_SERIAL=emulator-5560 \
./rootAVD.sh system-images/webviewbench_api31_magisk307/ramdisk.img
```

成功门槛：

- 产生 `ramdisk.img.backup`；
- patch 前后 `ramdisk.img` SHA-256 不同。

### 6.3 初始化 Magisk 30.7 runtime

仅 patch ramdisk 后，第一次 patched boot 上可能还没有可用的 `magisk` 命令。为此脚本：

1. 安装 Magisk App；
2. 将 v30.7 APK 推到 `/data/local/tmp/`；
3. 临时执行 `adb root`；
4. 从 APK 解压 x86/x86_64 库和 assets；
5. 按 v30.7 的实际文件名初始化 `/data/adb/magisk`：

   ```text
   lib/x86/libmagisk.so                 -> magisk32
   lib/x86_64/libmagisk.so              -> magisk64
   lib/x86_64/libmagiskboot.so          -> magiskboot
   lib/x86_64/libmagiskinit.so          -> magiskinit
   lib/x86_64/libmagiskpolicy.so        -> magiskpolicy
   lib/x86_64/libbusybox.so             -> busybox
   assets/*                              -> /data/adb/magisk/
   ```

6. 修正 owner、mode、SELinux context 并冷启动；
7. 验证 `magisk -v` 以 `30.7:` 开头；
8. 在 Magisk SQLite policy 中给 shell UID 2000 预授权 root：

   ```sql
   INSERT OR REPLACE INTO policies
     (uid,policy,until,logging,notification)
   VALUES
     (2000,2,0,1,0);
   ```

这一步是本镜像能够直接执行 `adb shell su -c ...` 而不弹授权框的原因。

### 6.4 安装 MoveCertificate

脚本使用 Magisk 自己的模块安装入口：

```bash
adb push MoveCertificate-v1.5.8.zip \
  /data/local/tmp/MoveCertificate-v1.5.8.zip

adb shell su -c \
  'magisk --install-module /data/local/tmp/MoveCertificate-v1.5.8.zip'
```

安装后检查以下任一路径存在：

```text
/data/adb/modules_update/MoveCertificate/module.prop
/data/adb/modules/MoveCertificate/module.prop
```

然后正常关机并冷启动，使模块 `post-fs-data.sh` 真正执行。

在 Android 12/API 31 上，该模块会收集：

```text
/data/local/tmp/cert/
/data/misc/user/0/cacerts-added/
```

中的证书，并以 systemless tmpfs/mount 方式呈现在：

```text
/system/etc/security/cacerts/
```

物理 system 分区没有被修改。

## 7. 自动证书写入测试

构建脚本生成一个仅用于测试、有效期 2 天的临时自签 CA：

```bash
openssl req -x509 -newkey rsa:2048 -sha256 -nodes -days 2 \
  -subj '/CN=WebViewBench CLI Temporary Test CA/O=WebViewBench/' \
  -keyout ca.key -out ca.pem

HASH=$(openssl x509 -inform PEM -subject_hash_old -in ca.pem -noout)
openssl x509 -in ca.pem -outform DER -out ca.der
cp ca.der "$HASH.0"
```

Android 系统证书目录需要 DER 内容和 OpenSSL 旧 subject hash 文件名。写入命令为：

```bash
adb push "$HASH.0" "/data/local/tmp/cert/$HASH.0"
adb shell su -c "chmod 0666 /data/local/tmp/cert/$HASH.0"
adb shell su -c sync
```

冷启动后验证：

```bash
adb shell su -c test -f "/system/etc/security/cacerts/$HASH.0"
adb pull "/system/etc/security/cacerts/$HASH.0" device.der
cmp ca.der device.der
adb shell su -c cat /data/adb/modules/MoveCertificate/install.log
```

必须同时满足：

- 系统证书目录中存在同名证书；
- 拉回后的 DER 与源文件逐字节一致；
- 模块日志包含 `certificates installed`；
- `su -c id` 返回 UID 0；
- SELinux 仍为 `Enforcing`。

测试成功后，脚本删除临时 CA：

```text
/data/local/tmp/cert/$HASH.0
/data/misc/user/0/cacerts-added/$HASH.0
/data/adb/modules/MoveCertificate/certificates/$HASH.0
```

再次冷启动并确认 `/system/etc/security/cacerts/$HASH.0` 不存在。因此正式 base 不包含
测试信任根，测试私钥也不会进入镜像。

## 8. 其他发布门槛

发布前还会验证：

- Magisk 版本严格为 30.7；
- `su -c id` 为 UID 0；
- MoveCertificate 模块版本严格为 1.5.8；
- SELinux Enforcing；
- 官方 WebView provider 可用；
- 冷启动后 Magisk 和模块持续存在；
- 正常关机保存 snapshot 后，Quick Boot 能加载 `default_boot`；
- Quick Boot 后 root 和模块仍正常。

最终独立新实例还验证过：

```text
magisk -v:       30.7:MAGISK:R
su -c id:        uid=0(root)
module id:       MoveCertificate
module version:  v1.5.8
SELinux:          Enforcing
Native Bridge:   libndk_translation.so
/data:           10167132 KiB
```

另一次发布产物 smoke test 将 `46d78fa4.0` 从命令行写入并重启，系统目录中的文件
SHA-256 为：

```text
ae9ed633c877b34f8ed45b3a83bf4f8abab8730a92107d9f5e43581c9131b4be
```

与源 DER 一致。该一次性实例随后已删除。

## 9. 清理和原子发布

验证成功后，脚本从 staging 移除：

- snapshots；
- `hardware-qemu.ini`；
- lock、PID 和运行日志；
- `ramdisk.img.backup`；
- 临时 AVD 名和 staging 路径。

它保留：

- patched `ramdisk.img`；
- 初始化后的 `userdata-qemu.img`；
- Magisk/MoveCertificate 状态所在的 QCOW2；
- 官方 image sysdir 引用。

只有指定 `--publish` 且所有检查通过时，脚本才执行发布：

```text
旧正式 base -> /HDD/.../output/webviewbench_api31_base.previous.<UTC>.avd
staging base -> avds/base/webviewbench_api31_base.avd
```

若第二个 `mv` 失败，脚本会把旧 base 移回正式路径。长期保留的原始备份为：

```text
avds/base/webviewbench_api31_base.stock.avd
```

Houdini 旧版备份为：

```text
avds/base/webviewbench_api31_base.houdini.avd
```

## 10. 完整复现命令

在输入文件、stock base 和 Android SDK 已准备好的前提下：

```bash
set -e

RUNTIME=/home/d3008/phy/workspace/WebViewGPT/WebViewBench/android-runtime
WORK=/HDD/d3008/webviewbench-api31-magisk307-cert
ROOTAVD=/HDD/d3008/webviewbench-android12-houdini/src/rootAVD

cd "$RUNTIME"
export WVB_ANDROID_CERT_WORK_ROOT="$WORK"
export ANDROID_TOOLS_SDK=/home/d3008/phy/workspace/languages/Android/Sdk

sha256sum \
  "$WORK/downloads/Magisk-v30.7.apk" \
  "$WORK/downloads/MoveCertificate-v1.5.8.zip"

test "$(git -C "$ROOTAVD" rev-parse HEAD)" = \
  613caa44371f85e1a461bc030e07ddc2d71afe32

./tools/build_api31_magisk307_cert_base.sh \
  --rootavd "$ROOTAVD"

./tools/seed_and_verify_api31_magisk307_cert_base.sh \
  --rootavd "$ROOTAVD" \
  --publish

sha256sum \
  avds/base/webviewbench_api31_base.avd/ramdisk.img \
  avds/base/webviewbench_api31_base.avd/userdata-qemu.img \
  avds/base/webviewbench_api31_base.avd/userdata-qemu.img.qcow2 \
  avds/base/webviewbench_api31_base.avd/config.ini
```

userdata/QCOW2 哈希受 Emulator 版本、首次启动行为和运行时状态影响。相同输入但不同
Emulator build 不保证 userdata 位级相同；更重要的复现门槛是脚本中的运行时功能验证。
Magisk APK、模块 ZIP、官方 system/vendor/ramdisk/kernel 则必须严格匹配固定哈希。

## 11. 发布后验证新实例

已有 AVD 不会随 base 更新。必须创建一个新名字验证：

```bash
cd /home/d3008/phy/workspace/WebViewGPT/WebViewBench/android-runtime
./start_device.sh magisk307_repro_test --cold-boot
```

从 `state/runs/magisk307_repro_test/connection.json` 读取 ADB port 和 emulator serial，
然后执行：

```bash
adb -P <adb-port> -s emulator-<emu-port> shell magisk -v
adb -P <adb-port> -s emulator-<emu-port> shell su -c id
adb -P <adb-port> -s emulator-<emu-port> shell \
  su -c cat /data/adb/modules/MoveCertificate/module.prop
adb -P <adb-port> -s emulator-<emu-port> shell getenforce
adb -P <adb-port> -s emulator-<emu-port> shell df -k /data
```

测试结束：

```bash
./stop_device.sh magisk307_repro_test --delete
```

## 12. 已知注意事项

1. 不要在运行中的正式实例上执行 rootAVD；rootAVD 只对隔离 staging 的本地 ramdisk 操作。
2. 不要直接修改全局 SDK 的 `ramdisk.img`、`system.img` 或 `vendor.img`。
3. rootAVD 在线时会显示版本选择菜单；预放固定 `Magisk.zip` 后默认选择 local 30.7。
4. rootAVD patch 完不代表 Magisk daemon 已初始化，必须完成第 6.3 节的 runtime seed 和第二次冷启动。
5. 10 GiB Data 必须在首次 seed 前配置。对已 seed 的 6 GiB base 后改容量会让数据 overlay 失效或被重建。
6. `sdcard.size = 2 GB` 是 AVD 硬件配置；Android 12 的 `/storage/emulated/0` 通常由 FUSE 映射并共享 `/data`，不要用 `df /sdcard` 判断独立 2 GiB 分区。
7. MoveCertificate 只在启动阶段处理证书；命令行 push 后必须重启。
8. 系统证书文件应是 DER，而不是仅把 PEM 改后缀；文件名使用 `subject_hash_old` 加 `.0`。
9. 正式 base 不应携带测试 CA。验证后必须删除所有三个来源目录的文件并重启确认不存在。
10. staging 默认使用 Emulator 5560、ADB 15401；冲突时显式指定其他隔离端口。

## 13. 相关文件

```text
tools/build_api31_magisk307_cert_base.sh
tools/seed_and_verify_api31_magisk307_cert_base.sh
sources.magisk307-cert.lock.json
README.md
avds/base/webviewbench_api31_base.avd/config.ini
```
