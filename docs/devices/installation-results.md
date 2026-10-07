# 四台真机 APK 安装结果

29 个成功项目均在安装后逐项核对包名、版本与安装路径。三台完成最终包清单复核；Pixel 2 XL 在逐项核对完成后离线，最终复核暂未完成。本次未启动 App、未运行 test / judge，也未自动登录。

| 设备 | 成功安装的目标 App 数 |
|---|---:|
| Pixel 3 XL | 8 |
| OnePlus 9 | 7 |
| Pixel 3 XL-2 | 7 |
| Pixel 2 XL | 7 |

## 未安装项目

| 样本 | 原因 |
|---|---|
| DuckDuckGo-1 | 缺少 requiredSplitTypes 指定的 base__abi、base__density；现有目录仅有 base APK，用户确认没有完整包 |
| Expedia-1 | minSdkVersion=32；现有设备 API 30/31 |
| substack-1 | minSdkVersion=32；现有设备 API 30/31 |
| tinder-1 | minSdkVersion=32；现有设备 API 30/31 |

[逐 App 安装结果](app-install-results.csv) · [最终分配清单](app-install-plan.csv) · [设备配置](physical-devices.csv)

保留原 APK 和已有应用数据。未卸载、清空数据、强制降级或修改最低系统版本；未操作小米平板及 AVD。

原始证据位于 `android-benchmark/.state/app-install-four-phones/`，包括 APK 清单、签名摘要、安装日志、安装前后包清单及逐包版本核对。

OnePlus 的 Tabelog 拆分安装由系统安装器返回缺包错误，同一组 APK 转移至 Pixel 3 XL 后成功。已停止本轮对应的 ADB 安装客户端；系统对会话 `759920143` 的放弃请求返回成功，但日志显示提交后忽略放弃，最终仍列为活动会话。为保留设备状态，未重启或强行删除其暂存目录；更早的其他安装会话未操作。
