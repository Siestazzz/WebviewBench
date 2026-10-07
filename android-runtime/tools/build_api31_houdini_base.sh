#!/usr/bin/env bash
set -Eeuo pipefail

RUNTIME_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STOCK_SDK_IMAGE="$RUNTIME_ROOT/sdk/system-images/android-31/google_apis/x86_64"
WORK_ROOT="${WVB_ANDROID_IMAGE_WORK_ROOT:-/HDD/d3008/webviewbench-android12-houdini}"

WSA_BUNDLE=""
MAGISK_APK=""
IMAGE_TOOLS_DIR=""
ROOTAVD_DIR=""
OUTPUT_DIR=""

usage() {
  cat <<'EOF'
Usage: build_api31_houdini_base.sh [options]

Required inputs (local files; downloads are intentionally a separate step):
  --wsa BUNDLE          Microsoft WSA x64 2207.40000.8.0 msixbundle
  --magisk APK          Official Magisk v26.4 APK
  --image-tools DIR     Pinned Google kernel/prebuilts/build-tools checkout
  --rootavd DIR         rootAVD checkout pinned to commit 613caa44

Optional:
  --work-root DIR       Build/cache root (default: /HDD/d3008/webviewbench-android12-houdini)
  --output DIR          Staging base AVD output directory
  -h, --help

This command never changes the published base or existing AVD instances.
EOF
}

die() { echo "error: $*" >&2; exit 1; }
need() { command -v "$1" >/dev/null 2>&1 || die "missing host tool: $1"; }
real_file() { local p; p=$(readlink -f "$1") || return 1; [[ -f "$p" ]] && printf '%s\n' "$p"; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --wsa) WSA_BUNDLE=$(real_file "$2") || die "invalid --wsa file"; shift 2 ;;
    --magisk) MAGISK_APK=$(real_file "$2") || die "invalid --magisk file"; shift 2 ;;
    --image-tools) IMAGE_TOOLS_DIR=$(readlink -f "$2"); [[ -d "$IMAGE_TOOLS_DIR" ]] || die "invalid --image-tools dir"; shift 2 ;;
    --rootavd) ROOTAVD_DIR=$(readlink -f "$2"); [[ -d "$ROOTAVD_DIR" ]] || die "invalid --rootavd dir"; shift 2 ;;
    --work-root) WORK_ROOT=$(readlink -m "$2"); shift 2 ;;
    --output) OUTPUT_DIR=$(readlink -m "$2"); shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) die "unknown option: $1" ;;
  esac
done

for value in WSA_BUNDLE MAGISK_APK IMAGE_TOOLS_DIR ROOTAVD_DIR; do
  [[ -n "${!value}" ]] || die "missing required input: $value"
done
for tool in 7z awk cp debugfs file find git jq od readelf sha256sum; do need "$tool"; done
OUTPUT_DIR=${OUTPUT_DIR:-"$WORK_ROOT/output/webviewbench_api31_base.avd"}
SOURCE_LOCK="$WORK_ROOT/output/sources.lock.json"
for image in system.img vendor.img ramdisk.img kernel-ranchu userdata.img source.properties; do
  [[ -f "$STOCK_SDK_IMAGE/$image" ]] || die "stock API 31 image is incomplete: $image"
done

BUILD_DIR="$WORK_ROOT/build"
EXTRACT_DIR="$WORK_ROOT/extracted"
MODULE_DIR="$WORK_ROOT/houdini-module"
mkdir -p "$BUILD_DIR" "$EXTRACT_DIR" "$(dirname "$OUTPUT_DIR")"

TOOLS_BIN="$IMAGE_TOOLS_DIR/linux-x86/bin"
SIMG2IMG="$TOOLS_BIN/simg2img"
[[ -x "$SIMG2IMG" ]] || die "Google build-tools checkout is missing simg2img"
echo ">> Extracting Houdini from WSA"
rm -rf "$EXTRACT_DIR/wsa" "$MODULE_DIR"
mkdir -p "$EXTRACT_DIR/wsa" "$MODULE_DIR/system/bin" "$MODULE_DIR/system/lib64"
7z x -y -o"$EXTRACT_DIR/wsa/bundle" "$WSA_BUNDLE" >/dev/null
WSA_X64_PACKAGE=$(find "$EXTRACT_DIR/wsa/bundle" -type f \( -iname '*x64*.msix' -o -iname '*x64*.appx' \) -print -quit)
[[ -n "$WSA_X64_PACKAGE" ]] || die "WSA bundle has no x64 package"
mkdir -p "$EXTRACT_DIR/wsa/package"
7z x -y -o"$EXTRACT_DIR/wsa/package" "$WSA_X64_PACKAGE" >/dev/null
WSA_VENDOR=$(find "$EXTRACT_DIR/wsa/package" -type f -name vendor.img -print -quit)
[[ -n "$WSA_VENDOR" ]] || die "WSA x64 package has no vendor.img"
WSA_VENDOR_RAW="$BUILD_DIR/wsa-vendor.raw.img"
if [[ "$(od -An -tx4 -N4 "$WSA_VENDOR" | tr -d ' ')" == ed26ff3a ]]; then
  "$SIMG2IMG" "$WSA_VENDOR" "$WSA_VENDOR_RAW"
