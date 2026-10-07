#!/usr/bin/env bash
set -Eeuo pipefail

RUNTIME_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WEBVIEWBENCH_ROOT="$(cd "$RUNTIME_ROOT/.." && pwd)"
if [[ -f "$WEBVIEWBENCH_ROOT/android-benchmark/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "$WEBVIEWBENCH_ROOT/android-benchmark/.env"
  set +a
fi
TOOLS_SDK="${ANDROID_TOOLS_SDK:-${ANDROID_SDK_ROOT:-/home/d3008/phy/workspace/languages/Android/Sdk}}"
SDKMANAGER="$TOOLS_SDK/cmdline-tools/latest/bin/sdkmanager"
API=""
ABI=x86_64
PROFILE=""
WORK_ROOT=""
ADB_PORT=""
EMU_PORT=""
PUBLISH=0

MAGISK_SHA=e0d32d2123532860f97123d927b1bb86c4e08e6fd8a48bfc6b5bee0afae9ebd5
MODULE_SHA=a120b45630b1b94975060d0ef4a35f4219860ab7b42d62302c6615ce33ae1fbb
ROOTAVD_COMMIT=613caa44371f85e1a461bc030e07ddc2d71afe32
MAGISK_URL=https://github.com/topjohnwu/Magisk/releases/download/v30.7/Magisk-v30.7.apk
MODULE_URL=https://github.com/ys1231/MoveCertificate/releases/download/v1.5.8/MoveCertificate-v1.5.8.zip
ROOTAVD_URL=https://github.com/newbit1/rootAVD.git
API33_R05_URL=https://dl.google.com/android/repository/sys-img/google_apis/x86_64-33_r05.zip
API33_R05_SHA=e18f575d02e71d8ffaf61c4e5454adab7e4cbec1362043476623501bace4dfdb

die() { echo "error: $*" >&2; exit 1; }
usage() {
  cat <<'EOF'
Usage: build_compat_magisk307_cert_base.sh --api 28|29|30|33 --profile NAME [options]

Builds an isolated Magisk 30.7 + MoveCertificate 1.5.8 rooted AVD base.
  --abi ABI          System-image ABI (x86 for API28 fallback; otherwise x86_64)
  --work-root DIR    Staging/cache root on /HDD
  --adb-port PORT    Dedicated ADB server port
  --emu-port PORT    Dedicated even emulator console port
  --publish          Atomically publish after every verification passes
EOF
}
while [[ $# -gt 0 ]]; do
  case "$1" in
    --api) API="$2"; shift 2 ;;
    --abi) ABI="$2"; shift 2 ;;
    --profile) PROFILE="$2"; shift 2 ;;
    --work-root) WORK_ROOT=$(readlink -m "$2"); shift 2 ;;
    --adb-port) ADB_PORT="$2"; shift 2 ;;
    --emu-port) EMU_PORT="$2"; shift 2 ;;
    --publish) PUBLISH=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "unknown option: $1" ;;
  esac
done
[[ "$API" == 28 || "$API" == 29 || "$API" == 30 || "$API" == 33 ]] || die "--api must be 28, 29, 30 or 33"
if [[ "$API" == 28 || "$API" == 29 ]]; then
  [[ "$ABI" == x86 ]] || die "API $API legacy fallback requires x86"
else
  [[ "$ABI" == x86_64 ]] || die "API $API compatibility base requires x86_64"
fi
if [[ -z "$PROFILE" ]]; then
  case "$API" in
    28) PROFILE=api28-legacy ;;
    29) PROFILE=api29-legacy ;;
    30) PROFILE=api30-compat ;;
    33) PROFILE=api33-modern ;;
  esac
fi
[[ "$PROFILE" == "api${API}-"* ]] || die "profile '$PROFILE' does not match API $API"
[[ -n "$WORK_ROOT" ]] || WORK_ROOT="/HDD/d3008/webviewbench-api${API}-magisk307-cert"
[[ -n "$ADB_PORT" ]] || ADB_PORT=$((15400 + API))
if [[ -z "$EMU_PORT" ]]; then
  case "$API" in
    28) EMU_PORT=5588 ;;
    29) EMU_PORT=5586 ;;
    30) EMU_PORT=5590 ;;
    33) EMU_PORT=5592 ;;
  esac
fi
(( EMU_PORT % 2 == 0 )) || die "--emu-port must be even"
[[ -x "$SDKMANAGER" ]] || die "missing sdkmanager: $SDKMANAGER"

