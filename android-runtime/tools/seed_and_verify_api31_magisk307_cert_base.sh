#!/usr/bin/env bash
set -Eeuo pipefail

RUNTIME_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TOOLS_SDK="${ANDROID_TOOLS_SDK:-/home/d3008/phy/workspace/languages/Android/Sdk}"
API=31
ABI=x86_64
PROFILE=api31-default
EMULATOR="$TOOLS_SDK/emulator/emulator"
ADB="$TOOLS_SDK/platform-tools/adb"
WORK_ROOT="${WVB_ANDROID_CERT_WORK_ROOT:-/HDD/d3008/webviewbench-api31-magisk307-cert}"
STAGING_BASE="$WORK_ROOT/output/webviewbench_api31_base.avd"
MAGISK_APK="$WORK_ROOT/downloads/Magisk-v30.7.apk"
MODULE_ZIP="$WORK_ROOT/downloads/MoveCertificate-v1.5.8.zip"
ROOTAVD_DIR="/HDD/d3008/webviewbench-android12-houdini/src/rootAVD"
ADB_PORT=15401
EMU_PORT=5560
BOOT_TIMEOUT=480
PUBLISH=0
PUBLISHED_BASE=""
SOURCE_LOCK=""

die() { echo "error: $*" >&2; exit 1; }
while [[ $# -gt 0 ]]; do
  case "$1" in
    --api) API="$2"; shift 2 ;;
    --abi) ABI="$2"; shift 2 ;;
    --profile) PROFILE="$2"; shift 2 ;;
    --staging-base) STAGING_BASE=$(readlink -f "$2"); shift 2 ;;
    --magisk) MAGISK_APK=$(readlink -f "$2"); shift 2 ;;
    --module) MODULE_ZIP=$(readlink -f "$2"); shift 2 ;;
    --rootavd) ROOTAVD_DIR=$(readlink -f "$2"); shift 2 ;;
    --work-root) WORK_ROOT=$(readlink -m "$2"); shift 2 ;;
    --adb-port) ADB_PORT="$2"; shift 2 ;;
    --emu-port) EMU_PORT="$2"; shift 2 ;;
    --published-base) PUBLISHED_BASE=$(readlink -m "$2"); shift 2 ;;
    --source-lock) SOURCE_LOCK=$(readlink -m "$2"); shift 2 ;;
    --publish) PUBLISH=1; shift ;;
    -h|--help)
      echo "Usage: $0 [--api N] [--abi ABI] [--profile NAME] [--staging-base DIR] [--magisk APK] [--module ZIP] [--rootavd DIR] [--published-base DIR] [--source-lock FILE] [--publish]"
      exit 0
      ;;
    *) die "unknown option: $1" ;;
  esac
done

[[ "$API" =~ ^[0-9]+$ ]] || die "invalid API: $API"
if [[ "$API" == 28 || "$API" == 29 ]]; then
  [[ "$ABI" == x86 ]] || die "API $API legacy seeding requires x86, got: $ABI"
else
  [[ "$ABI" == x86_64 ]] || die "current Magisk 30.7 seeding path requires x86_64, got: $ABI"
fi
if [[ -z "$PUBLISHED_BASE" ]]; then
  if [[ "$API" == 31 && "$PROFILE" == api31-default ]]; then
    PUBLISHED_BASE="$RUNTIME_ROOT/avds/base/webviewbench_api31_base.avd"
  else
    PUBLISHED_BASE="$RUNTIME_ROOT/avds/base/webviewbench_api${API}_${PROFILE#api${API}-}_base.avd"
  fi
fi

[[ -d "$STAGING_BASE" ]] || die "missing staging base: $STAGING_BASE"
[[ ! -e "$STAGING_BASE/ramdisk.img.backup" ]] || die "staging base is already patched; rebuild first"
[[ -f "$MAGISK_APK" && -f "$MODULE_ZIP" ]] || die "missing Magisk APK or module ZIP"
[[ -x "$ROOTAVD_DIR/rootAVD.sh" && -x "$EMULATOR" && -x "$ADB" ]] || die "missing rootAVD/emulator/adb"
(( EMU_PORT % 2 == 0 )) || die "--emu-port must be even"

