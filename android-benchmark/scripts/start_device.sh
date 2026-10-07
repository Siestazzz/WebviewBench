#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_PATH="$(readlink -f "${BASH_SOURCE[0]}")"
SCRIPT_DIR="$(cd "$(dirname "$SCRIPT_PATH")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
WEBVIEWBENCH_ROOT="$(cd "$PROJECT_ROOT/.." && pwd)"
RUNTIME_ROOT="$WEBVIEWBENCH_ROOT/android-runtime"
if [ -f "$PROJECT_ROOT/.env" ]; then
  set -a
  # shellcheck disable=SC1091
  source "$PROJECT_ROOT/.env"
  set +a
fi
TOOLS_SDK="${ANDROID_TOOLS_SDK:-${ANDROID_SDK_ROOT:-}}"
[ -n "$TOOLS_SDK" ] || { echo "错误：请在 $PROJECT_ROOT/.env 配置 ANDROID_SDK_ROOT" >&2; exit 1; }
[ -n "${WEBVIEWBENCH_DATA_ROOT:-}" ] || { echo "错误：请在 $PROJECT_ROOT/.env 配置 WEBVIEWBENCH_DATA_ROOT" >&2; exit 1; }
EMULATOR="$TOOLS_SDK/emulator/emulator"
ADB="$TOOLS_SDK/platform-tools/adb"
RUNTIME_SDK="$RUNTIME_ROOT/sdk"
HOST_LIB_DIR="$RUNTIME_ROOT/host-libs/usr/lib/x86_64-linux-gnu"
[ ! -d "$HOST_LIB_DIR" ] || export LD_LIBRARY_PATH="$HOST_LIB_DIR:$HOST_LIB_DIR/pulseaudio${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
AVD_HOME="$WEBVIEWBENCH_DATA_ROOT/avds/instances"
STATE_ROOT="$WEBVIEWBENCH_DATA_ROOT/manual-device-state"
RUNS_ROOT="$STATE_ROOT/runs"
LOCKS_ROOT="$STATE_ROOT/locks"
USER_HOME="$STATE_ROOT/user-home"

AVD_NAME=""
COPY_FROM=""
PROFILE="api31-default"
PROFILE_EXPLICIT=0
PROFILE_API=""
PROFILE_ABI=""
PROFILE_BASE=""
PROFILE_IMAGE=""
ADB_PORT=""
EMU_PORT=""
SCRCPY_PORT=""
BOOT_TIMEOUT=360
WIPE=0
COLD_BOOT=0
CREATED_AVD=0
START_SUCCEEDED=0
EMU_PID=""
RUN_DIR=""
RUN_DIR_OWNED=0
AVD_LOCK_FILE=""
SOURCE_LOCK_FILE=""

usage() {
  cat <<'EOF'
用法: start_device.sh <avd-name> [选项]

AVD 不存在时自动从 base 创建；已存在时保留原数据。

  --avd-home <目录>       使用指定目录内已有的 AVD
  --wipe                  清空已有 AVD 数据和 snapshot 后冷启动
  --cold-boot             跳过旧 snapshot 冷启动，关机时仍保存新 snapshot
  --copy-from <avd-name>  目标不存在时，完整复制一个已停止的 AVD 后启动
  --profile <profile>     新建实例的 rooted base profile：
                          api30-compat | api31-default | api33-modern
                          默认 api31-default
  --adb-port <1-65535>    指定专用 adb server 端口
  --emu-port <even-port>  指定 emulator console 偶数端口
  --scrcpy-port <port>    指定 scrcpy 转发端口
  --boot-timeout <秒>     等待启动超时，默认 360
  -h, --help              显示帮助
EOF
}

die() { echo "错误：$*" >&2; exit 1; }

