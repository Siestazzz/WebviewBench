#!/usr/bin/env bash
set -Eeuo pipefail

RUNTIME_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TOOLS_SDK="${ANDROID_TOOLS_SDK:-/home/d3008/phy/workspace/languages/Android/Sdk}"
API=31
ABI=x86_64
PROFILE=api31-default
WORK_ROOT="${WVB_ANDROID_CERT_WORK_ROOT:-/HDD/d3008/webviewbench-api31-magisk307-cert}"
MAGISK_APK="$WORK_ROOT/downloads/Magisk-v30.7.apk"
MODULE_ZIP="$WORK_ROOT/downloads/MoveCertificate-v1.5.8.zip"
ROOTAVD_DIR="/HDD/d3008/webviewbench-android12-houdini/src/rootAVD"
OUTPUT_DIR="$WORK_ROOT/output/webviewbench_api31_base.avd"
SOURCE_LOCK="$WORK_ROOT/output/sources.lock.json"
STOCK_BASE=""

die() { echo "error: $*" >&2; exit 1; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --api) API="$2"; shift 2 ;;
    --abi) ABI="$2"; shift 2 ;;
    --profile) PROFILE="$2"; shift 2 ;;
    --magisk) MAGISK_APK=$(readlink -f "$2"); shift 2 ;;
    --module) MODULE_ZIP=$(readlink -f "$2"); shift 2 ;;
    --rootavd) ROOTAVD_DIR=$(readlink -f "$2"); shift 2 ;;
    --output) OUTPUT_DIR=$(readlink -m "$2"); shift 2 ;;
    --stock-base) STOCK_BASE=$(readlink -m "$2"); shift 2 ;;
    --source-lock) SOURCE_LOCK=$(readlink -m "$2"); shift 2 ;;
    --work-root) WORK_ROOT=$(readlink -m "$2"); shift 2 ;;
    -h|--help)
      echo "Usage: $0 [--api N] [--abi ABI] [--profile NAME] [--magisk APK] [--module ZIP] [--rootavd DIR] [--stock-base DIR] [--output DIR] [--source-lock FILE] [--work-root DIR]"
      exit 0
      ;;
    *) die "unknown option: $1" ;;
  esac
done

[[ "$API" =~ ^[0-9]+$ ]] || die "invalid API: $API"
[[ "$ABI" == x86_64 || "$ABI" == x86 ]] || die "unsupported ABI: $ABI"
if [[ -z "$STOCK_BASE" ]]; then
  if [[ "$API" == 31 && "$PROFILE" == api31-default ]]; then
    STOCK_BASE="$RUNTIME_ROOT/avds/base/webviewbench_api31_base.stock.avd"
  else
    STOCK_BASE="$RUNTIME_ROOT/avds/base/webviewbench_api${API}_${PROFILE#api${API}-}_base.stock.avd"
  fi