DOWNLOADS="$WORK_ROOT/downloads"
SOURCES="$WORK_ROOT/sources"
OUTPUT="$WORK_ROOT/output"
LOGS="$WORK_ROOT/logs"
ROOTAVD="$SOURCES/rootAVD"
MAGISK="$DOWNLOADS/Magisk-v30.7.apk"
MODULE="$DOWNLOADS/MoveCertificate-v1.5.8.zip"
STOCK_BASE="$RUNTIME_ROOT/avds/base/webviewbench_api${API}_${PROFILE#api${API}-}_base.stock.avd"
STAGING_BASE="$OUTPUT/webviewbench_api${API}_${PROFILE#api${API}-}_base.avd"
PUBLISHED_BASE="$RUNTIME_ROOT/avds/base/webviewbench_api${API}_${PROFILE#api${API}-}_base.avd"
SOURCE_LOCK="$OUTPUT/sources.lock.json"
IMAGE_DIR="$RUNTIME_ROOT/sdk/system-images/android-$API/google_apis/$ABI"
PACKAGE="system-images;android-$API;google_apis;$ABI"

mkdir -p "$DOWNLOADS" "$SOURCES" "$OUTPUT" "$LOGS" "$RUNTIME_ROOT/sdk"

fetch_locked() {
  local url="$1" destination="$2" expected="$3" actual
  if [[ ! -f "$destination" ]]; then
    curl -fL --retry 4 --retry-all-errors "$url" -o "$destination.part"
    mv "$destination.part" "$destination"
  fi
  actual=$(sha256sum "$destination" | awk '{print $1}')
  [[ "$actual" == "$expected" ]] || die "SHA-256 mismatch for $destination: $actual"
}

ensure_host_libraries() {
  local qemu="$TOOLS_SDK/emulator/qemu/linux-x86_64/qemu-system-x86_64"
  local host_lib="$RUNTIME_ROOT/host-libs/usr/lib/x86_64-linux-gnu"
  if [[ -d "$host_lib" ]]; then
    export LD_LIBRARY_PATH="$host_lib:$host_lib/pulseaudio${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
    if "$TOOLS_SDK/emulator/emulator" -version >/dev/null 2>&1; then
      return 0
    fi
  fi
  if ldd "$qemu" 2>/dev/null | grep -q 'libpulse.so.0 => not found'; then
    mkdir -p "$WORK_ROOT/host-packages" "$RUNTIME_ROOT/host-libs"
    local packages=(libpulse0 libsndfile1 libasyncns0 libflac12t64 libvorbis0a libvorbisenc2 libopus0 libogg0 libmpg123-0t64 libmp3lame0)
    (cd "$WORK_ROOT/host-packages" && apt-get download "${packages[@]}")
    local deb found=0
    while IFS= read -r deb; do
      dpkg-deb -x "$deb" "$RUNTIME_ROOT/host-libs"
      found=1
    done < <(find "$WORK_ROOT/host-packages" -maxdepth 1 -name '*.deb' -print)
    [[ "$found" == 1 ]] || die "failed to prepare emulator host libraries"
  fi
  [[ ! -d "$host_lib" ]] || export LD_LIBRARY_PATH="$host_lib:$host_lib/pulseaudio${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
  "$TOOLS_SDK/emulator/emulator" -version >/dev/null 2>&1 || die "emulator cannot start after preparing host libraries"
}

echo ">> Preparing locked sources for API $API"
fetch_locked "$MAGISK_URL" "$MAGISK" "$MAGISK_SHA"
fetch_locked "$MODULE_URL" "$MODULE" "$MODULE_SHA"
7z x -so "$MODULE" module.prop | grep -qx 'id=MoveCertificate' || die "wrong module id"
7z x -so "$MODULE" module.prop | grep -qx 'version=v1.5.8' || die "wrong module version"

if [[ ! -d "$ROOTAVD/.git" ]]; then
  rm -rf "$ROOTAVD"
  git clone --no-checkout "$ROOTAVD_URL" "$ROOTAVD"
fi
git -C "$ROOTAVD" fetch origin "$ROOTAVD_COMMIT"
git -C "$ROOTAVD" checkout --detach "$ROOTAVD_COMMIT"
[[ "$(git -C "$ROOTAVD" rev-parse HEAD)" == "$ROOTAVD_COMMIT" ]] || die "wrong rootAVD commit"
git -C "$ROOTAVD" checkout -- rootAVD.sh
if [[ "$API" == 28 ]]; then
  # This pinned rootAVD revision forces Magisk recovery mode solely from
  # API==28. Emulator AVDs boot their normal ramdisk, so force normal mode.
  sed -i 's/if \[\[ $API -eq 28 \]\]; then/if false; then/' "$ROOTAVD/rootAVD.sh"
  grep -q '^\s*if false; then$' "$ROOTAVD/rootAVD.sh" || die "API 28 rootAVD compatibility patch failed"
fi
chmod +x "$ROOTAVD/rootAVD.sh"

echo ">> Ensuring project-local Android system image: $PACKAGE"
if [[ ! -f "$IMAGE_DIR/system.img" ]]; then
  mkdir -p "$RUNTIME_ROOT/sdk/licenses"
  [[ ! -d "$TOOLS_SDK/licenses" ]] || cp -a "$TOOLS_SDK/licenses/." "$RUNTIME_ROOT/sdk/licenses/"
  { yes || true; } | "$SDKMANAGER" --sdk_root="$RUNTIME_ROOT/sdk" "$PACKAGE"