valid_name() { [[ "$1" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]]; }
normalize_name() { local name="$1"; printf '%s' "${name%.avd}"; }
valid_port() { [[ "$1" =~ ^[0-9]+$ ]] && (( 10#$1 >= 1 && 10#$1 <= 65535 )); }
port_listening() { ss -H -ltn "sport = :$1" 2>/dev/null | grep -q .; }

port_claimed() {
  local port="$1" meta value
  port_listening "$port" && return 0
  shopt -s nullglob
  for meta in "$RUNS_ROOT"/*/connection.json; do
    for key in adb_port emu_port scrcpy_port; do
      value=$(jq -r ".$key // empty" "$meta" 2>/dev/null || true)
      [ "$value" = "$port" ] && return 0
    done
    value=$(jq -r '.emu_port // empty' "$meta" 2>/dev/null || true)
    [ -n "$value" ] && [ "$((value + 1))" = "$port" ] && return 0
  done
  return 1
}

pick_port() {
  local start="$1" end="$2" step="$3" need_neighbor="${4:-0}" p
  for ((p=start; p<=end; p+=step)); do
    port_claimed "$p" && continue
    if [ "$need_neighbor" = 1 ]; then
      (( p < 65535 )) || continue
      port_claimed "$((p + 1))" && continue
    fi
    echo "$p"
    return 0
  done
  return 1
}

pid_matches_avd() {
  pid_matches_name "$1" "$AVD_NAME"
}

pid_matches_name() {
  local pid="$1" name="$2" cmd exe
  [[ "$pid" =~ ^[0-9]+$ ]] || return 1
  [ -r "/proc/$pid/cmdline" ] || return 1
  cmd=$(tr '\0' ' ' < "/proc/$pid/cmdline")
  exe=$(readlink -f "/proc/$pid/exe" 2>/dev/null || true)
  [[ "$cmd" == *"-avd $name "* ]] || return 1
  [[ "$exe" == "$TOOLS_SDK/emulator/"* ]]
}

avd_is_running() {
  local name="$1" proc pid
  for proc in /proc/[0-9]*; do
    pid="${proc##*/}"
    pid_matches_name "$pid" "$name" && return 0
  done
  return 1
}

cleanup_failure() {
  local rc=$?
  [ "$START_SUCCEEDED" = 1 ] && return 0
  trap - EXIT INT TERM
  if [ -n "${SOURCE_LOCK_FD:-}" ]; then
    flock -u "$SOURCE_LOCK_FD" 2>/dev/null || true
    eval "exec ${SOURCE_LOCK_FD}>&-" 2>/dev/null || true
  fi
  if [ -n "$EMU_PID" ] && pid_matches_avd "$EMU_PID"; then
    kill "$EMU_PID" 2>/dev/null || true
    for _ in $(seq 1 20); do kill -0 "$EMU_PID" 2>/dev/null || break; sleep 0.25; done
    kill -9 "$EMU_PID" 2>/dev/null || true
  fi
  if [ -n "$ADB_PORT" ] && valid_port "$ADB_PORT"; then
    "$ADB" -P "$ADB_PORT" -s "emulator-${EMU_PORT:-0}" forward --remove "tcp:${SCRCPY_PORT:-0}" >/dev/null 2>&1 || true
    "$ADB" -P "$ADB_PORT" kill-server >/dev/null 2>&1 || true
  fi
  [ "$RUN_DIR_OWNED" = 1 ] && [ -n "$RUN_DIR" ] && rm -rf -- "$RUN_DIR"
  [ -n "$AVD_LOCK_FILE" ] && rm -f -- "$AVD_LOCK_FILE"
  [ -n "$SOURCE_LOCK_FILE" ] && rm -f -- "$SOURCE_LOCK_FILE"
  if [ "$CREATED_AVD" = 1 ]; then
    rm -rf -- "$AVD_HOME/$AVD_NAME.avd"
    rm -f -- "$AVD_HOME/$AVD_NAME.ini"
  fi
  exit "$rc"
}
trap cleanup_failure EXIT INT TERM

[ $# -gt 0 ] || { usage >&2; exit 2; }
case "$1" in -h|--help) usage; exit 0 ;; -*) die "第一个参数必须是 AVD 名" ;; esac
AVD_NAME="$(normalize_name "$1")"; shift
valid_name "$AVD_NAME" || die "非法 AVD 名 '$AVD_NAME'（仅允许字母、数字、点、下划线和短横线，最长 64）"

while [ $# -gt 0 ]; do
  case "$1" in
    --avd-home) [ $# -ge 2 ] || die "--avd-home 缺少值"; AVD_HOME="$(realpath -e "$2")"; [ -d "$AVD_HOME/$AVD_NAME.avd" ] || die "指定目录缺少已有 AVD $AVD_NAME"; shift 2 ;;
    --wipe) WIPE=1; shift ;;
    --cold-boot) COLD_BOOT=1; shift ;;
    --copy-from) [ $# -ge 2 ] || die "--copy-from 缺少值"; COPY_FROM="$2"; shift 2 ;;
    --copy-from=*) COPY_FROM="${1#*=}"; shift ;;
    --profile) [ $# -ge 2 ] || die "--profile 缺少值"; PROFILE="$2"; PROFILE_EXPLICIT=1; shift 2 ;;
    --profile=*) PROFILE="${1#*=}"; PROFILE_EXPLICIT=1; shift ;;
    --adb-port) [ $# -ge 2 ] || die "--adb-port 缺少值"; ADB_PORT="$2"; shift 2 ;;
    --adb-port=*) ADB_PORT="${1#*=}"; shift ;;
    --emu-port) [ $# -ge 2 ] || die "--emu-port 缺少值"; EMU_PORT="$2"; shift 2 ;;
    --emu-port=*) EMU_PORT="${1#*=}"; shift ;;
    --scrcpy-port) [ $# -ge 2 ] || die "--scrcpy-port 缺少值"; SCRCPY_PORT="$2"; shift 2 ;;
    --scrcpy-port=*) SCRCPY_PORT="${1#*=}"; shift ;;
    --boot-timeout) [ $# -ge 2 ] || die "--boot-timeout 缺少值"; BOOT_TIMEOUT="$2"; shift 2 ;;
    --boot-timeout=*) BOOT_TIMEOUT="${1#*=}"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "未知选项 '$1'" ;;
  esac