STAGE_HOME="$WORK_ROOT/staging-avd-home"
STAGE_USER_HOME="$WORK_ROOT/staging-user-home"
RUN_DIR="$WORK_ROOT/run"
AVD_NAME="webviewbench_api${API}_${PROFILE#api${API}-}_magisk307_staging"
AVD_DIR="$STAGE_HOME/$AVD_NAME.avd"
SERIAL="emulator-$EMU_PORT"
[[ -n "$SOURCE_LOCK" ]] || SOURCE_LOCK="$WORK_ROOT/output/sources.lock.json"
CERT_DIR="$WORK_ROOT/test-certificate"
CERT_PEM="$CERT_DIR/ca.pem"
CERT_DER="$CERT_DIR/ca.der"

rm -rf "$STAGE_HOME" "$STAGE_USER_HOME" "$RUN_DIR" "$CERT_DIR"
mkdir -p "$STAGE_HOME" "$STAGE_USER_HOME" "$RUN_DIR" "$CERT_DIR"
cp -a --reflink=auto "$STAGING_BASE" "$AVD_DIR"
cat > "$STAGE_HOME/$AVD_NAME.ini" <<EOF
avd.ini.encoding=UTF-8
path=$AVD_DIR
path.rel=$AVD_NAME.avd
target=android-$API
EOF
sed -i -E -e "s|^avd\.id *=.*|avd.id = $AVD_NAME|" -e "s|^avd\.name *=.*|avd.name = $AVD_NAME|" "$AVD_DIR/config.ini"

EMU_PID=""
cleanup() {
  set +e
  if [[ -n "$EMU_PID" ]] && kill -0 "$EMU_PID" 2>/dev/null; then
    "$ADB" -P "$ADB_PORT" -s "$SERIAL" emu kill >/dev/null 2>&1
    for _ in $(seq 1 80); do kill -0 "$EMU_PID" 2>/dev/null || break; sleep .25; done
    kill "$EMU_PID" >/dev/null 2>&1 || true
  fi
  "$ADB" -P "$ADB_PORT" kill-server >/dev/null 2>&1 || true
  rm -f "$CERT_DIR/ca.key"
}
trap cleanup EXIT INT TERM