else
  cp --reflink=auto "$WSA_VENDOR" "$WSA_VENDOR_RAW"
fi
for path in bin/houdini64 bin/arm64 lib64/arm64 lib64/libhoudini.so; do
  debugfs -R 'rdump /'"$path"' '"$MODULE_DIR/system/$(dirname "$path")" "$WSA_VENDOR_RAW" >/dev/null 2>&1 \
    || die "WSA vendor is missing required Houdini path: /$path"
done
touch "$MODULE_DIR/system/bin/arm64/.replace" "$MODULE_DIR/system/lib64/arm64/.replace"

cat > "$MODULE_DIR/module.prop" <<'EOF'
id=webviewbench_houdini
name=WebViewBench WSA Houdini64 Native Bridge
version=WSA-2207-Android12.1
versionCode=2207
author=local-build
description=Locally extracted ARM64 WSA Houdini bridge for the stock API 31 x86_64 AVD
EOF
cat > "$MODULE_DIR/system.prop" <<'EOF'
ro.dalvik.vm.native.bridge=libhoudini.so
ro.dalvik.vm.isa.arm64=x86_64
ro.enable.native.bridge.exec=1
ro.enable.native.bridge.exec64=1
EOF
cat > "$MODULE_DIR/post-fs-data.sh" <<'EOF'
#!/system/bin/sh
resetprop ro.dalvik.vm.native.bridge libhoudini.so
resetprop ro.dalvik.vm.isa.arm64 x86_64
resetprop ro.enable.native.bridge.exec 1
resetprop ro.enable.native.bridge.exec64 1
EOF
cat > "$MODULE_DIR/customize.sh" <<'EOF'
#!/system/bin/sh
REPLACE="
/system/bin/arm64
/system/lib64/arm64
"
set_perm_recursive "$MODPATH/system" 0 0 0755 0644
set_perm "$MODPATH/system/bin/houdini64" 0 0 0755
set_perm_recursive "$MODPATH/system/bin/arm64" 0 0 0755 0755
EOF
chmod 0755 "$MODULE_DIR/post-fs-data.sh" "$MODULE_DIR/customize.sh"

echo ">> Validating Houdini ELF dependencies"
for elf in "$MODULE_DIR/system/bin/houdini64" \
"$MODULE_DIR/system/lib64/libhoudini.so"; do
  readelf -h "$elf" >/dev/null || die "invalid Houdini ELF: $elf"
done
[[ "$(file -b "$MODULE_DIR/system/bin/houdini64")" == *"x86-64"* ]] || die "houdini64 is not x86_64"
[[ ! -e "$MODULE_DIR/system/bin/houdini" && ! -e "$MODULE_DIR/system/lib/libhoudini.so" ]] || die "32-bit Houdini leaked into module"
MODULE_ZIP="$BUILD_DIR/webviewbench-houdini.zip"
rm -f "$MODULE_ZIP"
(cd "$MODULE_DIR" && 7z a -tzip -mx=9 "$MODULE_ZIP" module.prop system.prop post-fs-data.sh customize.sh system >/dev/null)
7z l "$MODULE_ZIP" | grep -q 'system/lib64/libhoudini.so' || die "module ZIP is missing libhoudini.so"