fi
STOCK_IMAGE="$RUNTIME_ROOT/sdk/system-images/android-$API/google_apis/$ABI"
TEMPLATE_STOCK="$RUNTIME_ROOT/avds/base/webviewbench_api31_base.stock.avd"
if [[ ! -d "$STOCK_BASE" && "$API" != 31 ]]; then
  [[ -d "$TEMPLATE_STOCK" ]] || die "missing stock template: $TEMPLATE_STOCK"
  echo ">> Creating API $API stock AVD template from the current Pixel 4 configuration"
  cp -a --reflink=auto "$TEMPLATE_STOCK" "$STOCK_BASE"
  rm -rf "$STOCK_BASE/snapshots" "$STOCK_BASE/data" "$STOCK_BASE/tmpAdbCmds" "$STOCK_BASE/modem_simulator" "$STOCK_BASE"/*.lock
  rm -f "$STOCK_BASE/system.img" "$STOCK_BASE/vendor.img" "$STOCK_BASE/kernel-ranchu" \
    "$STOCK_BASE/VerifiedBootParams.textproto" "$STOCK_BASE/userdata-qemu.img" \
    "$STOCK_BASE/userdata-qemu.img.qcow2" "$STOCK_BASE/cache.img.qcow2" \
    "$STOCK_BASE/encryptionkey.img.qcow2" "$STOCK_BASE/ramdisk.img" "$STOCK_BASE/userdata.img" \
    "$STOCK_BASE/hardware-qemu.ini" "$STOCK_BASE/bootcompleted.ini"
  sed -i -E \
    -e "s|^image\.sysdir\.1 *=.*|image.sysdir.1 = system-images/android-$API/google_apis/$ABI/|" \
    -e "s|^target *=.*|target = android-$API|" \
    -e 's|^disk\.dataPartition\.size *=.*|disk.dataPartition.size = 10737418240|' \
    -e 's|^sdcard\.size *=.*|sdcard.size = 2 GB|' \
    -e 's|^hw\.cpu\.ncore *=.*|hw.cpu.ncore = 4|' \
    -e 's|^hw\.ramSize *=.*|hw.ramSize = 4096|' \
    -e 's|^hw\.lcd\.width *=.*|hw.lcd.width = 720|' \
    -e 's|^hw\.lcd\.height *=.*|hw.lcd.height = 1280|' \
    -e 's|^hw\.lcd\.density *=.*|hw.lcd.density = 320|' \
    -e 's|^hw\.gpu\.mode *=.*|hw.gpu.mode = swiftshader_indirect|' \
    "$STOCK_BASE/config.ini"
fi
[[ -d "$STOCK_BASE" ]] || die "missing stock base: $STOCK_BASE"
sed -i -E \
  -e "s|^image\.sysdir\.1 *=.*|image.sysdir.1 = system-images/android-$API/google_apis/$ABI/|" \
  -e "s|^target *=.*|target = android-$API|" \
  -e 's|^disk\.dataPartition\.size *=.*|disk.dataPartition.size = 10737418240|' \
  -e 's|^sdcard\.size *=.*|sdcard.size = 2 GB|' \
  -e 's|^hw\.cpu\.ncore *=.*|hw.cpu.ncore = 4|' \
  -e 's|^hw\.ramSize *=.*|hw.ramSize = 4096|' \
  -e 's|^hw\.lcd\.width *=.*|hw.lcd.width = 720|' \
  -e 's|^hw\.lcd\.height *=.*|hw.lcd.height = 1280|' \
  -e 's|^hw\.lcd\.density *=.*|hw.lcd.density = 320|' \
  -e 's|^hw\.gpu\.mode *=.*|hw.gpu.mode = swiftshader_indirect|' \
  "$STOCK_BASE/config.ini"
[[ -f "$STOCK_IMAGE/system.img" && -f "$STOCK_IMAGE/vendor.img" && -f "$STOCK_IMAGE/ramdisk.img" ]] || die "incomplete API $API Google APIs image: $STOCK_IMAGE"
KERNEL_IMAGE="$STOCK_IMAGE/kernel-ranchu"
[[ -f "$KERNEL_IMAGE" ]] || KERNEL_IMAGE="$STOCK_IMAGE/kernel-ranchu-64"
[[ -f "$KERNEL_IMAGE" ]] || die "missing ranchu kernel: $STOCK_IMAGE"
[[ -f "$MAGISK_APK" ]] || die "missing Magisk APK: $MAGISK_APK"
[[ -f "$MODULE_ZIP" ]] || die "missing MoveCertificate module: $MODULE_ZIP"
[[ -x "$ROOTAVD_DIR/rootAVD.sh" ]] || die "missing rootAVD checkout: $ROOTAVD_DIR"

MAGISK_SHA=$(sha256sum "$MAGISK_APK" | awk '{print $1}')
MODULE_SHA=$(sha256sum "$MODULE_ZIP" | awk '{print $1}')
[[ "$MAGISK_SHA" == e0d32d2123532860f97123d927b1bb86c4e08e6fd8a48bfc6b5bee0afae9ebd5 ]] || die "unexpected Magisk v30.7 SHA-256: $MAGISK_SHA"
[[ "$MODULE_SHA" == a120b45630b1b94975060d0ef4a35f4219860ab7b42d62302c6615ce33ae1fbb ]] || die "unexpected MoveCertificate v1.5.8 SHA-256: $MODULE_SHA"
7z x -so "$MODULE_ZIP" module.prop | grep -qx 'version=v1.5.8' || die "module ZIP is not MoveCertificate v1.5.8"

echo ">> Creating clean stock-image staging base"
rm -rf "$OUTPUT_DIR"
mkdir -p "$(dirname "$OUTPUT_DIR")"
cp -a --reflink=auto "$STOCK_BASE" "$OUTPUT_DIR"
rm -f "$OUTPUT_DIR/system.img" "$OUTPUT_DIR/vendor.img" "$OUTPUT_DIR/kernel-ranchu" "$OUTPUT_DIR/VerifiedBootParams.textproto"
cp --reflink=auto "$STOCK_IMAGE/ramdisk.img" "$OUTPUT_DIR/ramdisk.img"
cp --reflink=auto "$STOCK_IMAGE/userdata.img" "$OUTPUT_DIR/userdata.img"
rm -rf "$OUTPUT_DIR/data" "$OUTPUT_DIR/tmpAdbCmds" "$OUTPUT_DIR/modem_simulator" "$OUTPUT_DIR/snapshots" "$OUTPUT_DIR"/*.lock
rm -f "$OUTPUT_DIR/userdata-qemu.img" "$OUTPUT_DIR/userdata-qemu.img.qcow2" \
  "$OUTPUT_DIR/cache.img.qcow2" "$OUTPUT_DIR/encryptionkey.img.qcow2" "$OUTPUT_DIR/initrd" \
  "$OUTPUT_DIR/bootcompleted.ini" "$OUTPUT_DIR/emu-launch-params.txt" "$OUTPUT_DIR/read-snapshot.txt" \
  "$OUTPUT_DIR/emulator-user.ini" "$OUTPUT_DIR/ramdisk.img.backup" "$OUTPUT_DIR/hardware-qemu.ini"
sed -i -E \
  -e "s|^image\.sysdir\.1 *=.*|image.sysdir.1 = system-images/android-$API/google_apis/$ABI/|" \
  -e "s|^target *=.*|target = android-$API|" \
  -e 's|^disk\.dataPartition\.size *=.*|disk.dataPartition.size = 10737418240|' \
  -e 's|^sdcard\.size *=.*|sdcard.size = 2 GB|' \
  -e 's|^fastboot\.forceColdBoot *=.*|fastboot.forceColdBoot = yes|' \
  -e 's|^fastboot\.forceFastBoot *=.*|fastboot.forceFastBoot = no|' \
  "$OUTPUT_DIR/config.ini"

jq -n \
  --arg created_at "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
  --argjson api "$API" --arg abi "$ABI" --arg profile "$PROFILE" \
  --arg stock_base "$STOCK_BASE" \
  --arg stock_image "$STOCK_IMAGE" \
  --arg system_sha "$(sha256sum "$STOCK_IMAGE/system.img" | awk '{print $1}')" \
  --arg vendor_sha "$(sha256sum "$STOCK_IMAGE/vendor.img" | awk '{print $1}')" \
  --arg ramdisk_sha "$(sha256sum "$STOCK_IMAGE/ramdisk.img" | awk '{print $1}')" \
  --arg kernel_sha "$(sha256sum "$KERNEL_IMAGE" | awk '{print $1}')" \
  --arg image_revision "$(awk -F= '$1 == "Pkg.Revision" {print $2}' "$STOCK_IMAGE/source.properties")" \
  --arg source_properties_sha "$(sha256sum "$STOCK_IMAGE/source.properties" | awk '{print $1}')" \
  --arg magisk "$MAGISK_APK" --arg magisk_sha "$MAGISK_SHA" \
  --arg module "$MODULE_ZIP" --arg module_sha "$MODULE_SHA" \
  --arg rootavd "$ROOTAVD_DIR" --arg rootavd_commit "$(git -C "$ROOTAVD_DIR" rev-parse HEAD)" \
  --arg rootavd_script_sha "$(sha256sum "$ROOTAVD_DIR/rootAVD.sh" | awk '{print $1}')" \
  '{created_at:$created_at,profile:$profile,api:$api,abi:$abi,inputs:{stock_avd:{path:$stock_base,package:("system-images;android-"+($api|tostring)+";google_apis;"+$abi),image_path:$stock_image,revision:$image_revision,source_properties_sha256:$source_properties_sha,system_sha256:$system_sha,vendor_sha256:$vendor_sha,ramdisk_sha256:$ramdisk_sha,kernel_sha256:$kernel_sha},magisk:{path:$magisk,version:"30.7",sha256:$magisk_sha,url:"https://github.com/topjohnwu/Magisk/releases/download/v30.7/Magisk-v30.7.apk"},move_certificate:{path:$module,version:"1.5.8",id:"MoveCertificate",sha256:$module_sha,url:"https://github.com/ys1231/MoveCertificate/releases/download/v1.5.8/MoveCertificate-v1.5.8.zip"},rootavd:{path:$rootavd,commit:$rootavd_commit,script_sha256:$rootavd_script_sha}},outputs:{}}' \
  > "$SOURCE_LOCK"

echo "Staging base: $OUTPUT_DIR"
echo "Source lock:  $SOURCE_LOCK"
