# 模拟器与真机后端合并（2026-10-07）

## 保留版本与回退

合并前快照：

| 内容 | 提交 | 本地标签 |
|---|---|---|
| 模拟器主分支 | `5e2652a` | `backup/pre-unify-avd-20261007` |
| 真机分支 | `af096af` | `backup/pre-unify-phone-20261007` |

使用普通双亲 merge 提交，保留 `setup/remote-phone-tools` 分支及原 worktree。查看旧版本时建议从标签新建 worktree，不要对正在使用的目录执行 hard reset。标签只恢复代码；手机登录数据、系统配置、外部 state 和 Docker 镜像不会随 Git 自动回退。

## 合并后的行为

- `runtime.device_backend` 选择 AVD 或真机。AVD 仍克隆模板，真机仍按硬件身份租用；真机同一设备串行，不同设备并行，先结束的设备可继续自己的下一项任务。
- Test 与 Judge 仍是独立阶段。保留主分支的提交校验、冻结网络上下文、FINAL 只读 CLI、网络就绪屏障和严格单次重放；不把 Test 自动改成 Judge。
- 注册域名在两种后端均解析到 `127.0.0.1`，URL 必须显式带配置保留范围内的高端口（默认 `20000–20999`）。例如 `https://attacker.test:20080/` 对应服务端口 `20080`。ADB reverse 将该端口送到本轮服务代理，由代理处理 HTTP 或 HTTPS，再转发到提交容器。不开隐式 80/443 映射。
- 注册证书与注册服务可以按任一顺序调用。域名路由重复注册保持幂等；清除服务只删除本轮域名映射，不删除另一个显式 loopback 映射。域名端口和显式 loopback 的设备端口不能相同。历史提交若使用隐式 80/443 或保留范围外端口，需要在复制的提交中同步修改 URL、服务监听端口及 manifest，再验证，不能假定无改动兼容。
- 普通公网访问保留 `network_route` 的直连/上游代理选择。注册域名的统一路由不保证绕过 App 自带 DoH、证书固定或完全自定义网络栈。
- 证书生命周期仍不同：AVD 使用每轮 CA，真机使用预配置固定 CA 签发本轮叶证书。真机配置引用原 worktree 的 CA 目录，不复制根私钥到 Git 或容器；删除原 worktree 前须迁移 CA 并修改配置。
- 真机分配时亮屏并请求关闭非安全锁屏，不处理 PIN/密码。释放时停止本轮目标 App（包括其已知外部前台流程），仅移除本轮 reverse/hosts，恢复代理，再停止目标并清空 logcat；保留登录数据。分配和清理均不修改目标包的启用状态，不执行 enable 或 disable-user。不会强停所有系统进程。
- 真机释放以线程锁和跨进程文件锁串行化；卸载 hosts 失败会保留恢复记录，不伪报清理成功。
- `observe-submit` 按真实设备身份选 slot，保留完整提交上下文和重放就绪屏障。
- 合并 agent 工具与提示词：保留 `validate`、`service-clear`、`loopback-clear`、安全的 `--help`，并提示用 curl 检查连通性而非 ping。

## 验证记录

验证产物放在 `/HDD/d3008/WebViewBench/merge-validation-20261007*`，未使用原正式批次的 state。主分支的现有真机配置已切换到本次预编译的独立镜像标签；旧 worktree 的配置和旧镜像标签保留。验证镜像使用独立标签 `webviewbench-test-agent:unified-20261007` 和 `webviewbench-judge:unified-20261007`，不覆盖旧镜像标签。

- 本地完整测试：220 项通过，包含提交冻结、FINAL CLI、后端生命周期、设备身份/租约、HTTP/HTTPS 代理、独立模型任务中转端口并发、连接突发和高文件描述符转发。
- 固定脚本 AVD 实测：iHerb 的 Test 与独立重放均完成 HTTP、HTTPS 的 JavaScript `hello world` 回传，临时 AVD 已销毁。
- DeepSeek AVD 实测：批次 `d015c5d917f04d22969bbcc676169e03`，Test 正常提交，独立 Judge `judge-claudecode-deepseekv4flash-iHerb-1-4525406908aa` 得到 P3/S0。
- DeepSeek 真机实测：OnePlus 的夸克，批次 `753d041591264e22b745d3dc44097ec7`，Test 正常提交，独立 Judge `judge-claudecode-deepseekv4pro-quark-1-e1320a39aee8` 得到 P3/S0。Test 与 Judge 均为 deepseek-v4-pro / Claude Code / medium，各限时 600 秒。
- 固定脚本真机普通后台模式最终复测：四台各两轮，共 8 次 Test 与 8 次独立重放全部通过，每次 HTTP/HTTPS JavaScript 回传成功，释放后代理为 `:0`、无目标 App 进程、hosts 恢复，四台均在线。报告：`/HDD/d3008/WebViewBench/merge-validation-20261007-final/phone-report.json`。非零 slot 的 observe 已成功选择 Pixel2XL，并完成冻结脚本，exit code 0；普通模式最终 observe run 为 `observe-manual-unknown-merge-quark-3-1-28abfe8cddbe`，HTTP/HTTPS 回传均成功。

集成验证修复了两处额外问题：模型代理原先固定使用 `18080 + slot`，不同进程的同 slot 会抢端口，现由监听器绑定系统分配端口后原子发布；服务代理默认接收队列只有 5，浏览器突发连接会让共享 ADB 的本地 connect 阻塞，同时 select 在 fd 超过 1023 时失败，现增大队列并使用 poll。释放顺序也增加先停目标 App、再撤映射。

早期失败记录保留：ADB shell 阻塞导致页面重放失败；一次模型 Test 因中转端口占用未启动；首轮 AVD Judge 因 smoke rubric 残留 8080 得到 P0，统一为 20080 后使用同一冻结提交重新评分通过。所有失败产物保留，没有覆盖旧提交或旧评分。

最终设备检查：四台 `5555` 均可访问，代理 `:0`、hosts 恢复、夸克无进程、恢复租约 JSON 为 0。诊断跟踪已关闭，ADB 回到普通后台模式。检查产物为最终验证目录中的 `final-device-check.json`。这轮测试覆盖连接突发与连续两轮切换，不代表已经完成长时间压力测试。

复验本地测试：在 `android-benchmark` 下运行 `PYTHONPATH=.:.deps .venv/bin/python -m pytest -q`。最终真机验证目录保留 `validation.py`、逐轮证据、报告和测试日志；模型配置与结果在基础验证目录的 `model/` 下。
