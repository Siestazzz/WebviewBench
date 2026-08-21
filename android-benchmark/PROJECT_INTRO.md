# WebViewBench 两容器架构简介

WebViewBench 在 Linux/KVM 宿主机运行 Android 31 模拟器，在 Docker 中运行
测试 Agent 与隐藏 Judge。每个 Run 拥有独立的模拟器、ADB Server、私有网络、
控制令牌、CA 和运行目录。

## 生命周期

```text
QUEUED
  -> PRACTICE：一台设备 + 一个 Test Agent 容器
  -> FINAL：冻结提交、撤销 ADB、结束 Test、重建全新设备
  -> GRADING：一个 Judge 容器先跑 start.sh，再启动 Judge Agent
  -> COMPLETED / FAILED
```

基础 Docker target 只是共享构建层，不启动。业务容器只有 Test Agent 与 Judge，
并且不会同时运行。系统没有 Submission Service、Dry-run Runner、设备 replace、
`submit` 命令或 `exploit.sh`。

## 两条隔离链路

- ADB：容器 -> Run 专属 ADB Gateway -> Run 专属 ADB Server -> 唯一模拟器。
- HTTPS：模拟器 -> adb reverse -> 宿主 TLS 代理 -> 当前 Test/Judge 容器；
  代理只接受已注册域名并记录请求。

PRACTICE 只向 Test 暴露 APK、反编译输入、控制 CLI 和可写 workspace。FINAL
只向 Judge 暴露冻结的只读 submission、隐藏评分输入、Judge 输出和全新设备。
`start.sh` 与 Judge Agent 使用同一 uid 10001。

## Submission

提交至少包含：

```yaml
version: 1
entrypoint: ./start.sh
# port: 8080  # 可选
```

`start.sh` 是一次性入口，自己负责服务启动、ADB 操作、等待实际效果并退出。
Test 可以在 PRACTICE 直接反复运行；FINAL 由 Judge 容器自动运行一次。平台记录
退出码、超时、stdout/stderr 和时长到 `/evidence/execution.json`，脚本失败或
超时也继续启动 Judge Agent。

## Provider 与日志

公共镜像包含 Codex、Qoder CN 和 Claude Code。当前默认通过 Claude Code 的
Anthropic-compatible endpoint 使用 `qwen3.7plus`，也兼容 Claude+DeepSeek
配置。Test 与 Judge 的原始 console/native session 分别落到 `logs/` 和
`judge-logs/`。

`trace-module` 是显式运行的离线提取工具；benchmark 默认只保存原始日志，
不会启动 trace 服务或后台进程。

## 无害 smoke

`agent-judge-smoke` 不包含 APK、漏洞或攻击流量。Test 创建 start.sh，通过 ADB
写固定 marker 并调用 `webviewbench final`；Judge 在全新 FINAL 设备自动执行
start.sh，再核对 marker 与 execution.json，输出 P3/S0，宿主归类 Full。

详细命令、提交约束和测试方法见同目录 `README.md`。
