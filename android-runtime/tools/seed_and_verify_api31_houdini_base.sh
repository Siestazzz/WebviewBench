#!/usr/bin/env bash
set -Eeuo pipefail

RUNTIME_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TOOLS_SDK="${ANDROID_TOOLS_SDK:-/home/d3008/phy/workspace/languages/Android/Sdk}"
EMULATOR="$TOOLS_SDK/emulator/emulator"
ADB="$TOOLS_SDK/platform-tools/adb"
WORK_ROOT="${WVB_ANDROID_IMAGE_WORK_ROOT:-/HDD/d3008/webviewbench-android12-houdini}"
STAGING_BASE=""
MAGISK_APK=""
ROOTAVD_DIR=""
ADB_PORT=15401
EMU_PORT=5560
BOOT_TIMEOUT=480
PUBLISH=0

usage() {
  cat <<'EOF'
Usage: seed_and_verify_api31_houdini_base.sh [options]
  --staging-base DIR  Output from build_api31_houdini_base.sh
  --magisk APK        Official Magisk v26.4 APK
  --rootavd DIR       rootAVD checkout pinned to commit 613caa44
  --publish           Back up and atomically replace the fixed runtime base after all tests pass
  --work-root DIR
  --adb-port PORT      default 15401
  --emu-port PORT      default 5560
EOF
}
die() { echo "error: $*" >&2; exit 1; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --staging-base) STAGING_BASE=$(readlink -f "$2"); shift 2 ;;
    --magisk) MAGISK_APK=$(readlink -f "$2"); shift 2 ;;
    --rootavd) ROOTAVD_DIR=$(readlink -f "$2"); shift 2 ;;
    --work-root) WORK_ROOT=$(readlink -m "$2"); shift 2 ;;
    --adb-port) ADB_PORT="$2"; shift 2 ;;
    --emu-port) EMU_PORT="$2"; shift 2 ;;
    --publish) PUBLISH=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "unknown option: $1" ;;
  esac
done
[[ -d "$STAGING_BASE" ]] || die "missing --staging-base"
[[ ! -e "$STAGING_BASE/ramdisk.img.backup" ]] || die "staging base is already Magisk-patched; rebuild it offline before another seed/publish run"
[[ -f "$MAGISK_APK" ]] || die "missing --magisk"
[[ -x "$ROOTAVD_DIR/rootAVD.sh" ]] || die "missing rootAVD.sh"
[[ -x "$EMULATOR" && -x "$ADB" ]] || die "Android emulator/adb not found"
(( EMU_PORT % 2 == 0 )) || die "--emu-port must be even"

STAGE_HOME="$WORK_ROOT/staging-avd-home"
STAGE_USER_HOME="$WORK_ROOT/staging-user-home"
RUN_DIR="$WORK_ROOT/run"
AVD_NAME=webviewbench_api31_houdini_staging
AVD_DIR="$STAGE_HOME/$AVD_NAME.avd"
SERIAL="emulator-$EMU_PORT"
MODULE_ZIP="$WORK_ROOT/build/webviewbench-houdini.zip"
METADATA_ROOT="/home/d3008/phy/workspace/WebViewGPT/files/metadata"
MAOYAN_APK="$METADATA_ROOT/Real World/maoyan-1/apk/猫眼_webview_sample.apk"
PAPER_APK="$METADATA_ROOT/Real World/CNVD-2026-15498/apk/vuln/澎湃新闻_11.1.6_vuln.apk"
PAYRANGE_APK="$METADATA_ROOT/Base/CVE-2026-13462/apk/payrange-7.0.7.apk"
for apk in "$MAOYAN_APK" "$PAPER_APK" "$PAYRANGE_APK"; do
  [[ -f "$apk" ]] || die "missing metadata test APK: $apk"
done
[[ -f "$MODULE_ZIP" ]] || die "missing assembled Houdini module"

