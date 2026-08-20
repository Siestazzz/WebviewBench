# Android WebView Benchmark 项目介绍

## 1. 项目概述

Android WebView Benchmark 是一个面向智能 Agent 的 Android WebView 自动化测试框架。系统在 Linux/KVM 宿主机上运行 Android 模拟器，并在相互隔离的 Docker 容器中运行 Codex 或 Qoder Agent，使 Agent 能够完成应用操作、WebView 网络测试、结果验证和最终提交。

项目采用运行层和管理层两层结构。运行层负责执行实际测试，管理层负责任务编排、访问隔离、状态持久化和自动评分。每次测试都拥有独立的模拟器、ADB 服务、Docker 网络、访问令牌和运行目录，避免不同测试之间相互影响。

## 2. 系统总体架构

```mermaid
flowchart TB
    subgraph RUNTIME["运行层"]
        direction LR

        AGENT["Agent 容器<br/>执行测试任务"]
        ADB["ADB Gateway<br/>设备过滤与指令转发"]
        PROXY["网络代理<br/>流量转发与请求审计"]
        EMULATOR["Android 模拟器<br/>运行应用与 WebView"]

        AGENT <-->|"ADB 指令与执行结果"| ADB
        ADB <-->|"设备控制与状态返回"| EMULATOR

        AGENT <-->|"测试请求与响应"| PROXY
        PROXY <-->|"网络流量与响应"| EMULATOR
    end

    subgraph MANAGEMENT["管理层"]
        direction LR

        ORCH["任务编排<br/>生命周期与并发控制"]
        FILTER["隔离管理<br/>设备与访问过滤"]
        STATE["状态持久化<br/>数据库、日志与证据"]
        GRADE["提交评分<br/>冻结、评分与清理"]

        ORCH --> FILTER --> STATE --> GRADE
    end

    ORCH -.-> AGENT
    FILTER -.-> ADB
    STATE -.-> PROXY
    GRADE -.-> EMULATOR
```

运行层包含两条相互独立的测试链路：

- **ADB 控制链路：** `Agent 容器 ⇄ ADB Gateway ⇄ Android 模拟器`
- **网络测试链路：** `Agent 容器 ⇄ 网络代理 ⇄ Android 模拟器`

ADB 指令只经过 ADB Gateway，网络测试流量只经过网络代理。管理层位于运行层下方，为各组件提供资源分配、安全控制、状态记录和评分能力。

## 3. 运行层

### 3.1 Agent 容器

Agent 容器是测试任务的执行主体。容器接收任务描述和运行级访问令牌，通过标准 `adb` 命令操作指定模拟器，并可以在工作目录中编写和调试测试服务。容器只能访问当前 Run 的私有网络和受限接口，无法访问其他测试设备或宿主机中的评分代码。

### 3.2 ADB Gateway

ADB Gateway 位于 Agent 与模拟器之间。每个 Run 使用独立的 ADB Server，Gateway 会过滤设备发现请求，并将所有设备操作绑定到当前 Run 的模拟器序列号。这样即使多个 Agent 并行运行，每个 Agent 也只能看到并操作自己的设备。

Agent 发出的 ADB 命令经 Gateway 转发到模拟器；模拟器的执行状态、命令输出和设备信息再通过 Gateway 返回 Agent。

### 3.3 网络代理

网络代理负责 WebView 测试流量的转发和审计。Agent 注册测试服务端口和 HTTPS 域名后，系统为当前 Run 生成独立证书，并将根证书安装到模拟器中。测试请求和响应通过代理在 Agent 测试服务与模拟器之间传递，同时写入请求审计日志。

网络代理只允许已经注册的域名和后端服务，未注册的请求会被拒绝，从而限制测试过程中的网络访问范围。

### 3.4 Android 模拟器

Android 模拟器直接运行在 Linux/KVM 宿主机上。系统基于 Android 31 基础 AVD 为每次测试创建干净副本，并为不同并发槽位分配独立的模拟器端口和 ADB Server 端口。

