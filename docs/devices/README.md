# 真机设备清单与 APK 安装计划

更新日期：2026-09-26。当前设备池为以下四台手机，小米平板已移出本次计划；历史验收记录保留。

## 设备配置

| 设备标识 | 名称 | 物理序列号 | 最近连接地址 | Android / API | root 环境 | 成功安装的目标 App 数 |
|---|---|---|---|---|---|---|
| `pixel3xl` | Pixel 3 XL | `8BDY0XX4D` | `10.162.180.51:5555` | 12 / 31 | Magisk 30.7 | 8 |
| `oneplus9` | OnePlus 9 | `eac07095` | `10.162.215.87:5555` | 11 / 30 | APatch | 7 |
| `pixel3xl_2` | Pixel 3 XL-2 | `8A3Y0EDF9` | `10.162.178.9:5555` | 12 / 31 | Magisk 30.7 | 7 |
| `pixel2xl` | Pixel 2 XL | `711KPMZ0567027` | `10.162.129.216:5555` | 11 / 30 | Magisk 30.7 | 7 |

四台均为 ARM64，已完成固定 CA、curl 和简单网络任务的 test / 独立 judge 验证。2026-09-26 已重新核对四台身份、当前地址和 root 状态，并将四台手机端的 ADB 端口固定为 `5555`。服务器为真机池使用独立 ADB server `127.0.0.1:15020`，避免默认 `5037` 被其他任务重启时丢失无线 transport；运行命令和配置均需指定 `-P 15020` / `adb_server_port: 15020`。手机或 `adbd` 重启后需通过无线调试的当前随机端口重新连接，再执行 `adb tcpip 5555`，随后在服务器执行 `adb -P 15020 connect <IP>:5555`。配对码不写入表格。

机器可读设备表：[physical-devices.csv](physical-devices.csv)。`device_id` 为稳定标识，`expected_serial` 用于校验身份，`last_known_endpoint` 仅作连接线索。该表供后续代码复用，尚未接入运行配置。

## 筛选与分配记录

- 来源表：`/HDD/d3008/backup/files/metadata/AVD_App安装结果表.csv`。
- 前 69 个指全局序号 1–69，跳过重复表头。
- 排除原仓库 `android-benchmark/samples.csv` 的样本，并按其 metadata 的包名交叉核对。
- 69 条排除 36 条，剩余 33 个不同包名。初始计划为 9、8、8、8；执行时排除 3 个系统版本不兼容项及 1 个缺包项，最终成功安装 29 个，分布为 8、7、7、7。
- 均分口径为本次 33 个目标 App，不包含系统应用、Magisk、测试辅助应用或个人应用。
- 备份表对应的部分目录没有直接可用的 APK；目前 33 个样本均在 `/HDD/d3008/WebViewBench/metadata/<sampleid>/apk` 找到文件，metadata 包名与来源表一致。安装前还需核对版本、签名和拆分包。

逐 App 清单：[app-install-plan.csv](app-install-plan.csv)。包含来源序号、样本标识、包名、计划设备、来源目录、候选 APK 目录、文件数和登录要求。`installed` 表示安装成功，`incompatible` 表示系统版本不兼容，`missing_splits` 表示缺少必要拆分包。设备表的 `planned_app_count` 保留原计划，`installed_target_app_count` 记录实装数量。

## 安装执行方案

1. 连接四台手机，核对物理序列号、Android、ABI、空间及已安装目标包。不操作小米平板或其他 AVD。
2. 检查 APK 的包名、版本、最低系统版本、签名和拆分依赖；核对与来源样本的对应关系，使用已有文件，不重新打包。
3. 单 APK 使用指定设备的 `adb install --no-incremental -r`；拆分包使用 `adb install-multiple --no-incremental -r`，选择完整且适配设备的组合。
4. 已有同版本同签名目标包可复用。遇到签名冲突或降级要求，记录并暂停该包，不自动卸载、清数据或强制降级。
5. 安装后核对包名、版本及安装路径。安装成功、可启动和业务可用分别记录；本次不运行 test / judge，不自动登录。
6. 如有兼容性失败，尝试适配的其他手机并重新平衡，以成功安装的目标包数量尽量保持最大差值为 1；失败项单独记录。
7. 输出最终 App→设备映射、版本、安装结果和失败原因，供后续配置生成与人工准备登录态。

安装已执行，业务代码未修改。完整结果及已知限制见 [安装结果](installation-results.md)，机器可读结果见 [安装结果 CSV](app-install-results.csv)。未安装项为 Expedia、Substack、Tinder（最低 API 32）及 DuckDuckGo（缺 ABI、密度拆分包）。