done

case "$PROFILE" in
  api30-compat)
    PROFILE_API=30
    PROFILE_ABI=x86_64
    PROFILE_BASE="$RUNTIME_ROOT/avds/base/webviewbench_api30_compat_base.avd"
    PROFILE_IMAGE="system-images/android-30/google_apis/x86_64/"
    ;;
  api31-default)
    PROFILE_API=31
    PROFILE_ABI=x86_64
    PROFILE_BASE="$RUNTIME_ROOT/avds/base/webviewbench_api31_base.avd"
    PROFILE_IMAGE="system-images/android-31/google_apis/x86_64/"
    ;;
  api33-modern)
    PROFILE_API=33
    PROFILE_ABI=x86_64
    PROFILE_BASE="$RUNTIME_ROOT/avds/base/webviewbench_api33_modern_base.avd"
    PROFILE_IMAGE="system-images/android-33/google_apis/x86_64/"
    ;;
  *) die "未知 profile '$PROFILE'（可选 api30-compat | api31-default | api33-modern）" ;;
esac
BASE_AVD="$PROFILE_BASE"

profile_from_config() {
  local avd_dir="$1" image target
  [ -f "$avd_dir/config.ini" ] || return 1
  image=$(sed -n -E 's|^image\.sysdir\.1 *= *||p' "$avd_dir/config.ini" | tail -1)
  target=$(sed -n -E 's|^target *= *android-([0-9]+).*|\1|p' "$avd_dir/config.ini" | tail -1)
  case "$image:$target" in
    system-images/android-30/google_apis/x86_64/:30) echo api30-compat ;;
    system-images/android-31/google_apis/x86_64/:31) echo api31-default ;;
    system-images/android-33/google_apis/x86_64/:33) echo api33-modern ;;
    *) return 1 ;;
  esac
}

verify_instance_profile() {
  local avd_dir="$1" actual
  actual=$(profile_from_config "$avd_dir") || die "无法识别 $avd_dir 的 system image/profile"
  [ "$actual" = "$PROFILE" ] || die "AVD profile 不匹配：实例为 '$actual'，请求为 '$PROFILE'"
}

if [ -n "$COPY_FROM" ]; then
  COPY_FROM="$(normalize_name "$COPY_FROM")"
  valid_name "$COPY_FROM" || die "非法源 AVD 名 '$COPY_FROM'"
  [ "$COPY_FROM" != "$AVD_NAME" ] || die "目标 AVD 与 --copy-from 源 AVD 不能相同"
fi