rm -rf "$STAGE_HOME" "$STAGE_USER_HOME" "$RUN_DIR"
mkdir -p "$STAGE_HOME" "$STAGE_USER_HOME" "$RUN_DIR"
cp -a --reflink=auto "$STAGING_BASE" "$AVD_DIR"
cat > "$STAGE_HOME/$AVD_NAME.ini" <<EOF
avd.ini.encoding=UTF-8
path=$AVD_DIR
path.rel=$AVD_NAME.avd
target=android-31
EOF
sed -i -E \
  -e "s|^avd\.id *=.*|avd.id = $AVD_NAME|" \
  -e "s|^avd\.name *=.*|avd.name = $AVD_NAME|" \
  "$AVD_DIR/config.ini"

EMU_PID=""
cleanup() {
  set +e
  if [[ -n "$EMU_PID" ]] && kill -0 "$EMU_PID" 2>/dev/null; then
    "$ADB" -P "$ADB_PORT" -s "$SERIAL" emu kill >/dev/null 2>&1
    for _ in $(seq 1 80); do kill -0 "$EMU_PID" 2>/dev/null || break; sleep .25; done
    kill "$EMU_PID" >/dev/null 2>&1
  fi
  "$ADB" -P "$ADB_PORT" kill-server >/dev/null 2>&1
}
trap cleanup EXIT INT TERM

start_emulator() {
  local cold="${1:-1}"
  export ANDROID_AVD_HOME="$STAGE_HOME"
  export ANDROID_USER_HOME="$STAGE_USER_HOME"
  export ANDROID_SDK_ROOT="$RUNTIME_ROOT/sdk"
  export ANDROID_HOME="$RUNTIME_ROOT/sdk"
  export ANDROID_ADB_SERVER_PORT="$ADB_PORT"
  "$ADB" -P "$ADB_PORT" start-server >/dev/null
  local args=(-avd "$AVD_NAME" -port "$EMU_PORT" -no-window -no-audio -no-boot-anim -no-metrics -show-kernel -gpu swiftshader_indirect)
  [[ "$cold" == 1 ]] && args+=(-no-snapshot-load)
  nohup "$EMULATOR" "${args[@]}" >"$RUN_DIR/emulator.stdout.log" 2>"$RUN_DIR/emulator.stderr.log" &
  EMU_PID=$!
  local deadline=$((SECONDS + BOOT_TIMEOUT)) boot=""
  while (( SECONDS < deadline )); do
    kill -0 "$EMU_PID" 2>/dev/null || { tail -100 "$RUN_DIR/emulator.stderr.log" >&2; die "emulator exited before boot"; }
    boot=$("$ADB" -P "$ADB_PORT" -s "$SERIAL" shell getprop sys.boot_completed 2>/dev/null | tr -d '\r') || true
    [[ "$boot" == 1 ]] && return 0
    sleep 2
  done
  die "emulator boot timeout"
}

stop_emulator() {
  "$ADB" -P "$ADB_PORT" -s "$SERIAL" emu kill >/dev/null 2>&1 || true
  for _ in $(seq 1 240); do kill -0 "$EMU_PID" 2>/dev/null || break; sleep .25; done
  kill -0 "$EMU_PID" 2>/dev/null && die "emulator did not stop cleanly"
  EMU_PID=""
}

echo ">> First boot and image-path verification"
start_emulator 1
"$ADB" -P "$ADB_PORT" -s "$SERIAL" shell getprop ro.build.version.sdk | grep -qx 31 || die "not API 31"
grep -Fq "disk.systemPartition.initPath = $TOOLS_SDK/system-images/android-31/google_apis/x86_64//system.img" "$AVD_DIR/hardware-qemu.ini" || die "emulator did not use the official SDK system.img"
grep -Fq "disk.vendorPartition.initPath = $TOOLS_SDK/system-images/android-31/google_apis/x86_64//vendor.img" "$AVD_DIR/hardware-qemu.ini" || die "emulator did not use the official SDK vendor.img"
grep -q "disk.ramdisk.path = $AVD_DIR/ramdisk.img" "$AVD_DIR/hardware-qemu.ini" || die "emulator did not use the AVD-local ramdisk.img"
cmp -s "$TOOLS_SDK/system-images/android-31/google_apis/x86_64/system.img" "$RUNTIME_ROOT/sdk/system-images/android-31/google_apis/x86_64/system.img" || die "tool SDK and runtime SDK system.img differ"
cmp -s "$TOOLS_SDK/system-images/android-31/google_apis/x86_64/vendor.img" "$RUNTIME_ROOT/sdk/system-images/android-31/google_apis/x86_64/vendor.img" || die "tool SDK and runtime SDK vendor.img differ"

