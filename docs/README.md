# WebViewBench 文档中心

仓库根目录的 [`README.md`](../README.md) 是项目总入口。本目录集中保存架构、组件、
评分和离线轨迹文档；源码目录只保留代码、运行时输入及与文件强绑定的配置。

## 推荐阅读顺序

1. [批次、延迟 Judge 与重复评分](architecture/BATCH_JUDGE_GUIDE.zh-CN.md)：先理解当前三个运行入口和持久化模型。
2. [运行流程详解](architecture/RUNTIME_FLOW_GUIDE.zh-CN.md)：建立 Test 与 Judge 两阶段的完整时间线。
3. [核心实现详解](architecture/IMPLEMENTATION_GUIDE.zh-CN.md)：再按模块和调用链深入源码。
4. [ADB 运行机制详解](architecture/ADB_RUNTIME_GUIDE.zh-CN.md)：理解设备控制、隔离和 HTTPS reverse 链路。
5. [网络运行机制详解](architecture/NETWORK_RUNTIME_GUIDE.zh-CN.md)：理解容器网络、模型出网、控制面和 HTTPS 路由。
6. [Android benchmark 使用说明](components/android-benchmark.md)：查看构建、运行、测试和 submission 合同。
7. [评分准则](WebViewBench评分准则.md)：了解 Agent Judge 的进度与严重度判定。
8. [网络出口与 AVD localhost 改造说明](changes/NETWORK_EGRESS_LOOPBACK_REFACTOR.zh-CN.md)：查看本次修改、验收记录和安全边界。

## 架构

- [批次、延迟 Judge 与重复评分](architecture/BATCH_JUDGE_GUIDE.zh-CN.md)
- [运行流程详解](architecture/RUNTIME_FLOW_GUIDE.zh-CN.md)
- [核心实现详解](architecture/IMPLEMENTATION_GUIDE.zh-CN.md)
- [ADB 运行机制详解](architecture/ADB_RUNTIME_GUIDE.zh-CN.md)
- [网络运行机制详解](architecture/NETWORK_RUNTIME_GUIDE.zh-CN.md)

## 组件与运维

- [Android benchmark](components/android-benchmark.md)
- [Test Agent 运行环境、可见输入与完整提示词](components/test-agent.md)
- [Judge Agent 运行环境、可见输入与完整提示词](components/judge-agent.md)
- [Test/Judge Agent 镜像](components/agent-docker.md)
- [远程 Android 模拟器](components/android-runtime.md)
- [Android 12 AVD 镜像构建](components/android-runtime-tools.md)
- [Android curl 资产](components/android-curl-asset.md)

## 变更说明

- [网络出口、危险目标过滤与 AVD localhost 回传](changes/NETWORK_EGRESS_LOOPBACK_REFACTOR.zh-CN.md)

## 离线轨迹抽取

- [traceextract 使用说明](trace/README.md)
- [traceextract 模块说明](trace/OVERVIEW.md)
- [traceextract 设计与实施计划](trace/PLAN.md)

## 目录说明

`com.mm.android.smartlifeiot_6.8.0.apk` 和 `metadata.json` 是历史调试 fixture，不是正式
批量入口的数据发现机制。当前正式样本完全由 `samples.csv` 中的 APK、metadata 和 AVD
直接路径决定。

`android-benchmark/prompts/` 下的 Markdown 文件是运行时注入给 Test/Judge Agent 的
prompt，不属于项目文档，因此仍与代码放在一起。

- [批处理 CSV 与样本信息隔离](components/batch-results.md)