[ -x "$EMULATOR" ] || die "找不到 emulator: $EMULATOR"
[ -x "$ADB" ] || die "找不到 adb: $ADB"
if [ ! -d "$AVD_HOME/$AVD_NAME.avd" ] && [ -z "$COPY_FROM" ]; then
[ -d "$BASE_AVD" ] || die "runtime 尚未初始化 profile '$PROFILE'，缺少 base AVD: $BASE_AVD"
[ -f "$RUNTIME_SDK/$PROFILE_IMAGE/system.img" ] || die "runtime 系统镜像不完整: $RUNTIME_SDK/$PROFILE_IMAGE"
verify_instance_profile "$BASE_AVD"
fi
[[ "$BOOT_TIMEOUT" =~ ^[0-9]+$ ]] && (( BOOT_TIMEOUT >= 1 )) || die "--boot-timeout 必须是正整数"
for value in "$ADB_PORT" "$EMU_PORT" "$SCRCPY_PORT"; do [ -z "$value" ] || valid_port "$value" || die "非法端口 '$value'"; done
[ -z "$EMU_PORT" ] || (( EMU_PORT % 2 == 0 )) || die "emulator console 端口必须为偶数"
[ -z "$EMU_PORT" ] || (( EMU_PORT < 65535 )) || die "emulator 还需要相邻端口，端口必须小于 65535"

mkdir -p "$AVD_HOME" "$RUNS_ROOT" "$LOCKS_ROOT" "$USER_HOME"
chmod 700 "$STATE_ROOT" "$RUNS_ROOT" "$LOCKS_ROOT" 2>/dev/null || true
AVD_LOCK_FILE="$LOCKS_ROOT/$AVD_NAME.lock"
exec {AVD_LOCK_FD}>"$AVD_LOCK_FILE"
flock -n "$AVD_LOCK_FD" || die "AVD '$AVD_NAME' 正在启动或停止"

RUN_DIR="$RUNS_ROOT/$AVD_NAME"
if [ -f "$RUN_DIR/connection.json" ]; then
  old_pid=$(jq -r '.pid // empty' "$RUN_DIR/connection.json" 2>/dev/null || true)
  if [ -n "$old_pid" ] && pid_matches_avd "$old_pid"; then
    die "AVD '$AVD_NAME' 已在运行（PID $old_pid）"
  fi
  rm -rf -- "$RUN_DIR"
fi

if [ -n "$COPY_FROM" ] && [ -d "$AVD_HOME/$AVD_NAME.avd" ]; then
  die "目标 AVD '$AVD_NAME' 已存在，--copy-from 只用于创建新 AVD"
fi

if [ ! -d "$AVD_HOME/$AVD_NAME.avd" ]; then
  [ ! -e "$AVD_HOME/$AVD_NAME.ini" ] || die "存在孤立配置 $AVD_NAME.ini，请先清理"
  CREATED_AVD=1
  if [ -n "$COPY_FROM" ]; then
    [ -d "$AVD_HOME/$COPY_FROM.avd" ] || die "源 AVD '$COPY_FROM' 不存在"
    [ -f "$AVD_HOME/$COPY_FROM.ini" ] || die "源 AVD '$COPY_FROM' 缺少 .ini"
    verify_instance_profile "$AVD_HOME/$COPY_FROM.avd"
    SOURCE_LOCK_FILE="$LOCKS_ROOT/$COPY_FROM.lock"
    exec {SOURCE_LOCK_FD}>"$SOURCE_LOCK_FILE"
    flock -n "$SOURCE_LOCK_FD" || die "源 AVD '$COPY_FROM' 正在启动或停止"
    avd_is_running "$COPY_FROM" && die "源 AVD '$COPY_FROM' 正在运行，必须先停止再复制"
    echo ">> AVD '$AVD_NAME' 不存在，正在完整复制 '$COPY_FROM'"
    cp -a --reflink=auto "$AVD_HOME/$COPY_FROM.avd" "$AVD_HOME/$AVD_NAME.avd"
    find "$AVD_HOME/$AVD_NAME.avd" -maxdepth 2 -type f \
      \( -name '*.lock' -o -name 'multiinstance.lock' \) -delete
    flock -u "$SOURCE_LOCK_FD"
    exec {SOURCE_LOCK_FD}>&-
    rm -f -- "$SOURCE_LOCK_FILE"
    SOURCE_LOCK_FILE=""
  else
    echo ">> AVD '$AVD_NAME' 不存在，正在从 base 创建"
    cp -a --reflink=auto "$BASE_AVD" "$AVD_HOME/$AVD_NAME.avd"
  fi
  cat > "$AVD_HOME/$AVD_NAME.ini" <<EOF
