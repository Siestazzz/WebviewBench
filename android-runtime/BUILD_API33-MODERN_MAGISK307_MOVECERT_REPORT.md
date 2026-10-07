# api33-modern rooted AVD build report

- Generated: 2026-08-23T14:34:53Z
- API: 33
- ABI: x86_64
- System image: system-images;android-33;google_apis;x86_64
- System image revision: 5 (official archived revision with ARM64 native bridge)
- System image archive SHA-256: e18f575d02e71d8ffaf61c4e5454adab7e4cbec1362043476623501bace4dfdb
- Runtime ABI list: x86_64,arm64-v8a
- Native bridge: libndk_translation.so
- Magisk: 30.7
- MoveCertificate: 1.5.8
- rootAVD: 613caa44371f85e1a461bc030e07ddc2d71afe32
- Published base: /home/d3008/phy/workspace/WebViewGPT/WebViewBench/android-runtime/avds/base/webviewbench_api33_modern_base.avd
- Source lock: /home/d3008/phy/workspace/WebViewGPT/WebViewBench/android-runtime/sources.api33-modern.magisk307-cert.lock.json
- Work logs: /HDD/d3008/webviewbench-api33-magisk307-cert/logs

The base inherits the active WebViewBench Pixel 4 configuration and passed the
runtime, certificate injection/removal, SELinux, WebView, cold-boot and Quick
Boot checks recorded in the source lock.

The current revision 17 image was rejected before publication because it only
advertises `x86_64`. Official revision 5 was selected because its unmodified
image supplies `libndk_translation.so` and advertises `arm64-v8a`; the rejected
revision is preserved under the API33 build work directory.

An independent `wvb-api33-base-smoke` instance passed cold boot and then loaded
the `default_boot` Quick Boot snapshot while retaining Magisk 30.7, UID 0 shell
root, MoveCertificate 1.5.8 and SELinux Enforcing.
