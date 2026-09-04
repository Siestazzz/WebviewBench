# Android emulator curl asset

`curl` is an Android x86_64/Bionic build produced with
`android-benchmark/scripts/build-android-curl.sh`.

- Android target: API 31, x86_64, NDK r27c
- curl: 8.21.0
- TLS: statically linked OpenSSL 3.5.7
- Android dependencies: `libc.so`, `libdl.so`, and `libz.so`
- ELF interpreter: `/system/bin/linker64`
- Default CA path: `/system/etc/security/cacerts`
- SHA-256: `4b9a4b09695fba118c2c4dc6b983d754b1bf65efc5ca4812df8f6440405645c5`

The benchmark installs the executable as `/system/bin/curl.bin`. `/system/bin/curl`
preloads Android's `libnetd_client` resolver hooks and sends curl traffic to
`127.0.0.1:19000`; the host restores an
`adb reverse` mapping from that device-local port to the run's isolated service proxy
after every observed boot or adbd restart. The Bionic resolver obtains DNS through
Android rather than reading a Linux `/etc/resolv.conf`.