avd.ini.encoding=UTF-8
path=$AVD_HOME/$AVD_NAME.avd
path.rel=avds/instances/$AVD_NAME.avd
target=android-31
EOF
  sed -i -E \
    -e "s|^avd\.id *=.*|avd.id = $AVD_NAME|" \
    -e "s|^avd\.name *=.*|avd.name = $AVD_NAME|" \
    -e "s|^image\.sysdir\.1 *=.*|image.sysdir.1 = $PROFILE_IMAGE|" \
    -e "s|^target *=.*|target = android-$PROFILE_API|" \
    "$AVD_HOME/$AVD_NAME.avd/config.ini"
  sed -i -E "s|^target=.*|target=android-$PROFILE_API|" "$AVD_HOME/$AVD_NAME.ini"
else
  [ -f "$AVD_HOME/$AVD_NAME.ini" ] || die "缺少 $AVD_NAME.ini"
  verify_instance_profile "$AVD_HOME/$AVD_NAME.avd"
fi

# Some source AVDs were created with Quick Boot forcibly disabled. Normalize
# only the runtime copy so ordinary starts load/save the per-AVD snapshot.
sed -i -E \
  -e 's|^fastboot\.forceColdBoot *=.*|fastboot.forceColdBoot = no|' \
  -e 's|^fastboot\.forceFastBoot *=.*|fastboot.forceFastBoot = yes|' \
  "$AVD_HOME/$AVD_NAME.avd/config.ini"

if [ "$WIPE" = 1 ]; then
  echo ">> --wipe：删除与旧数据状态关联的 snapshot"
  rm -rf -- "$AVD_HOME/$AVD_NAME.avd/snapshots"
fi

exec {ALLOC_LOCK_FD}<"$STATE_ROOT"
flock "$ALLOC_LOCK_FD"
[ -n "$ADB_PORT" ] || ADB_PORT=$(pick_port 15000 15199 1 0) || die "无可用 ADB 端口"
[ -n "$EMU_PORT" ] || EMU_PORT=$(pick_port 5554 5680 2 1) || die "无可用 emulator 端口"
[ -n "$SCRCPY_PORT" ] || SCRCPY_PORT=$(pick_port 27183 27382 1 0) || die "无可用 scrcpy 端口"

port_claimed "$ADB_PORT" && die "ADB 端口 $ADB_PORT 已占用或已分配"
port_claimed "$EMU_PORT" && die "emulator 端口 $EMU_PORT 已占用或已分配"
port_claimed "$((EMU_PORT + 1))" && die "emulator 相邻端口 $((EMU_PORT + 1)) 已占用或已分配"
port_claimed "$SCRCPY_PORT" && die "scrcpy 端口 $SCRCPY_PORT 已占用或已分配"
for pair in "$ADB_PORT:$EMU_PORT" "$ADB_PORT:$((EMU_PORT+1))" "$ADB_PORT:$SCRCPY_PORT" "$EMU_PORT:$SCRCPY_PORT" "$((EMU_PORT+1)):$SCRCPY_PORT"; do
  [ "${pair%%:*}" != "${pair##*:}" ] || die "指定端口相互冲突: $pair"
done

RUN_DIR_OWNED=1
mkdir -p "$RUN_DIR/logs"
SERIAL="emulator-$EMU_PORT"
"$ADB" -P "$ADB_PORT" start-server >/dev/null {AVD_LOCK_FD}>&- {ALLOC_LOCK_FD}>&-

export ANDROID_AVD_HOME="$AVD_HOME"
export ANDROID_USER_HOME="$USER_HOME"
export ANDROID_SDK_ROOT="$RUNTIME_SDK"
export ANDROID_HOME="$RUNTIME_SDK"
export ANDROID_ADB_SERVER_PORT="$ADB_PORT"
BOOT_ARGS=()
GPU_MODE=swiftshader_indirect
if [ "$WIPE" = 1 ]; then
  BOOT_ARGS=(-wipe-data -no-snapshot-load)
