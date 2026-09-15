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
ADB="$TOOLS_SDK/platform-tools/adb"
AVD_HOME="$WEBVIEWBENCH_DATA_ROOT/avds/instances"
STATE_ROOT="$WEBVIEWBENCH_DATA_ROOT/manual-device-state"
RUNS_ROOT="$STATE_ROOT/runs"
LOCKS_ROOT="$STATE_ROOT/locks"
DELETE=0

usage() {
  cat <<'EOF'
用法: stop_device.sh <avd-name> [--delete]

默认优雅停止模拟器并保存 Quick Boot snapshot，再清除全部运行态。
AVD 名末尾的 .avd 可省略。
--avd-home <目录> 使用指定 AVD 目录。
--delete  停止后永久删除该 AVD 的 .avd 和 .ini
EOF
}
die() { echo "错误：$*" >&2; exit 1; }
valid_name() { [[ "$1" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]]; }
normalize_name() { local name="$1"; printf '%s' "${name%.avd}"; }

[ $# -gt 0 ] || { usage >&2; exit 2; }
case "$1" in -h|--help) usage; exit 0 ;; -*) die "第一个参数必须是 AVD 名" ;; esac
AVD_NAME="$(normalize_name "$1")"; shift
valid_name "$AVD_NAME" || die "非法 AVD 名 '$AVD_NAME'"
while [ $# -gt 0 ]; do
  case "$1" in --avd-home) [ $# -ge 2 ] || die "--avd-home 缺少值"; AVD_HOME="$(realpath -e "$2")"; shift 2 ;; --delete) DELETE=1; shift ;; -h|--help) usage; exit 0 ;; *) die "未知选项 '$1'" ;; esac
done

mkdir -p "$LOCKS_ROOT" "$RUNS_ROOT"
LOCK_FILE="$LOCKS_ROOT/$AVD_NAME.lock"
exec {LOCK_FD}>"$LOCK_FILE"
flock "$LOCK_FD"

RUN_DIR="$RUNS_ROOT/$AVD_NAME"
META="$RUN_DIR/connection.json"
PID=""; ADB_PORT=""; EMU_PORT=""; SCRCPY_PORT=""; SERIAL=""
if [ -f "$META" ]; then
  PID=$(jq -r '.pid // empty' "$META")
  ADB_PORT=$(jq -r '.adb_port // empty' "$META")
  EMU_PORT=$(jq -r '.emu_port // empty' "$META")
  SCRCPY_PORT=$(jq -r '.scrcpy_port // empty' "$META")
  SERIAL=$(jq -r '.serial // empty' "$META")
fi

pid_matches() {
  local pid="$1" cmd exe
  [[ "$pid" =~ ^[0-9]+$ ]] || return 1
  [ -r "/proc/$pid/cmdline" ] || return 1
  cmd=$(tr '\0' ' ' < "/proc/$pid/cmdline")
  exe=$(readlink -f "/proc/$pid/exe" 2>/dev/null || true)
  [[ "$cmd" == *"-avd $AVD_NAME "* ]] || return 1
  [[ "$exe" == "$TOOLS_SDK/emulator/"* ]]
}

if [ -n "$ADB_PORT" ] && [[ "$ADB_PORT" =~ ^[0-9]+$ ]]; then
  [ -n "$SCRCPY_PORT" ] && "$ADB" -P "$ADB_PORT" -s "$SERIAL" forward --remove "tcp:$SCRCPY_PORT" >/dev/null 2>&1 || true
  "$ADB" -P "$ADB_PORT" -s "$SERIAL" emu kill >/dev/null 2>&1 || true
fi

if [ -n "$PID" ] && kill -0 "$PID" 2>/dev/null; then
  pid_matches "$PID" || die "PID $PID 仍存活但身份不匹配，拒绝终止；运行元数据已保留"
  # The PID is authenticated once by pid + SDK executable path + exact AVD name.
  # During shutdown /proc fields may become transiently unreadable, so subsequent
  # waits use process liveness rather than re-authenticating on every iteration.
  echo ">> 正在优雅关闭并保存 Quick Boot snapshot（最多等待 60 秒）"
  for _ in $(seq 1 240); do kill -0 "$PID" 2>/dev/null || break; sleep 0.25; done
  if kill -0 "$PID" 2>/dev/null; then kill "$PID" 2>/dev/null || true; fi
  for _ in $(seq 1 20); do kill -0 "$PID" 2>/dev/null || break; sleep 0.25; done
  if kill -0 "$PID" 2>/dev/null; then kill -9 "$PID" 2>/dev/null || true; fi
  for _ in $(seq 1 20); do kill -0 "$PID" 2>/dev/null || break; sleep 0.25; done
  kill -0 "$PID" 2>/dev/null && die "无法终止 emulator PID $PID；运行元数据已保留"
fi

if [ -n "$ADB_PORT" ] && [[ "$ADB_PORT" =~ ^[0-9]+$ ]]; then
  "$ADB" -P "$ADB_PORT" kill-server >/dev/null 2>&1 || true
fi

for port in "$ADB_PORT" "$EMU_PORT" "${EMU_PORT:+$((EMU_PORT + 1))}" "$SCRCPY_PORT"; do
  [ -n "$port" ] || continue
  for _ in $(seq 1 20); do
    ss -H -ltn "sport = :$port" 2>/dev/null | grep -q . || break
    sleep 0.25
  done
  if ss -H -ltn "sport = :$port" 2>/dev/null | grep -q .; then
    die "端口 $port 仍被进程监听；运行元数据已保留，请人工检查"
  fi
done

rm -rf -- "$RUN_DIR"
if [ "$DELETE" = 1 ]; then
  rm -rf -- "$AVD_HOME/$AVD_NAME.avd"
  rm -f -- "$AVD_HOME/$AVD_NAME.ini"
  echo ">> 已停止并永久删除 AVD '$AVD_NAME'"
else
  echo ">> 已停止 AVD '$AVD_NAME'；持久数据已保留"
fi
flock -u "$LOCK_FD"
exec {LOCK_FD}>&-
rm -f -- "$LOCK_FILE"
