#!/usr/bin/env bash
set -euo pipefail

# Keep the existing emulator build as the default.
ANDROID_ABI=${ANDROID_ABI:-x86_64}
case "$ANDROID_ABI" in
  x86_64) OPENSSL_TARGET=android-x86_64; TARGET_TRIPLE=x86_64-linux-android ;;
  arm64-v8a) OPENSSL_TARGET=android-arm64; TARGET_TRIPLE=aarch64-linux-android ;;
  *) echo "Unsupported Android ABI: $ANDROID_ABI" >&2; exit 2 ;;
esac
# Physical ARM64 devices support Android 10+; retain the existing AVD target.
if [ "$ANDROID_ABI" = arm64-v8a ]; then ANDROID_API=29; else ANDROID_API=31; fi

NDK_VERSION=r27c
OPENSSL_VERSION=3.5.7
CURL_VERSION=8.21.0
NDK_SHA1=090e8083a715fdb1a3e402d0763c388abb03fb4e
OPENSSL_SHA256=a8c0d28a529ca480f9f36cf5792e2cd21984552a3c8e4aa11a24aa31aeac98e8
CURL_SHA256=aa1b66a70eace83dc624508745646c08ae561de512ab403adffb93ac87fc72e6

PROJECT_ROOT=$(cd "$(dirname "$0")/.." && pwd)
BUILD_ROOT=$(mktemp -d)
trap 'rm -rf "$BUILD_ROOT"' EXIT
JOBS=${JOBS:-8}

DOWNLOAD_DIR=${DOWNLOAD_DIR:-$BUILD_ROOT}
mkdir -p "$DOWNLOAD_DIR"
DOWNLOAD_DIR=$(cd "$DOWNLOAD_DIR" && pwd)
fetch() {
  local name="$1" url="$2"
  if [ ! -f "$DOWNLOAD_DIR/$name" ]; then
    curl -fL --retry 3 -o "$DOWNLOAD_DIR/$name.partial" "$url"
    mv "$DOWNLOAD_DIR/$name.partial" "$DOWNLOAD_DIR/$name"
  fi
}
fetch ndk.zip "https://dl.google.com/android/repository/android-ndk-${NDK_VERSION}-linux.zip"
fetch openssl.tar.gz "https://github.com/openssl/openssl/releases/download/openssl-${OPENSSL_VERSION}/openssl-${OPENSSL_VERSION}.tar.gz"
fetch curl.tar.xz "https://curl.se/download/curl-${CURL_VERSION}.tar.xz"

printf '%s  %s\n' "$NDK_SHA1" "$DOWNLOAD_DIR/ndk.zip" | sha1sum -c -
printf '%s  %s\n' "$OPENSSL_SHA256" "$DOWNLOAD_DIR/openssl.tar.gz" | sha256sum -c -
printf '%s  %s\n' "$CURL_SHA256" "$DOWNLOAD_DIR/curl.tar.xz" | sha256sum -c -

if command -v unzip >/dev/null; then
  unzip -q "$DOWNLOAD_DIR/ndk.zip" -d "$BUILD_ROOT"
else
  # LLDB's Python bindings are unused by this build; recent 7z rejects
  # their relative symlinks. Keep the compiler toolchain extraction strict.
  7z x -y '-xr!site-packages' -o"$BUILD_ROOT" "$DOWNLOAD_DIR/ndk.zip" >/dev/null
fi
tar -xf "$DOWNLOAD_DIR/openssl.tar.gz" -C "$BUILD_ROOT"
tar -xf "$DOWNLOAD_DIR/curl.tar.xz" -C "$BUILD_ROOT"

TOOLCHAIN="$BUILD_ROOT/android-ndk-${NDK_VERSION}/toolchains/llvm/prebuilt/linux-x86_64"
PREFIX="$BUILD_ROOT/prefix"
export ANDROID_NDK_ROOT="$BUILD_ROOT/android-ndk-${NDK_VERSION}"
export PATH="$TOOLCHAIN/bin:$PATH"

cd "$BUILD_ROOT/openssl-${OPENSSL_VERSION}"
./Configure "$OPENSSL_TARGET" -D__ANDROID_API__="$ANDROID_API" no-shared no-tests no-module \
  --prefix="$PREFIX" --openssldir=/system/etc/security
make -j"$JOBS"
make install_sw

cd "$BUILD_ROOT/curl-${CURL_VERSION}"
export CC="${TARGET_TRIPLE}${ANDROID_API}-clang" AR=llvm-ar AS=llvm-as LD=ld.lld
export RANLIB=llvm-ranlib STRIP=llvm-strip
export CPPFLAGS="-I$PREFIX/include" LDFLAGS="-static -L$PREFIX/lib"
export PKG_CONFIG_LIBDIR="$PREFIX/lib/pkgconfig" PKG_CONFIG_PATH=
ac_cv_func_memset_explicit=no ./configure \
  --host="$TARGET_TRIPLE" --disable-shared --enable-static \
  --with-openssl="$PREFIX" --without-ca-bundle \
  --with-ca-path=/system/etc/security/cacerts \
  --without-libpsl --without-libidn2 --without-zstd --without-brotli \
  --without-libssh2 --without-nghttp2 --without-nghttp3 --without-ngtcp2 \
  --without-quiche --disable-ldap --disable-ldaps --disable-rtsp --disable-dict \
  --disable-telnet --disable-tftp --disable-pop3 --disable-imap --disable-smb \
  --disable-smtp --disable-gopher --disable-mqtt --disable-manual --disable-docs \
  --disable-debug --enable-threaded-resolver
make -j"$JOBS"
llvm-strip src/curl
mkdir -p "$PROJECT_ROOT/assets/android/$ANDROID_ABI"
install -m 0755 src/curl "$PROJECT_ROOT/assets/android/$ANDROID_ABI/curl"
(cd "$PROJECT_ROOT/assets/android/$ANDROID_ABI" && sha256sum curl > curl.sha256)
cat "$PROJECT_ROOT/assets/android/$ANDROID_ABI/curl.sha256"