echo ">> Creating stock-image staging base"
rm -rf "$OUTPUT_DIR"
BASE_TEMPLATE="$RUNTIME_ROOT/avds/base/webviewbench_api31_base.avd"
[[ ! -d "$RUNTIME_ROOT/avds/base/webviewbench_api31_base.stock.avd" ]] || BASE_TEMPLATE="$RUNTIME_ROOT/avds/base/webviewbench_api31_base.stock.avd"
cp -a --reflink=auto "$BASE_TEMPLATE" "$OUTPUT_DIR"
# Keep the immutable system/vendor/kernel in the SDK. Only ramdisk and userdata
# are local because rootAVD patches the former and Android initializes the latter.
rm -f "$OUTPUT_DIR/system.img" "$OUTPUT_DIR/vendor.img" "$OUTPUT_DIR/kernel-ranchu" "$OUTPUT_DIR/VerifiedBootParams.textproto"
cp --reflink=auto "$STOCK_SDK_IMAGE/ramdisk.img" "$OUTPUT_DIR/ramdisk.img"
cp --reflink=auto "$STOCK_SDK_IMAGE/userdata.img" "$OUTPUT_DIR/userdata.img"
rm -rf "$OUTPUT_DIR/data" "$OUTPUT_DIR/tmpAdbCmds" "$OUTPUT_DIR/snapshots" "$OUTPUT_DIR"/*.lock
rm -f "$OUTPUT_DIR/userdata-qemu.img" "$OUTPUT_DIR/userdata-qemu.img.qcow2" \
  "$OUTPUT_DIR/cache.img.qcow2" "$OUTPUT_DIR/encryptionkey.img.qcow2" "$OUTPUT_DIR/initrd" \
  "$OUTPUT_DIR/bootcompleted.ini" "$OUTPUT_DIR/emu-launch-params.txt" "$OUTPUT_DIR/read-snapshot.txt" \
  "$OUTPUT_DIR/emulator-user.ini" "$OUTPUT_DIR/ramdisk.img.backup" "$OUTPUT_DIR/hardware-qemu.ini"
sed -i -E \
  -e 's|^image\.sysdir\.1 *=.*|image.sysdir.1 = system-images/android-31/google_apis/x86_64/|' \
  -e 's|^fastboot\.forceColdBoot *=.*|fastboot.forceColdBoot = yes|' \
  -e 's|^fastboot\.forceFastBoot *=.*|fastboot.forceFastBoot = no|' \
  -e 's|^PlayStore\.enabled *=.*|PlayStore.enabled = no|' \
  "$OUTPUT_DIR/config.ini"

mkdir -p "$(dirname "$SOURCE_LOCK")"
jq -n \
  --arg created_at "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
  --arg stock_dir "$STOCK_SDK_IMAGE" \
  --arg stock_system_sha "$(sha256sum "$STOCK_SDK_IMAGE/system.img" | awk '{print $1}')" \
  --arg stock_vendor_sha "$(sha256sum "$STOCK_SDK_IMAGE/vendor.img" | awk '{print $1}')" \
  --arg stock_ramdisk_sha "$(sha256sum "$STOCK_SDK_IMAGE/ramdisk.img" | awk '{print $1}')" \
  --arg stock_kernel_sha "$(sha256sum "$STOCK_SDK_IMAGE/kernel-ranchu" | awk '{print $1}')" \
  --arg stock_source_sha "$(sha256sum "$STOCK_SDK_IMAGE/source.properties" | awk '{print $1}')" \
  --arg wsa "$WSA_BUNDLE" --arg wsa_sha "$(sha256sum "$WSA_BUNDLE" | awk '{print $1}')" \
  --arg magisk "$MAGISK_APK" --arg magisk_sha "$(sha256sum "$MAGISK_APK" | awk '{print $1}')" \
  --arg image_tools "$IMAGE_TOOLS_DIR" --arg image_tools_commit "$(git -C "$IMAGE_TOOLS_DIR" rev-parse HEAD)" \
  --arg rootavd "$ROOTAVD_DIR" --arg rootavd_commit "$(git -C "$ROOTAVD_DIR" rev-parse HEAD)" \
  --arg module_sha "$(sha256sum "$MODULE_ZIP" | awk '{print $1}')" \
  '{created_at:$created_at,inputs:{stock_avd:{path:$stock_dir,package:"system-images;android-31;google_apis;x86_64",system_sha256:$stock_system_sha,vendor_sha256:$stock_vendor_sha,ramdisk_sha256:$stock_ramdisk_sha,kernel_sha256:$stock_kernel_sha,source_properties_sha256:$stock_source_sha},wsa:{path:$wsa,version:"2207.40000.8.0",sha256:$wsa_sha},magisk:{path:$magisk,version:"26.4",sha256:$magisk_sha},image_tools:{path:$image_tools,commit:$image_tools_commit},rootavd:{path:$rootavd,commit:$rootavd_commit}},outputs:{houdini_module_sha256:$module_sha}}' \
  > "$SOURCE_LOCK"

cat <<EOF
Offline assembly complete.
  staging base:   $OUTPUT_DIR
  Houdini module: $MODULE_ZIP
  source lock:    $SOURCE_LOCK

The stock SDK system/vendor/kernel are referenced, not copied or modified.
Next: run seed_and_verify_api31_houdini_base.sh with the same work root.
EOF