fi
for file in system.img vendor.img ramdisk.img userdata.img source.properties; do
  [[ -f "$IMAGE_DIR/$file" ]] || die "system image missing $file"
done
[[ -f "$IMAGE_DIR/kernel-ranchu" || -f "$IMAGE_DIR/kernel-ranchu-64" ]] || die "system image missing ranchu kernel"

# API 33 revision 17 removed the official ARM64 native bridge. Revision 5 is
# retained under the same official Google APIs package and still provides
# libndk_translation.so, which is required for the archived arm64-only splits.
if [[ "$API" == 33 ]] && ! grep -q 'ro.system.product.cpu.abilist=.*arm64-v8a' "$IMAGE_DIR/build.prop"; then
  API33_ARCHIVE="$DOWNLOADS/x86_64-33_r05.zip"
  fetch_locked "$API33_R05_URL" "$API33_ARCHIVE" "$API33_R05_SHA"
  CURRENT_REV=$(awk -F= '$1 == "Pkg.Revision" {print $2}' "$IMAGE_DIR/source.properties")
  ARCHIVE_DIR="${IMAGE_DIR}.r${CURRENT_REV}-no-arm64"
  [[ -e "$ARCHIVE_DIR" ]] || mv "$IMAGE_DIR" "$ARCHIVE_DIR"
  [[ ! -e "$IMAGE_DIR" ]] || die "refusing to overwrite unexpected API 33 image directory: $IMAGE_DIR"
  EXTRACT_ROOT="$WORK_ROOT/api33-r05-extract"
  rm -rf "$EXTRACT_ROOT"
  mkdir -p "$EXTRACT_ROOT"
  7z x -y -o"$EXTRACT_ROOT" "$API33_ARCHIVE" >/dev/null
  [[ -f "$EXTRACT_ROOT/x86_64/system.img" ]] || die "API 33 r05 extraction failed"
  mv "$EXTRACT_ROOT/x86_64" "$IMAGE_DIR"
  rm -rf "$EXTRACT_ROOT"
fi
if [[ "$API" == 33 ]]; then
  grep -q '^Pkg.Revision=5$' "$IMAGE_DIR/source.properties" || die "API 33 compatibility image must be official revision 5"
  grep -q 'ro.system.product.cpu.abilist=.*arm64-v8a' "$IMAGE_DIR/build.prop" || die "API 33 image lacks declared ARM64 translation"
  grep -q '^ro.dalvik.vm.native.bridge=libndk_translation.so$' "$IMAGE_DIR/build.prop" || die "API 33 image lacks libndk_translation"
fi

ensure_host_libraries

echo ">> Building clean API $API staging base"
"$RUNTIME_ROOT/tools/build_api31_magisk307_cert_base.sh" \
  --api "$API" --abi "$ABI" --profile "$PROFILE" --work-root "$WORK_ROOT" \
  --magisk "$MAGISK" --module "$MODULE" --rootavd "$ROOTAVD" \
  --stock-base "$STOCK_BASE" --output "$STAGING_BASE" --source-lock "$SOURCE_LOCK" \
  2>&1 | tee "$LOGS/build.log"

echo ">> Seeding and verifying Magisk/MoveCertificate on API $API"
seed_args=(
  --api "$API" --abi "$ABI" --profile "$PROFILE" --work-root "$WORK_ROOT"
  --staging-base "$STAGING_BASE" --magisk "$MAGISK" --module "$MODULE"
  --rootavd "$ROOTAVD" --source-lock "$SOURCE_LOCK" --published-base "$PUBLISHED_BASE"
  --adb-port "$ADB_PORT" --emu-port "$EMU_PORT"
)
[[ "$PUBLISH" == 0 ]] || seed_args+=(--publish)
"$RUNTIME_ROOT/tools/seed_and_verify_api31_magisk307_cert_base.sh" "${seed_args[@]}" \
  2>&1 | tee "$LOGS/seed-and-verify.log"

LOCK_TARGET="$RUNTIME_ROOT/sources.${PROFILE}.magisk307-cert.lock.json"
cp "$SOURCE_LOCK" "$LOCK_TARGET"
REPORT="$RUNTIME_ROOT/BUILD_${PROFILE^^}_MAGISK307_MOVECERT_REPORT.md"
cat > "$REPORT" <<EOF
# $PROFILE rooted AVD build report

- Generated: $(date -u +%Y-%m-%dT%H:%M:%SZ)
- API: $API
- ABI: $ABI
- System image: $PACKAGE
- Magisk: 30.7
- MoveCertificate: 1.5.8
- rootAVD: $ROOTAVD_COMMIT
- Published base: $PUBLISHED_BASE
- Source lock: $LOCK_TARGET
- Work logs: $LOGS

The base inherits the active WebViewBench Pixel 4 configuration and passed the
runtime, certificate injection/removal, SELinux, WebView, cold-boot and Quick
Boot checks recorded in the source lock.
EOF

echo "Base:   $PUBLISHED_BASE"
echo "Lock:   $LOCK_TARGET"
echo "Report: $REPORT"