elif [ "$COLD_BOOT" = 1 ]; then
  BOOT_ARGS=(-no-snapshot-load)
fi
STABILITY_CONFIG="$AVD_HOME/$AVD_NAME.avd/graphics-stability.json"
if [ -f "$STABILITY_CONFIG" ]; then
  jq -e . "$STABILITY_CONFIG" >/dev/null || die "图形稳定性配置无效: $STABILITY_CONFIG"
  CONFIGURED_GPU_MODE=$(jq -r '.gpu_mode // empty' "$STABILITY_CONFIG")
  if [ -n "$CONFIGURED_GPU_MODE" ]; then
    case "$CONFIGURED_GPU_MODE" in
      auto|host|software|lavapipe|swiftshader|swangle) GPU_MODE="$CONFIGURED_GPU_MODE" ;;
      *) die "图形后端无效: $CONFIGURED_GPU_MODE" ;;
    esac
  fi
  if jq -e '.disable_snapshots == true' "$STABILITY_CONFIG" >/dev/null; then
    BOOT_ARGS+=(-no-snapshot)
  fi
  if jq -e '.disable_vulkan == true' "$STABILITY_CONFIG" >/dev/null; then
    BOOT_ARGS+=(-feature -Vulkan)
  fi
  if jq -e '.disable_hardware_decoder == true' "$STABILITY_CONFIG" >/dev/null; then
    BOOT_ARGS+=(-feature -HardwareDecoder)
  fi
fi
nohup setsid "$EMULATOR" -avd "$AVD_NAME" -port "$EMU_PORT" -no-window -no-audio -no-boot-anim \
  -sysdir "$RUNTIME_SDK/$PROFILE_IMAGE" -gpu "$GPU_MODE" \
  -netdelay none -netfast -feature -WiFiPacketStream "${BOOT_ARGS[@]}" -no-metrics \
  >"$RUN_DIR/logs/emulator.stdout.log" 2>"$RUN_DIR/logs/emulator.stderr.log" \
  {AVD_LOCK_FD}>&- {ALLOC_LOCK_FD}>&- &
EMU_PID=$!

tmp_meta="$RUN_DIR/connection.json.tmp"
jq -n --arg avd "$AVD_NAME" --arg serial "$SERIAL" \
  --arg profile "$PROFILE" --argjson api "$PROFILE_API" --arg abi "$PROFILE_ABI" \
  --argjson pid "$EMU_PID" --argjson adb_port "$ADB_PORT" --argjson emu_port "$EMU_PORT" \
  --argjson scrcpy_port "$SCRCPY_PORT" --arg started_at "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
  '{avd:$avd,profile:$profile,api:$api,abi:$abi,magisk_expected:"30.7",move_certificate_expected:"1.5.8",serial:$serial,pid:$pid,adb_port:$adb_port,emu_port:$emu_port,scrcpy_port:$scrcpy_port,started_at:$started_at}' > "$tmp_meta"
mv "$tmp_meta" "$RUN_DIR/connection.json"
flock -u "$ALLOC_LOCK_FD"

echo ">> 模拟器已启动（PID $EMU_PID），等待系统 boot"
deadline=$((SECONDS + BOOT_TIMEOUT))
BOOT=""
while (( SECONDS < deadline )); do
  if ! kill -0 "$EMU_PID" 2>/dev/null; then
    tail -40 "$RUN_DIR/logs/emulator.stderr.log" >&2 || true
    die "emulator 在 boot 完成前退出"
  fi
  BOOT=$("$ADB" -P "$ADB_PORT" -s "$SERIAL" shell getprop sys.boot_completed 2>/dev/null | tr -d '\r' || true)
  [ "$BOOT" = 1 ] && break
  sleep 2
done
[ "$BOOT" = 1 ] || die "${BOOT_TIMEOUT} 秒内未完成 boot"

