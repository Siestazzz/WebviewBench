#!/usr/bin/env bash
set -Eeuo pipefail

# start_device.sh — 启动 headless Android 模拟器（仅启动设备，不安装任何 APK）。
#
# 核心行为：
#   无 --avd     从 base AVD 复制一个全新 AVD 再启动（默认名 openclaw_demo_<UTC时间戳>）
#   --avd <name> 直接使用指定 AVD（先查脚本 AVD 目录，再查系统 ~/.android/avd）
#
# 自动做三件隔离，避免与既有进程冲突：
#   1. 专用 adb server 端口（默认自动选 15000-15199 中空闲者）
#   2. 模拟器 console 端口（默认自动选 5554-5586 偶数中空闲者）
#   3. 独立的 ANDROID_AVD_HOME / ANDROID_USER_HOME（不碰默认 ~/.android）

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SDK="${ANDROID_SDK_ROOT:-/home/d3008/phy/workspace/languages/Android/Sdk}"
EMULATOR="$SDK/emulator/emulator"
ADB="$SDK/platform-tools/adb"
USER_HOME="$ROOT_DIR/.state/android-user"

DEFAULT_BASE="$ROOT_DIR/.state/base-avd/webviewbench_api31_base.avd"
DEFAULT_AVD_HOME="$ROOT_DIR/.state/device-avds"

AVD_NAME=""          # 指定要用的 AVD（--avd）
COPY_NAME=""         # 复制出的新 AVD 名字（--name，仅无 --avd 时生效）
BASE_AVD="$DEFAULT_BASE"
AVD_HOME="$DEFAULT_AVD_HOME"
ADB_PORT=""
EMU_PORT=""
WIPE=1
WAIT=1
USED_EXISTING=0

usage() {
  cat <<'EOF'
用法: start_device.sh [选项]

  （无 --avd）  从 base AVD 复制一个全新 AVD 并启动
  --avd <name>  直接使用指定 AVD（先在脚本 AVD 目录，再系统 ~/.android/avd 查找）

选项:
  -a, --avd <name>        指定要启动的 AVD 名称
  -n, --name <name>       复制出的新 AVD 名称（默认 openclaw_demo_<UTC时间戳>，仅无 --avd 时生效）
  -b, --base <path>       base AVD 目录（默认 .state/base-avd/webviewbench_api31_base.avd）
      --avd-home <dir>    脚本维护的 AVD 目录（默认 .state/device-avds）
  -p, --adb-port <n>      专用 adb server 端口（默认自动选 15000-15199 空闲者）
  -e, --emu-port <n>      模拟器 console 端口（默认自动选 5554-5586 偶数空闲者）
      --no-wipe           不重置数据分区（默认会 -wipe-data）
      --no-wait           不等待系统 boot（默认等待 sys.boot_completed=1）
  -h, --help              显示本帮助
EOF
}

pick_free_adb_port() {
  local p
  for p in $(seq 15000 15199); do
    ss -tln 2>/dev/null | grep -q ":$p " || { echo "$p"; return 0; }
  done
  echo "错误：15000-15199 无空闲端口" >&2
  return 1
}

pick_free_emu_port() {
  local p
  for p in $(seq 5554 2 5586); do
    ss -tln 2>/dev/null | grep -q ":$p " || { echo "$p"; return 0; }
  done
  echo "错误：5554-5586 无空闲偶数端口" >&2
  return 1
}

while [ $# -gt 0 ]; do
  case "$1" in
    -a|--avd)       AVD_NAME="${2:-}"; shift 2 ;;
    --avd=*)        AVD_NAME="${1#*=}"; shift ;;
    -n|--name)      COPY_NAME="${2:-}"; shift 2 ;;
    --name=*)       COPY_NAME="${1#*=}"; shift ;;
    -b|--base)      BASE_AVD="${2:-}"; shift 2 ;;
    --base=*)       BASE_AVD="${1#*=}"; shift ;;
    --avd-home)     AVD_HOME="${2:-}"; shift 2 ;;
    --avd-home=*)   AVD_HOME="${1#*=}"; shift ;;
    -p|--adb-port)  ADB_PORT="${2:-}"; shift 2 ;;
    --adb-port=*)   ADB_PORT="${1#*=}"; shift ;;
    -e|--emu-port)  EMU_PORT="${2:-}"; shift 2 ;;
    --emu-port=*)   EMU_PORT="${1#*=}"; shift ;;
    --no-wipe)      WIPE=0; shift ;;
    --no-wait)      WAIT=0; shift ;;
    -h|--help)      usage; exit 0 ;;
    *) echo "未知选项: $1（--help 查看用法）" >&2; exit 1 ;;
  esac
done

# ---- 工具存在性 ----
[ -x "$EMULATOR" ] || { echo "错误：找不到 emulator: $EMULATOR" >&2; exit 1; }
[ -x "$ADB" ]      || { echo "错误：找不到 adb: $ADB" >&2; exit 1; }

# ---- 确定要启动的 AVD ----
if [ -n "$AVD_NAME" ]; then
  if [ -d "$AVD_HOME/$AVD_NAME.avd" ]; then
    USE_AVD_HOME="$AVD_HOME"
  elif [ -d "$HOME/.android/avd/$AVD_NAME.avd" ]; then
    USE_AVD_HOME="$HOME/.android/avd"
  else
    echo "错误：指定 AVD '$AVD_NAME' 不存在（$AVD_HOME 或 $HOME/.android/avd）" >&2
    exit 1
  fi
  echo ">> 使用现有 AVD: $AVD_NAME（$USE_AVD_HOME）"
  USED_EXISTING=1