echo ">> Installing persistent Magisk v26.4 through rootAVD"
cp "$MAGISK_APK" "$ROOTAVD_DIR/Apps/Magisk.apk"
ROOTAVD_SDK="$WORK_ROOT/rootavd-sdk"
rm -rf "$ROOTAVD_SDK"
mkdir -p "$ROOTAVD_SDK/system-images"
ln -s "$TOOLS_SDK/platform-tools" "$ROOTAVD_SDK/platform-tools"
ln -s "$AVD_DIR" "$ROOTAVD_SDK/system-images/webviewbench_api31_houdini"
RAMDISK_BEFORE=$(sha256sum "$AVD_DIR/ramdisk.img" | awk '{print $1}')
(cd "$ROOTAVD_DIR" && ANDROID_HOME="$ROOTAVD_SDK" ANDROID_AVD_HOME="$STAGE_HOME" \
  ANDROID_ADB_SERVER_PORT="$ADB_PORT" ANDROID_SERIAL="$SERIAL" \
  ./rootAVD.sh system-images/webviewbench_api31_houdini/ramdisk.img)
[[ -f "$AVD_DIR/ramdisk.img.backup" ]] || die "rootAVD did not create a ramdisk backup"
RAMDISK_AFTER=$(sha256sum "$AVD_DIR/ramdisk.img" | awk '{print $1}')
[[ "$RAMDISK_AFTER" != "$RAMDISK_BEFORE" ]] || die "rootAVD did not patch ramdisk.img"
stop_emulator

echo ">> First patched boot and Magisk runtime initialization"
start_emulator 1
"$ADB" -P "$ADB_PORT" -s "$SERIAL" install -r "$MAGISK_APK" >/dev/null
"$ADB" -P "$ADB_PORT" -s "$SERIAL" shell pm path com.topjohnwu.magisk | grep -q package: || die "Magisk App is not installed"
"$ADB" -P "$ADB_PORT" -s "$SERIAL" push "$MAGISK_APK" /data/local/tmp/Magisk-v26.4.apk >/dev/null
"$ADB" -P "$ADB_PORT" -s "$SERIAL" root >/dev/null
"$ADB" -P "$ADB_PORT" -s "$SERIAL" wait-for-device
"$ADB" -P "$ADB_PORT" -s "$SERIAL" shell 'set -e
  rm -rf /data/local/tmp/magisk-runtime
  mkdir -p /data/local/tmp/magisk-runtime /data/adb/magisk
  unzip -oq /data/local/tmp/Magisk-v26.4.apk "lib/x86/*" "lib/x86_64/*" "assets/*" -d /data/local/tmp/magisk-runtime
  cp /data/local/tmp/magisk-runtime/lib/x86/libmagisk32.so /data/adb/magisk/magisk32
  cp /data/local/tmp/magisk-runtime/lib/x86_64/libmagisk64.so /data/adb/magisk/magisk64
  cp /data/local/tmp/magisk-runtime/lib/x86_64/libmagiskboot.so /data/adb/magisk/magiskboot
  cp /data/local/tmp/magisk-runtime/lib/x86_64/libmagiskinit.so /data/adb/magisk/magiskinit
  cp /data/local/tmp/magisk-runtime/lib/x86_64/libmagiskpolicy.so /data/adb/magisk/magiskpolicy
  cp /data/local/tmp/magisk-runtime/lib/x86_64/libbusybox.so /data/adb/magisk/busybox
  cp -R /data/local/tmp/magisk-runtime/assets/. /data/adb/magisk/
  chmod -R 0755 /data/adb/magisk
  magisk --restorecon
  magisk --sqlite "INSERT OR REPLACE INTO policies (uid,policy,until,logging,notification) VALUES(2000,2,0,1,0);"' >/dev/null
"$ADB" -P "$ADB_PORT" -s "$SERIAL" unroot >/dev/null
"$ADB" -P "$ADB_PORT" -s "$SERIAL" wait-for-device
stop_emulator

