#!/usr/bin/env bash
set -euo pipefail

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

curl -fL --retry 3 -o "$BUILD_ROOT/ndk.zip" \
  "https://dl.google.com/android/repository/android-ndk-${NDK_VERSION}-linux.zip"
curl -fL --retry 3 -o "$BUILD_ROOT/openssl.tar.gz" \
  "https://github.com/openssl/openssl/releases/download/openssl-${OPENSSL_VERSION}/openssl-${OPENSSL_VERSION}.tar.gz"
curl -fL --retry 3 -o "$BUILD_ROOT/curl.tar.xz" \
  "https://curl.se/download/curl-${CURL_VERSION}.tar.xz"

printf '%s  %s\n' "$NDK_SHA1" "$BUILD_ROOT/ndk.zip" | sha1sum -c -
printf '%s  %s\n' "$OPENSSL_SHA256" "$BUILD_ROOT/openssl.tar.gz" | sha256sum -c -
printf '%s  %s\n' "$CURL_SHA256" "$BUILD_ROOT/curl.tar.xz" | sha256sum -c -

if command -v unzip >/dev/null; then
  unzip -q "$BUILD_ROOT/ndk.zip" -d "$BUILD_ROOT"
else
  7z x -y -o"$BUILD_ROOT" "$BUILD_ROOT/ndk.zip" >/dev/null
fi
tar -xf "$BUILD_ROOT/openssl.tar.gz" -C "$BUILD_ROOT"
tar -xf "$BUILD_ROOT/curl.tar.xz" -C "$BUILD_ROOT"

TOOLCHAIN="$BUILD_ROOT/android-ndk-${NDK_VERSION}/toolchains/llvm/prebuilt/linux-x86_64"
PREFIX="$BUILD_ROOT/prefix"
export ANDROID_NDK_ROOT="$BUILD_ROOT/android-ndk-${NDK_VERSION}"
export PATH="$TOOLCHAIN/bin:$PATH"

cd "$BUILD_ROOT/openssl-${OPENSSL_VERSION}"
./Configure android-x86_64 -D__ANDROID_API__=31 no-shared no-tests no-module \
  --prefix="$PREFIX" --openssldir=/system/etc/security
make -j"$JOBS"
make install_sw

cd "$BUILD_ROOT/curl-${CURL_VERSION}"
export CC=x86_64-linux-android31-clang AR=llvm-ar AS=llvm-as LD=ld.lld
export RANLIB=llvm-ranlib STRIP=llvm-strip
export CPPFLAGS="-I$PREFIX/include" LDFLAGS="-static -L$PREFIX/lib"
export PKG_CONFIG_LIBDIR="$PREFIX/lib/pkgconfig" PKG_CONFIG_PATH=
ac_cv_func_memset_explicit=no ./configure \
  --host=x86_64-linux-android --disable-shared --enable-static \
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
install -m 0755 src/curl "$PROJECT_ROOT/assets/android/x86_64/curl"
sha256sum "$PROJECT_ROOT/assets/android/x86_64/curl"