ACTUAL_API=$("$ADB" -P "$ADB_PORT" -s "$SERIAL" shell getprop ro.build.version.sdk 2>/dev/null | tr -d '\r')
[ "$ACTUAL_API" = "$PROFILE_API" ] || die "设备 API 不匹配：期望 $PROFILE_API，实际 ${ACTUAL_API:-unknown}"
MAGISK_VERSION=$("$ADB" -P "$ADB_PORT" -s "$SERIAL" shell magisk -v 2>/dev/null | tr -d '\r' || true)
[[ "$MAGISK_VERSION" == 30.7:* ]] || die "profile '$PROFILE' 的 Magisk 未就绪：${MAGISK_VERSION:-missing}"
"$ADB" -P "$ADB_PORT" -s "$SERIAL" shell su -c id 2>/dev/null | tr -d '\r' | grep -q 'uid=0(root)' || die "profile '$PROFILE' 的 Magisk su 不可用"
MODULE_VERSION=$("$ADB" -P "$ADB_PORT" -s "$SERIAL" shell su -c "sed -n 's/^version=v//p' /data/adb/modules/MoveCertificate/module.prop" 2>/dev/null | tr -d '\r' || true)
[ "$MODULE_VERSION" = 1.5.8 ] || die "profile '$PROFILE' 的 MoveCertificate 版本异常：${MODULE_VERSION:-missing}"

# An AVD may need the host's HTTP proxy after /data is reset. Keep this
# optional and per AVD so other devices retain their own network settings.
PROXY_CONFIG="$AVD_HOME/$AVD_NAME.avd/network-proxy.json"
if [ -f "$PROXY_CONFIG" ]; then
  PROXY_HOST_PORT=$(jq -er '.host_port' "$PROXY_CONFIG") || die "代理配置缺少 host_port: $PROXY_CONFIG"
  PROXY_DEVICE_PORT=$(jq -er '.device_port' "$PROXY_CONFIG") || die "代理配置缺少 device_port: $PROXY_CONFIG"
  valid_port "$PROXY_HOST_PORT" || die "代理配置中的 host_port 无效: $PROXY_HOST_PORT"
  valid_port "$PROXY_DEVICE_PORT" || die "代理配置中的 device_port 无效: $PROXY_DEVICE_PORT"
  port_listening "$PROXY_HOST_PORT" || echo "警告：宿主代理端口 $PROXY_HOST_PORT 当前未监听" >&2
  "$ADB" -P "$ADB_PORT" -s "$SERIAL" reverse "tcp:$PROXY_DEVICE_PORT" "tcp:$PROXY_HOST_PORT" >/dev/null || die "无法建立设备代理反向转发"
  "$ADB" -P "$ADB_PORT" -s "$SERIAL" shell settings put global http_proxy "127.0.0.1:$PROXY_DEVICE_PORT" || die "无法配置设备 HTTP 代理"
  "$ADB" -P "$ADB_PORT" -s "$SERIAL" shell settings put global global_http_proxy_exclusion_list 'localhost,127.0.0.1,::1' || die "无法配置设备代理排除列表"
  echo ">> 已恢复设备代理: 127.0.0.1:$PROXY_DEVICE_PORT → 宿主 127.0.0.1:$PROXY_HOST_PORT"
fi

tmp_meta="$RUN_DIR/connection.json.tmp"
jq --arg magisk "$MAGISK_VERSION" --arg module "$MODULE_VERSION" \
  '.magisk_version=$magisk | .move_certificate_version=$module' "$RUN_DIR/connection.json" > "$tmp_meta"
mv "$tmp_meta" "$RUN_DIR/connection.json"

if grep -Eiq 'snapshot.*(corrupt|invalid|incompatible)|snapshot.*(load|restore).*error|error.*(load|restore).*snapshot' \
    "$RUN_DIR/logs/emulator.stdout.log" "$RUN_DIR/logs/emulator.stderr.log"; then
  echo "警告：旧 snapshot 加载失败，emulator 已回退冷启动；snapshot 未被脚本删除" >&2
fi

START_SUCCEEDED=1
trap - EXIT INT TERM
echo
echo "=============================================="
echo "  设备就绪:     $SERIAL"
echo "  AVD:          $AVD_NAME"
echo "  Profile:      $PROFILE (API $PROFILE_API / $PROFILE_ABI)"
echo "  emulator PID: $EMU_PID"
echo "  adb 端口:     $ADB_PORT"
echo "  scrcpy 端口:  $SCRCPY_PORT"
echo "=============================================="
echo "本机运行: .\\start-remote-scrcpy.ps1 $AVD_NAME"