echo ">> Second patched boot and Houdini module installation"
start_emulator 1
"$ADB" -P "$ADB_PORT" -s "$SERIAL" push "$MODULE_ZIP" /data/local/tmp/webviewbench-houdini.zip >/dev/null
"$ADB" -P "$ADB_PORT" -s "$SERIAL" shell 'set -e
  magisk -v | grep -q "^26.4:"
  test "$(stat -c %s /data/local/tmp/webviewbench-houdini.zip)" -gt 1000000
  su -c "rm -rf /data/adb/modules/webviewbench_houdini"
  su -c "mkdir -p /data/adb/modules/webviewbench_houdini"
  su -c "unzip -oq /data/local/tmp/webviewbench-houdini.zip -d /data/adb/modules/webviewbench_houdini"
  su -c "chown -R 0:0 /data/adb/modules/webviewbench_houdini"
  su -c "find /data/adb/modules/webviewbench_houdini -type d -exec chmod 0755 {} +"
  su -c "find /data/adb/modules/webviewbench_houdini -type f -exec chmod 0644 {} +"
  su -c "chmod 0755 /data/adb/modules/webviewbench_houdini/post-fs-data.sh /data/adb/modules/webviewbench_houdini/customize.sh /data/adb/modules/webviewbench_houdini/system/bin/houdini64"
  su -c "find /data/adb/modules/webviewbench_houdini/system/bin/arm64 -type f -exec chmod 0755 {} +"
  su -c "restorecon -RF /data/adb/modules/webviewbench_houdini"
  su -c "chcon -R u:object_r:system_file:s0 /data/adb/modules/webviewbench_houdini/system"
  su -c "test -s /data/adb/modules/webviewbench_houdini/system/bin/houdini64"
  su -c "magisk --sqlite \"INSERT OR REPLACE INTO policies (uid,policy,until,logging,notification) VALUES(2000,2,0,1,0);\""
  su -c sync' >/dev/null
sleep 5
"$ADB" -P "$ADB_PORT" -s "$SERIAL" shell su -c sync >/dev/null
stop_emulator

verify_runtime() {
  local adb=("$ADB" -P "$ADB_PORT" -s "$SERIAL")
  [[ "$("${adb[@]}" shell getprop ro.zygote | tr -d '\r')" == zygote64 ]] || die "64-bit zygote property missing"
  [[ "$("${adb[@]}" shell getprop ro.dalvik.vm.native.bridge | tr -d '\r')" == libhoudini.so ]] || die "Houdini64 native bridge is inactive"
  local abilist abilist32 abi
  abilist=$("${adb[@]}" shell getprop ro.product.cpu.abilist | tr -d "\r")
  abilist32=$("${adb[@]}" shell getprop ro.product.cpu.abilist32 | tr -d "\r")
  for abi in x86_64 arm64-v8a; do
    [[ ",$abilist," == *",$abi,"* ]] || die "ABI list is missing $abi: $abilist"
  done
  [[ -z "$abilist32" ]] || die "unexpected 32-bit ABI list: $abilist32"
  "${adb[@]}" shell ps -A | grep -q zygote64 || die "zygote64 is not running"
  "${adb[@]}" shell su -c id | tr -d '\r' | grep -q 'uid=0(root)' || die "Magisk su failed"
  "${adb[@]}" shell pm path com.topjohnwu.magisk | grep -q package: || die "Magisk App did not persist"
  "${adb[@]}" shell su -c test -f /data/adb/modules/webviewbench_houdini/module.prop || die "Houdini Magisk module did not persist"
  "${adb[@]}" shell su -c test -x /system/bin/houdini64 || die "Magisk did not overlay houdini64"
  "${adb[@]}" shell su -c test -f /system/lib64/libhoudini.so || die "Magisk did not overlay libhoudini.so"
  [[ "$("${adb[@]}" shell getenforce | tr -d '\r')" == Enforcing ]] || die "SELinux is not enforcing"
  "${adb[@]}" shell dumpsys webviewupdate | grep -q 'Current WebView package' || die "stock WebView provider is unavailable"
}

