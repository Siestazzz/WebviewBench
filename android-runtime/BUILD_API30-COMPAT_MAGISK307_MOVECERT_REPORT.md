# api30-compat rooted AVD build report

- Generated: 2026-08-23
- Published base: `avds/base/webviewbench_api30_compat_base.avd`
- Stock base: `avds/base/webviewbench_api30_compat_base.stock.avd`
- System image: `system-images;android-30;google_apis;x86_64`, revision 16
- Runtime ABI list: `x86_64,x86,arm64-v8a,armeabi-v7a,armeabi`
- Magisk: 30.7 (`30.7:MAGISK:R`)
- MoveCertificate: 1.5.8 (`id=MoveCertificate`)
- rootAVD commit: `613caa44371f85e1a461bc030e07ddc2d71afe32`
- Source/output lock: `sources.api30-compat.magisk307-cert.lock.json`
- Build logs: `/HDD/d3008/webviewbench-api30-magisk307-cert/logs`

The base uses the project-local official system/vendor/kernel images without
modification and stores only its patched local ramdisk and seeded userdata. It
passed the exact input hashes, API/image-path checks, 10 GiB data check,
network/DNS, SELinux Enforcing, WebView provider, shell UID 2000 root policy,
temporary DER CA injection/byte comparison/removal, repeated cold boot and
Quick Boot checks.

An independent instance, `wvb-api30-base-smoke`, was created from the published
base. Its second start loaded `default_boot` and retained Magisk 30.7, UID 0
shell root, MoveCertificate 1.5.8 and SELinux Enforcing.
