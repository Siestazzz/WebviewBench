# AVD 与真机混合运行

一份配置可以同时运行多个 AVD 和多台真机，共用 batch、state 和结果表。原来的纯 AVD、纯真机配置继续使用原有格式；Test 与 Judge 仍可分开执行。

## 配置与样本

完整示例见 `android-benchmark/benchmark.mixed-smoke.yaml` 和 `samples.mixed-smoke.csv`。关键字段为：

```yaml
runtime:
  device_backend: mixed
  avd_parallel: 2
  remote_devices:
    # 每台手机配置 id、expected_serial、endpoint、adb_server_port 和 ca_dir
```

混合模式不填写 `parallel`。总并发上限自动计算为 `avd_parallel + remote_devices 的数量`：示例中 2 个 AVD 位加 4 台手机，共 6 个并发位。机器需要具备对应的内存、CPU、磁盘和端口资源。

混合样本表的表头必须为：

```csv
sampleid,apk,metadata,preinstalled_avd,network_route,remote_device,device_backend
```

| 样本类型 | device_backend | preinstalled_avd | remote_device |
| --- | --- | --- | --- |
| 模拟器 | avd | 填写源 AVD 目录 | 留空 |
| 真机 | remote | 留空 | 填写配置中的手机 id |

每行仍通过 `network_route` 选择 `direct` 或 `upstream`。同一 App 在不同设备上运行时，使用不同的 sampleid。真机以硬件序列号校验身份，避免 IP 变化后误用另一台手机。

## 调度与隔离

- AVD 样本进入共享队列；任一 AVD 位完成并清理后，立即领取下一个样本。可以同时克隆相同或不同的源 AVD。
- 每台手机有自己的串行队列；完成并清理后立即运行该手机的下一个样本，不等待其他手机或 AVD。
- 手机之间不转移样本，AVD 也不接管手机样本，以保留正确的安装环境和登录态。
- AVD 占用前 N 个 slot，手机按配置顺序占用后续 slot。代理与回环转发端口按总并发位分配，避免两种后端端口重叠。
- 清理失败的手机沿用现有租约隔离机制。后续分配会报错，不能绕过隔离继续使用；其他设备继续运行。这不是自动修复或等待恢复机制。

AVD 使用独立克隆及对应证书；真机沿用固定 CA 和释放清理流程，保留 App 数据与登录态。Judge 从冻结的任务快照读取后端和手机身份：AVD 重新克隆，真机回到原来的手机。Test/Judge 结果 CSV 增加 `device_backend`、`device_identity` 两列。

## 执行

在 `android-benchmark` 目录执行以下命令。示例包含绝对设备、证书、APK 和 AVD 路径，换环境时需要调整。

```bash
PYTHONPATH=.:.deps .venv/bin/python -m webviewbench.run validate --config benchmark.mixed-smoke.yaml
PYTHONPATH=.:.deps .venv/bin/python -m webviewbench.run test --config benchmark.mixed-smoke.yaml --webview-smoke
PYTHONPATH=.:.deps .venv/bin/python -m webviewbench.run judge --config benchmark.mixed-smoke.yaml --batch <Test输出的batch_id>
```

只执行 `test` 不会自动 Judge；需要连续执行两个阶段时使用 `run --webview-smoke`。示例中的模型调用限时为 Test 10 分钟、Judge 10 分钟，不替换已有正式实验配置。

## 2026-10-07 实测

使用上述配置的设备和调度器，同时启动 2 个 iHerb AVD 克隆与 4 台手机上的夸克。用固定脚本执行 Test、冻结提交，再在独立 Judge 环境重放提交：6 个 Test、6 个 Judge 重放均收到 HTTP 与 HTTPS 的 `hello world` 回传。该实测没有调用模型或生成模型评分。

报告：`/HDD/d3008/WebViewBench/mixed-validation-20261007/mixed-report.json`。释放后确认四台手机代理均恢复为 `:0`、hosts 恢复、夸克主进程退出；本轮 AVD 和容器均已销毁。自动化测试另外覆盖多轮队列连续调度、设备绑定、独立 Test/Judge 批次入口和结果表。

### 连续任务实测

另外补测同一阶段完成后接续下一条任务：2 个 AVD 位和 4 台手机，每个并发位实际完成 2 条 Test，再分别完成 2 条 Judge 重放，共 24 次执行，HTTP/HTTPS 回传全部成功。每条 Test 使用独立域名与证据目录，Judge 重放对应的冻结提交；仍采用固定脚本，没有调用模型评分。

释放及检查完成后，下一条任务在 0.006～0.141 秒内开始执行，不包含设备启动准备时间。手机的第二条任务在 AVD 第一条结束前已完成，确认没有整轮等待。每次手机释放后检查了 ADB 状态、代理、hosts、夸克进程、reverse 和租约，均正常；共享 ADB 服务在监测期间共采样 584 次，无离线或查询失败。结束时四台手机在线，本轮 AVD 与容器均已销毁。这是两条连续任务的验证，不代表长时间压力测试。

报告和可复现脚本保存在 `/HDD/d3008/WebViewBench/mixed-continuous-20261007/`：`summary.json`、`mixed-report.json`、`adb-monitor.jsonl`、`validation.py`。batch ID 为 `ba4bf87394504819b85c088214d408f9`。