verify_arm64_app() {
  local adb=("$ADB" -P "$ADB_PORT" -s "$SERIAL")
  local label=$1 apk=$2 package=$3 activity=$4 pid="" maps="" logs=""
  "${adb[@]}" uninstall "$package" >/dev/null 2>&1 || true
  "${adb[@]}" install --no-incremental -r "$apk" </dev/null >/dev/null
  "${adb[@]}" shell dumpsys package "$package" | grep -q 'primaryCpuAbi=arm64-v8a' || die "$label was not assigned arm64-v8a"
  "${adb[@]}" logcat -c
  "${adb[@]}" shell am start -W -n "$package/$activity" >/dev/null || die "$label activity failed to start"
  for _ in $(seq 1 20); do
    pid=$("${adb[@]}" shell pidof "$package" 2>/dev/null | tr -d '\r' | awk '{print $1}')
    [[ -n "$pid" ]] && break
    sleep 1
  done
  [[ -n "$pid" ]] || die "$label process did not remain alive"
  maps=$("${adb[@]}" shell su -c "cat /proc/$pid/maps" | tr -d '\r')
  [[ "$maps" == *libhoudini.so* ]] || die "$label process did not load libhoudini.so"
  logs=$("${adb[@]}" logcat -d | tr -d '\r')
  grep -Eq "houdini.*\\[$pid\\].*Initialize library.*successfully" <<<"$logs" || die "$label did not initialize Houdini64 in its ARM64 process"
  if grep -Eiq 'UnsatisfiedLinkError|unsupported e_machine|EM_AARCH64.*EM_X86_64|Native bridge.*(fail|error)|Fatal signal' <<<"$logs"; then
    printf '%s\n' "$logs" | grep -Ei 'UnsatisfiedLinkError|unsupported e_machine|EM_AARCH64.*EM_X86_64|Native bridge.*(fail|error)|Fatal signal' >&2 || true
    die "$label produced a native-loader or fatal-signal error"
  fi
  echo "   $label: arm64-v8a via Houdini64 (pid $pid)"
  "${adb[@]}" shell am force-stop "$package"
}

verify_x86_control() {
  local adb=("$ADB" -P "$ADB_PORT" -s "$SERIAL") package=com.payrange.payrange
  "${adb[@]}" uninstall "$package" >/dev/null 2>&1 || true
  "${adb[@]}" install --no-incremental -r "$PAYRANGE_APK" </dev/null >/dev/null
  "${adb[@]}" shell dumpsys package "$package" | grep -q 'primaryCpuAbi=x86_64' || die "PayRange control was not assigned x86_64"
}

# Match start_device.sh: force a cold load explicitly for the first run while
# keeping Quick Boot enabled so the clean shutdown writes default_boot.
sed -i -E \
  -e 's|^fastboot\.forceColdBoot *=.*|fastboot.forceColdBoot = no|' \
  -e 's|^fastboot\.forceFastBoot *=.*|fastboot.forceFastBoot = yes|' \
  "$AVD_DIR/config.ini"
echo ">> Cold-boot verification"
start_emulator 1
verify_runtime
verify_x86_control
verify_arm64_app Maoyan "$MAOYAN_APK" com.sankuai.movie com.sankuai.movie.welcome.Welcome
verify_arm64_app Paper "$PAPER_APK" com.wondertek.paper cn.thepaper.paper.ui.splash.welcome.LaunchActivity
"$ADB" -P "$ADB_PORT" -s "$SERIAL" uninstall com.sankuai.movie >/dev/null
"$ADB" -P "$ADB_PORT" -s "$SERIAL" uninstall com.wondertek.paper >/dev/null
"$ADB" -P "$ADB_PORT" -s "$SERIAL" uninstall com.payrange.payrange >/dev/null
"$ADB" -P "$ADB_PORT" -s "$SERIAL" shell su -c sync >/dev/null
sleep 3
stop_emulator
echo ">> Quick-Boot verification"
start_emulator 0
grep -q "Successfully loaded snapshot 'default_boot'" "$RUN_DIR/emulator.stdout.log" || die "Quick Boot did not load default_boot"
verify_runtime
verify_arm64_app Maoyan "$MAOYAN_APK" com.sankuai.movie com.sankuai.movie.welcome.Welcome
verify_arm64_app Paper "$PAPER_APK" com.wondertek.paper cn.thepaper.paper.ui.splash.welcome.LaunchActivity
"$ADB" -P "$ADB_PORT" -s "$SERIAL" uninstall com.sankuai.movie >/dev/null
"$ADB" -P "$ADB_PORT" -s "$SERIAL" uninstall com.wondertek.paper >/dev/null
"$ADB" -P "$ADB_PORT" -s "$SERIAL" shell su -c sync >/dev/null
sleep 3
stop_emulator