else
  [ -d "$BASE_AVD" ] || { echo "错误：base AVD 不存在: $BASE_AVD（可用 -b 指定）" >&2; exit 1; }
  AVD_NAME="${COPY_NAME:-openclaw_demo_$(date -u +%Y%m%dT%H%M%SZ)}"
  [ -d "$AVD_HOME/$AVD_NAME.avd" ] && { echo "错误：$AVD_HOME/$AVD_NAME.avd 已存在" >&2; exit 1; }
  mkdir -p "$AVD_HOME"
  cp -a --reflink=auto "$BASE_AVD" "$AVD_HOME/$AVD_NAME.avd"
  cat > "$AVD_HOME/$AVD_NAME.ini" <<EOF
avd.ini.encoding=UTF-8
path=$AVD_HOME/$AVD_NAME.avd
target=android-31
EOF
  sed -i "s/^avd\.id = .*/avd.id = $AVD_NAME/; s/^avd\.name = .*/avd.name = $AVD_NAME/" \
      "$AVD_HOME/$AVD_NAME.avd/config.ini"
  USE_AVD_HOME="$AVD_HOME"
  echo ">> 已从 base 复制新 AVD: $AVD_NAME（$USE_AVD_HOME）"
fi

# ---- 端口（未指定则自动选空闲）----
[ -n "$ADB_PORT" ] || ADB_PORT="$(pick_free_adb_port)"
[ -n "$EMU_PORT" ] || EMU_PORT="$(pick_free_emu_port)"
SERIAL="emulator-$EMU_PORT"

# ---- 运行目录（日志 / pid）----
RUN_ROOT="${RUN_ROOT:-$ROOT_DIR/.state/device-runs/$(date -u +%Y%m%dT%H%M%SZ)}"
mkdir -p "$RUN_ROOT/logs"

# ---- 重复启动保护 ----
if pgrep -af "$EMULATOR" 2>/dev/null | grep -q -- "-avd $AVD_NAME "; then
  echo "警告：AVD '$AVD_NAME' 似乎已在运行，继续启动可能导致端口冲突" >&2
fi

# ---- 启动专用 adb server（不碰默认 5037）----
"$ADB" -P "$ADB_PORT" start-server
echo ">> adb server 端口: $ADB_PORT | console 端口: $EMU_PORT | serial: $SERIAL"

# ---- 启动模拟器（headless，nohup 后台，进程独立于本脚本）----
export ANDROID_AVD_HOME="$USE_AVD_HOME" ANDROID_USER_HOME="$USER_HOME" \
       ANDROID_ADB_SERVER_PORT="$ADB_PORT" ANDROID_SDK_ROOT="$SDK" ANDROID_HOME="$SDK"
WIPE_ARGS=()
[ "$WIPE" = "1" ] && WIPE_ARGS=(-wipe-data)
nohup "$EMULATOR" -avd "$AVD_NAME" -port "$EMU_PORT" -no-window -no-audio -no-boot-anim \
    -netdelay none -netfast -no-snapshot "${WIPE_ARGS[@]}" -no-metrics \
    > "$RUN_ROOT/logs/emulator.stdout.log" 2> "$RUN_ROOT/logs/emulator.stderr.log" &
EMU_PID=$!
echo "$EMU_PID" > "$RUN_ROOT/emulator.pid"
echo ">> 模拟器已启动（PID $EMU_PID），日志: $RUN_ROOT/logs"

# ---- 等待 boot（除非 --no-wait）----
if [ "$WAIT" = "1" ]; then
  BOOT=""
  for i in $(seq 1 72); do
    # pipefail 下设备 offline 时 adb 返回非零，|| true 兜底避免 set -e 中断
    BOOT=$("$ADB" -P "$ADB_PORT" -s "$SERIAL" shell getprop sys.boot_completed 2>/dev/null | tr -d '\r') || true
    [ "$BOOT" = "1" ] && break
    sleep 5
  done
  if [ "$BOOT" = "1" ]; then
    echo ">> 系统 boot 完成（约 $((i * 5))s）"
  else
    echo "!! 6 分钟内未完成 boot，请检查 $RUN_ROOT/logs/emulator.stderr.log" >&2
    exit 1
  fi
fi

# ---- 结果输出 + PC 端连接提示 ----
echo
echo "=============================================="
echo "  设备就绪: $SERIAL"
echo "  AVD:          $AVD_NAME（$USE_AVD_HOME）"
echo "  emulator PID: $EMU_PID"
echo "  adb 端口:     $ADB_PORT（专用 server）"
echo "  日志:         $RUN_ROOT/logs"
echo "=============================================="
echo
echo "在你自己的 PC 上观察（scrcpy）:"
echo "  adb kill-server"
echo "  ssh -N -C -L 5037:127.0.0.1:$ADB_PORT <你的ssh地址>"
echo "  adb devices            # 应看到 $SERIAL  device"
echo "  scrcpy -s $SERIAL"
echo
if [ "$USED_EXISTING" = "0" ]; then
  echo "提示：下次想复用这个 AVD，可执行："
  echo "  $0 --avd $AVD_NAME --avd-home $USE_AVD_HOME"
fi