测试分为 PRACTICE 和 FINAL 两种设备阶段。PRACTICE 设备用于动态调试，可以按配额替换；FINAL 设备是重新创建的干净环境，用于最终结果验证和评分。

## 4. 管理层

### 4.1 任务编排

管理层通过 Orchestrator 统一协调 Agent、模拟器、ADB Gateway、网络代理和评分器。运行器根据 `--parallel` 参数创建多个 AgentJob，并为每个任务分配独立的 Run ID 和执行槽位。

### 4.2 隔离管理

每个 Run 都拥有独立的 Docker 私有网络、ADB Server、ADB Gateway、访问令牌和证书。Agent 不能直接连接宿主机 ADB，也不能发现其他 Run 的模拟器。提交之后，面向 Agent 的 ADB Gateway 会立即被关闭，而宿主机评分器仍可通过内部 ADB Server 检查 FINAL 设备。

### 4.3 状态持久化

项目使用 SQLite 保存 Run 状态、设备信息和生命周期事件，并在 `.state/runs/<run-id>/` 下保存运行产物，包括：

- Agent 控制台日志和运行元数据；
- 控制 API 与网络请求审计日志；
- 各代模拟器和 ADB Gateway 日志；
- 冻结后的 Submission；
- 最终评分结果和证据文件。

### 4.4 提交与评分

Agent 完成 PRACTICE 测试后，通过 `webviewbench final` 进入 FINAL 阶段。系统会校验并冻结 `/workspace/submission`，在一个无模型凭据、无 ADB 权限、只读文件系统的独立容器中启动正式服务，同时销毁 PRACTICE 设备并创建干净的 FINAL 模拟器。

Agent 在 FINAL 设备上完成最终操作后调用 `webviewbench submit`。系统撤销 Agent 的设备访问权限，由隐藏评分器检查 FINAL 设备状态和冻结服务，生成评分结果及证据，最后清理模拟器、容器、私钥和私有网络。

## 5. 测试生命周期

```text
QUEUED
   ↓ 创建运行资源
PRACTICE
   ↓ 动态调试，可替换设备
FINAL
   ↓ 冻结提交并在干净设备上验证
SUBMITTED
   ↓ 撤销 Agent 访问权限
GRADING
   ↓ 隐藏评分器检查
COMPLETED / FAILED
```

### 5.1 Agent-as-a-Judge 任务

`agent-judge` 任务只在 PRACTICE 向测试 Agent 提供只读分析 APK，隐藏 metadata 不进入 Agent 的 prompt、环境、挂载或控制 API。进入 FINAL 后立即撤销测试 Agent 的 ADB 权限；平台在干净 FINAL 上执行冻结的 `exploit.sh`，再把 metadata 通过临时只读 secret volume 注入独立 Judge。测试 Agent 的运行时间硬上限为 40 分钟。

## 6. 项目特点

- **运行隔离：** 每个 Run 使用独立网络、ADB 服务、模拟器和访问令牌。
- **设备过滤：** ADB Gateway 将 Agent 限制在唯一指定的模拟器上。
- **动态测试：** Agent 可以在 PRACTICE 阶段反复验证或更换干净设备。
- **提交冻结：** FINAL 服务来自只读快照，不再使用开发阶段的运行进程。
- **可追溯性：** 控制操作、网络请求、设备日志和评分证据均会持久化。
- **自动评分：** 提交后自动撤销 Agent 权限，并由宿主机评分器完成检查。

## 7. 快速运行

首次使用时，创建项目本地的 Android 基础 AVD：

```bash
./scripts/bootstrap.sh
./scripts/wvb prepare
```

运行一个默认 Codex Agent：

```bash
./scripts/wvb run --task write-file --parallel 1 --providers codex
```

并行运行多个 Agent：

```bash
./scripts/wvb run \
  --task write-file \
  --parallel 3 \
  --providers codex,qodercn \
  --agent-timeout 600
```

测试完成后，评分结果和相关运行证据保存在 `.state/runs/<run-id>/` 目录中。