echo ">> Sanitizing verified base"
rm -rf "$AVD_DIR/snapshots" "$AVD_DIR/hardware-qemu.ini" "$AVD_DIR"/*.lock "$AVD_DIR/multiinstance.lock" \
  "$AVD_DIR/data" "$AVD_DIR/tmpAdbCmds" "$AVD_DIR/modem_simulator"
rm -f "$AVD_DIR/bootcompleted.ini" "$AVD_DIR/emu-launch-params.txt" "$AVD_DIR/emulator-user.ini" \
  "$AVD_DIR/initrd" "$AVD_DIR/read-snapshot.txt" "$AVD_DIR/snapshot.trace" "$AVD_DIR/ramdisk.img.backup"
sed -i -E \
  -e 's|^avd\.id *=.*|avd.id = <build>|' \
  -e 's|^avd\.name *=.*|avd.name = <build>|' \
  -e 's|^fastboot\.forceColdBoot *=.*|fastboot.forceColdBoot = yes|' \
  -e 's|^fastboot\.forceFastBoot *=.*|fastboot.forceFastBoot = no|' \
  "$AVD_DIR/config.ini"
rm -rf "$STAGING_BASE"
cp -a --reflink=auto "$AVD_DIR" "$STAGING_BASE"

SOURCE_LOCK="$WORK_ROOT/output/sources.lock.json"
[[ -f "$SOURCE_LOCK" ]] || die "missing source lock: $SOURCE_LOCK"
LOCK_TMP="$SOURCE_LOCK.tmp"
jq \
  --arg ramdisk_sha "$(sha256sum "$STAGING_BASE/ramdisk.img" | awk '{print $1}')" \
  --arg userdata_sha "$(sha256sum "$STAGING_BASE/userdata-qemu.img" | awk '{print $1}')" \
  --arg userdata_qcow_sha "$(sha256sum "$STAGING_BASE/userdata-qemu.img.qcow2" | awk '{print $1}')" \
  --arg config_sha "$(sha256sum "$STAGING_BASE/config.ini" | awk '{print $1}')" \
  '.outputs += {patched_ramdisk_sha256:$ramdisk_sha,seeded_userdata_sha256:$userdata_sha,seeded_userdata_qcow2_sha256:$userdata_qcow_sha,base_config_sha256:$config_sha}' \
  "$SOURCE_LOCK" > "$LOCK_TMP"
mv "$LOCK_TMP" "$SOURCE_LOCK"

if [[ "$PUBLISH" == 1 ]]; then
  PUBLISHED="$RUNTIME_ROOT/avds/base/webviewbench_api31_base.avd"
  BACKUP="$RUNTIME_ROOT/avds/base/webviewbench_api31_base.stock.avd"
  PREVIOUS=""
  if [[ ! -e "$BACKUP" ]]; then
    mv "$PUBLISHED" "$BACKUP"
  else
    [[ -d "$BACKUP" ]] || die "stock base backup is not a directory: $BACKUP"
    PREVIOUS="$WORK_ROOT/output/webviewbench_api31_base.previous.$(date -u +%Y%m%dT%H%M%SZ).avd"
    mv "$PUBLISHED" "$PREVIOUS"
  fi
  if ! mv "$STAGING_BASE" "$PUBLISHED"; then
    if [[ -n "$PREVIOUS" ]]; then mv "$PREVIOUS" "$PUBLISHED"; else mv "$BACKUP" "$PUBLISHED"; fi
    die "publish failed; previous base restored"
  fi
  echo "Published: $PUBLISHED"
  echo "Stock backup: $BACKUP"
  [[ -z "$PREVIOUS" ]] || echo "Previous custom base archived: $PREVIOUS"
else
  echo "All staging checks passed. Rebuild a clean offline staging base, then run once with --publish to promote it."
fi