start_emulator() {
  local cold="${1:-1}" boot="" deadline
  export ANDROID_AVD_HOME="$STAGE_HOME" ANDROID_USER_HOME="$STAGE_USER_HOME"
  export ANDROID_SDK_ROOT="$RUNTIME_ROOT/sdk" ANDROID_HOME="$RUNTIME_ROOT/sdk" ANDROID_ADB_SERVER_PORT="$ADB_PORT"
  "$ADB" -P "$ADB_PORT" start-server >/dev/null
  local args=(-avd "$AVD_NAME" -port "$EMU_PORT" -sysdir "$RUNTIME_ROOT/sdk/system-images/android-$API/google_apis/$ABI" -no-window -no-audio -no-boot-anim -no-metrics -gpu swiftshader_indirect)
  [[ "$cold" == 1 ]] && args+=(-no-snapshot-load)
  nohup "$EMULATOR" "${args[@]}" >"$RUN_DIR/emulator.stdout.log" 2>"$RUN_DIR/emulator.stderr.log" &
  EMU_PID=$!
  deadline=$((SECONDS + BOOT_TIMEOUT))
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

verify_root() {
  local version
  version=$("$ADB" -P "$ADB_PORT" -s "$SERIAL" shell magisk -v | tr -d '\r')
  [[ "$version" == 30.7:* ]] || die "unexpected Magisk version: $version"
  "$ADB" -P "$ADB_PORT" -s "$SERIAL" shell su -c id | tr -d '\r' | grep -q 'uid=0(root)' || die "Magisk su failed"
  "$ADB" -P "$ADB_PORT" -s "$SERIAL" shell su -c test -f /data/adb/modules/MoveCertificate/module.prop || die "MoveCertificate module missing"
  "$ADB" -P "$ADB_PORT" -s "$SERIAL" shell su -c grep -qx version=v1.5.8 /data/adb/modules/MoveCertificate/module.prop || die "wrong MoveCertificate version"
  [[ "$("$ADB" -P "$ADB_PORT" -s "$SERIAL" shell getenforce | tr -d '\r')" == Enforcing ]] || die "SELinux is not enforcing"
}

echo ">> Stock boot and image-path verification"
start_emulator 1
"$ADB" -P "$ADB_PORT" -s "$SERIAL" shell getprop ro.build.version.sdk | grep -qx "$API" || die "not API $API"
SYSTEM_PATH=$(awk -F ' = ' '$1 == "disk.systemPartition.initPath" {print $2}' "$AVD_DIR/hardware-qemu.ini")
VENDOR_PATH=$(awk -F ' = ' '$1 == "disk.vendorPartition.initPath" {print $2}' "$AVD_DIR/hardware-qemu.ini")
[[ "$(readlink -m "$SYSTEM_PATH")" == "$RUNTIME_ROOT/sdk/system-images/android-$API/google_apis/$ABI/system.img" ]] || die "not using official system.img: $SYSTEM_PATH"
[[ "$(readlink -m "$VENDOR_PATH")" == "$RUNTIME_ROOT/sdk/system-images/android-$API/google_apis/$ABI/vendor.img" ]] || die "not using official vendor.img: $VENDOR_PATH"
grep -q "disk.ramdisk.path = $AVD_DIR/ramdisk.img" "$AVD_DIR/hardware-qemu.ini" || die "not using AVD-local ramdisk"

echo ">> Patching local ramdisk with rootAVD and Magisk v30.7"
cp "$MAGISK_APK" "$ROOTAVD_DIR/Magisk.zip"
cp "$MAGISK_APK" "$ROOTAVD_DIR/Apps/Magisk.apk"
ROOTAVD_SDK="$WORK_ROOT/rootavd-sdk"
rm -rf "$ROOTAVD_SDK"
mkdir -p "$ROOTAVD_SDK/system-images"
ln -s "$TOOLS_SDK/platform-tools" "$ROOTAVD_SDK/platform-tools"
ln -s "$AVD_DIR" "$ROOTAVD_SDK/system-images/webviewbench_api${API}_magisk307"
RAMDISK_BEFORE=$(sha256sum "$AVD_DIR/ramdisk.img" | awk '{print $1}')
(cd "$ROOTAVD_DIR" && printf '\n' | env ANDROID_HOME="$ROOTAVD_SDK" ANDROID_AVD_HOME="$STAGE_HOME" \
  ANDROID_ADB_SERVER_PORT="$ADB_PORT" ANDROID_SERIAL="$SERIAL" \
  ./rootAVD.sh "system-images/webviewbench_api${API}_magisk307/ramdisk.img")
[[ -f "$AVD_DIR/ramdisk.img.backup" ]] || die "rootAVD did not create ramdisk backup"
[[ "$(sha256sum "$AVD_DIR/ramdisk.img" | awk '{print $1}')" != "$RAMDISK_BEFORE" ]] || die "rootAVD did not patch ramdisk"
stop_emulator

echo ">> Patched boot, exact-version check and module installation"
start_emulator 1
"$ADB" -P "$ADB_PORT" -s "$SERIAL" install -r "$MAGISK_APK" >/dev/null
"$ADB" -P "$ADB_PORT" -s "$SERIAL" shell pm path com.topjohnwu.magisk | grep -q package: || die "Magisk app missing"
"$ADB" -P "$ADB_PORT" -s "$SERIAL" push "$MAGISK_APK" /data/local/tmp/Magisk-v30.7.apk >/dev/null
MAGISK_EXTRACT="$WORK_ROOT/magisk-runtime-extracted"
rm -rf "$MAGISK_EXTRACT"
mkdir -p "$MAGISK_EXTRACT"
7z x -y -o"$MAGISK_EXTRACT" "$MAGISK_APK" 'lib/x86/*' 'lib/x86_64/*' 'assets/*' >/dev/null
[[ -f "$MAGISK_EXTRACT/lib/x86/libmagisk.so" && -d "$MAGISK_EXTRACT/assets" ]] || die "host Magisk extraction failed"
if [[ "$ABI" == x86_64 ]]; then
  [[ -f "$MAGISK_EXTRACT/lib/x86_64/libmagisk.so" ]] || die "host Magisk x86_64 extraction failed"
fi
"$ADB" -P "$ADB_PORT" -s "$SERIAL" root >/dev/null
"$ADB" -P "$ADB_PORT" -s "$SERIAL" wait-for-device
"$ADB" -P "$ADB_PORT" -s "$SERIAL" shell 'set -e
  rm -rf /data/local/tmp/magisk-runtime
  mkdir -p /data/local/tmp/magisk-runtime /data/adb/magisk' >/dev/null
"$ADB" -P "$ADB_PORT" -s "$SERIAL" push "$MAGISK_EXTRACT/lib" /data/local/tmp/magisk-runtime/ >/dev/null
"$ADB" -P "$ADB_PORT" -s "$SERIAL" push "$MAGISK_EXTRACT/assets" /data/local/tmp/magisk-runtime/ >/dev/null
if [[ "$ABI" == x86 ]]; then
  MAGISK_LIB_DIR=/data/local/tmp/magisk-runtime/lib/x86
else
  MAGISK_LIB_DIR=/data/local/tmp/magisk-runtime/lib/x86_64
fi
"$ADB" -P "$ADB_PORT" -s "$SERIAL" shell "set -e
  cp /data/local/tmp/magisk-runtime/lib/x86/libmagisk.so /data/adb/magisk/magisk32
  if [ '$ABI' = x86_64 ]; then cp /data/local/tmp/magisk-runtime/lib/x86_64/libmagisk.so /data/adb/magisk/magisk64; fi
  cp $MAGISK_LIB_DIR/libmagiskboot.so /data/adb/magisk/magiskboot
  cp $MAGISK_LIB_DIR/libmagiskinit.so /data/adb/magisk/magiskinit
  cp $MAGISK_LIB_DIR/libmagiskpolicy.so /data/adb/magisk/magiskpolicy
  cp $MAGISK_LIB_DIR/libbusybox.so /data/adb/magisk/busybox
  cp -R /data/local/tmp/magisk-runtime/assets/. /data/adb/magisk/
  chown -R 0:0 /data/adb/magisk
  chmod -R 0755 /data/adb/magisk
  restorecon -RF /data/adb/magisk
  sync" >/dev/null
"$ADB" -P "$ADB_PORT" -s "$SERIAL" unroot >/dev/null 2>&1 || true
"$ADB" -P "$ADB_PORT" -s "$SERIAL" wait-for-device
stop_emulator

echo ">> Second patched boot and Magisk daemon initialization"
start_emulator 1
"$ADB" -P "$ADB_PORT" -s "$SERIAL" shell magisk -v | tr -d '\r' | grep -q '^30\.7:' || die "Magisk 30.7 daemon missing after runtime initialization"
"$ADB" -P "$ADB_PORT" -s "$SERIAL" root >/dev/null
"$ADB" -P "$ADB_PORT" -s "$SERIAL" wait-for-device
"$ADB" -P "$ADB_PORT" -s "$SERIAL" shell 'magisk --restorecon; magisk --sqlite "INSERT OR REPLACE INTO policies (uid,policy,until,logging,notification) VALUES(2000,2,0,1,0);"' >/dev/null
"$ADB" -P "$ADB_PORT" -s "$SERIAL" unroot >/dev/null 2>&1 || true
"$ADB" -P "$ADB_PORT" -s "$SERIAL" wait-for-device
"$ADB" -P "$ADB_PORT" -s "$SERIAL" push "$MODULE_ZIP" /data/local/tmp/MoveCertificate-v1.5.8.zip >/dev/null
"$ADB" -P "$ADB_PORT" -s "$SERIAL" shell su -c 'magisk --install-module /data/local/tmp/MoveCertificate-v1.5.8.zip' >/dev/null
"$ADB" -P "$ADB_PORT" -s "$SERIAL" shell su -c test -f /data/adb/modules_update/MoveCertificate/module.prop || \
  "$ADB" -P "$ADB_PORT" -s "$SERIAL" shell su -c test -f /data/adb/modules/MoveCertificate/module.prop || die "module installer produced no module"
"$ADB" -P "$ADB_PORT" -s "$SERIAL" shell su -c sync >/dev/null
stop_emulator

echo ">> Generating temporary CA and writing it through the module CLI path"
openssl req -x509 -newkey rsa:2048 -sha256 -nodes -days 2 \
  -subj '/CN=WebViewBench CLI Temporary Test CA/O=WebViewBench/' \
  -keyout "$CERT_DIR/ca.key" -out "$CERT_PEM" >/dev/null 2>&1
CERT_HASH=$(openssl x509 -inform PEM -subject_hash_old -in "$CERT_PEM" -noout)
openssl x509 -in "$CERT_PEM" -outform DER -out "$CERT_DER"
cp "$CERT_DER" "$CERT_DIR/$CERT_HASH.0"

start_emulator 1
verify_root
ABILIST=$("$ADB" -P "$ADB_PORT" -s "$SERIAL" shell getprop ro.product.cpu.abilist | tr -d '\r')
if [[ "$API" == 30 ]]; then
  [[ ",$ABILIST," == *,armeabi-v7a,* ]] || die "API 30 image lacks ARMv7 translation: $ABILIST"
fi
if [[ "$API" == 28 ]]; then
  [[ ",$ABILIST," == *,armeabi-v7a,* ]] || die "API 28 image lacks ARMv7 translation: $ABILIST"
  [[ ",$ABILIST," == *,armeabi,* ]] || die "API 28 image lacks legacy ARM translation: $ABILIST"
fi
if [[ "$API" == 29 ]]; then
  [[ ",$ABILIST," == *,armeabi-v7a,* ]] || die "API 29 image lacks ARMv7 translation: $ABILIST"
  [[ ",$ABILIST," == *,armeabi,* ]] || die "API 29 image lacks legacy ARM translation: $ABILIST"
fi
if [[ "$API" == 33 ]]; then
  [[ ",$ABILIST," == *,arm64-v8a,* ]] || die "API 33 image lacks ARM64 translation: $ABILIST"
fi
NETWORK_OK=0
for _ in $(seq 1 12); do
  if "$ADB" -P "$ADB_PORT" -s "$SERIAL" shell ping -c 1 -W 5 8.8.8.8 >/dev/null 2>&1 && \
     "$ADB" -P "$ADB_PORT" -s "$SERIAL" shell ping -c 1 -W 5 connectivitycheck.gstatic.com >/dev/null 2>&1; then
    NETWORK_OK=1
    break
  fi
  sleep 5
done
[[ "$NETWORK_OK" == 1 ]] || die "network/DNS check failed after 60-second readiness window"
DATA_KIB=$("$ADB" -P "$ADB_PORT" -s "$SERIAL" shell df -k /data | awk 'END {print $2}' | tr -d '\r')
[[ "$DATA_KIB" =~ ^[0-9]+$ ]] || die "could not read /data capacity: $DATA_KIB"
(( DATA_KIB >= 9000000 && DATA_KIB <= 11500000 )) || die "unexpected /data capacity (KiB): $DATA_KIB"
"$ADB" -P "$ADB_PORT" -s "$SERIAL" push "$CERT_DIR/$CERT_HASH.0" "/data/local/tmp/cert/$CERT_HASH.0" >/dev/null
"$ADB" -P "$ADB_PORT" -s "$SERIAL" shell su -c "chmod 0666 /data/local/tmp/cert/$CERT_HASH.0" >/dev/null
"$ADB" -P "$ADB_PORT" -s "$SERIAL" shell su -c sync >/dev/null
stop_emulator

echo ">> Reboot verification: certificate is in the system trust directory"
start_emulator 1
verify_root
"$ADB" -P "$ADB_PORT" -s "$SERIAL" shell su -c test -f "/system/etc/security/cacerts/$CERT_HASH.0" || die "certificate not injected into system store"
"$ADB" -P "$ADB_PORT" -s "$SERIAL" pull "/system/etc/security/cacerts/$CERT_HASH.0" "$CERT_DIR/device.der" >/dev/null
cmp -s "$CERT_DER" "$CERT_DIR/device.der" || die "injected certificate differs from source DER"
"$ADB" -P "$ADB_PORT" -s "$SERIAL" shell su -c cat /data/adb/modules/MoveCertificate/install.log | grep -q 'certificates installed' || die "module boot script did not finish"
echo "   verified temporary CA: $CERT_HASH.0"

echo ">> Removing temporary CA so the published base contains no test trust anchor"
"$ADB" -P "$ADB_PORT" -s "$SERIAL" shell su -c "rm -f /data/local/tmp/cert/$CERT_HASH.0 /data/misc/user/0/cacerts-added/$CERT_HASH.0 /data/adb/modules/MoveCertificate/certificates/$CERT_HASH.0" >/dev/null
"$ADB" -P "$ADB_PORT" -s "$SERIAL" shell su -c sync >/dev/null
stop_emulator
start_emulator 1
verify_root
if "$ADB" -P "$ADB_PORT" -s "$SERIAL" shell su -c test -e "/system/etc/security/cacerts/$CERT_HASH.0"; then
  die "temporary CA remained after cleanup reboot"
fi
"$ADB" -P "$ADB_PORT" -s "$SERIAL" shell dumpsys webviewupdate | grep -q 'Current WebView package' || die "stock WebView provider unavailable"
stop_emulator

echo ">> Quick Boot persistence verification"
sed -i -E -e 's|^fastboot\.forceColdBoot *=.*|fastboot.forceColdBoot = no|' -e 's|^fastboot\.forceFastBoot *=.*|fastboot.forceFastBoot = yes|' "$AVD_DIR/config.ini"
start_emulator 1
verify_root
"$ADB" -P "$ADB_PORT" -s "$SERIAL" shell su -c sync >/dev/null
stop_emulator
start_emulator 0
grep -q "Successfully loaded snapshot 'default_boot'" "$RUN_DIR/emulator.stdout.log" || die "Quick Boot did not load default_boot"
verify_root
stop_emulator

echo ">> Sanitizing and hashing verified base"
rm -rf "$AVD_DIR/snapshots" "$AVD_DIR/hardware-qemu.ini" "$AVD_DIR"/*.lock "$AVD_DIR/data" "$AVD_DIR/tmpAdbCmds" "$AVD_DIR/modem_simulator"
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

LOCK_TMP="$SOURCE_LOCK.tmp"
jq \
  --argjson api "$API" --arg abi "$ABI" --arg profile "$PROFILE" --arg abilist "$ABILIST" \
  --arg cert_hash "$CERT_HASH.0" \
  --arg ramdisk_sha "$(sha256sum "$STAGING_BASE/ramdisk.img" | awk '{print $1}')" \
  --arg userdata_sha "$(sha256sum "$STAGING_BASE/userdata-qemu.img" | awk '{print $1}')" \
  --arg userdata_qcow_sha "$(sha256sum "$STAGING_BASE/userdata-qemu.img.qcow2" | awk '{print $1}')" \
  --arg config_sha "$(sha256sum "$STAGING_BASE/config.ini" | awk '{print $1}')" \
  '.verification={api:$api,abi:$abi,profile:$profile,abilist:$abilist,magisk:"30.7",move_certificate:"1.5.8",selinux:"Enforcing",certificate_cli_test:{filename:$cert_hash,write:true,reboot_visible_in_system_store:true,byte_identical:true,removed_before_publish:true},quick_boot:true} | .outputs={patched_ramdisk_sha256:$ramdisk_sha,seeded_userdata_sha256:$userdata_sha,seeded_userdata_qcow2_sha256:$userdata_qcow_sha,base_config_sha256:$config_sha}' \
  "$SOURCE_LOCK" > "$LOCK_TMP"
mv "$LOCK_TMP" "$SOURCE_LOCK"

if [[ "$PUBLISH" == 1 ]]; then
  PUBLISHED="$PUBLISHED_BASE"
  STOCK_BACKUP="${PUBLISHED%.avd}.stock.avd"
  [[ -d "$STOCK_BACKUP" ]] || die "stock backup missing; refusing publish"
  PREVIOUS="$WORK_ROOT/output/$(basename "${PUBLISHED%.avd}").previous.$(date -u +%Y%m%dT%H%M%SZ).avd"
  if [[ -d "$PUBLISHED" ]]; then mv "$PUBLISHED" "$PREVIOUS"; fi
  if ! mv "$STAGING_BASE" "$PUBLISHED"; then
    [[ -d "$PREVIOUS" ]] && mv "$PREVIOUS" "$PUBLISHED"
    die "publish failed; previous official base restored"
  fi
  echo "Published: $PUBLISHED"
  echo "Stock backup: $STOCK_BACKUP"
  [[ -d "$PREVIOUS" ]] && echo "Previous active base archived: $PREVIOUS"
else
  echo "All checks passed; rerun a fresh build with --publish to promote it."
fi
true
