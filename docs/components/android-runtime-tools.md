# Android 12 AVD image builders

Run the relative commands below from the repository's `android-runtime/`
directory.

## Current official image + Magisk 30.7 + MoveCertificate

The active builder keeps the official API 31 Google APIs system, vendor, kernel,
WebView, and native bridge. It only copies and patches the ramdisk locally and
seeds userdata with Magisk v30.7 and MoveCertificate v1.5.8:

```bash
export WVB_ANDROID_CERT_WORK_ROOT=/HDD/d3008/webviewbench-api31-magisk307-cert
./tools/build_api31_magisk307_cert_base.sh
./tools/seed_and_verify_api31_magisk307_cert_base.sh --publish
```

Publication requires exact Magisk/module versions, root, SELinux enforcing,
cold/Quick Boot persistence, and a temporary CA command-line write test. The
test CA is removed and absence is verified before publication. Inputs and
outputs are recorded in `sources.magisk307-cert.lock.json`.

## Archived Houdini builder

This directory builds and verifies a pure-AOSP Android 12/API 31 base AVD with
WSA Houdini and persistent Magisk. It does not compile AOSP and it never writes
to the global Android SDK system-image directory.

The build has two phases:

1. `build_api31_houdini_base.sh` assembles GPT/super/vendor images and extracts
   a local Houdini Magisk module.
2. `seed_and_verify_api31_houdini_base.sh` boots an isolated staging AVD,
   installs Magisk/Houdini, performs cold/quick boot checks, and optionally
   atomically publishes the verified base.

Required pinned inputs:

- Google AOSP CI `aosp-android12-gsi`, target `gsi_x86_64-userdebug`, image zip.
- Matching Google AOSP CI `otatools.zip`.
- Microsoft WSA `2207.40000.8.0 x64` msixbundle.
- Official Magisk v26.4 APK.
- rootAVD commit `613caa44`.

Keep all proprietary/downloaded inputs under
`/HDD/d3008/webviewbench-android12-houdini`; do not copy them into the Git
worktree. The generated `sources.lock.json` records every input and output hash.

Example:

```bash
export WVB_ANDROID_IMAGE_WORK_ROOT=/HDD/d3008/webviewbench-android12-houdini

./tools/build_api31_houdini_base.sh \
  --gsi "$WVB_ANDROID_IMAGE_WORK_ROOT/downloads/gsi_x86_64-img.zip" \
  --otatools "$WVB_ANDROID_IMAGE_WORK_ROOT/downloads/otatools.zip" \
  --wsa "$WVB_ANDROID_IMAGE_WORK_ROOT/downloads/wsa-2207.msixbundle" \
  --magisk "$WVB_ANDROID_IMAGE_WORK_ROOT/downloads/Magisk-v26.4.apk" \
  --rootavd "$WVB_ANDROID_IMAGE_WORK_ROOT/src/rootAVD"

./tools/seed_and_verify_api31_houdini_base.sh \
  --staging-base "$WVB_ANDROID_IMAGE_WORK_ROOT/output/webviewbench_api31_base.avd" \
  --magisk "$WVB_ANDROID_IMAGE_WORK_ROOT/downloads/Magisk-v26.4.apk" \
  --rootavd "$WVB_ANDROID_IMAGE_WORK_ROOT/src/rootAVD" \
  --publish
```

Publication is refused unless API level, AVD-local image paths, dual zygotes,
ABI properties, Houdini, Magisk root, SELinux enforcing, pure-AOSP package
state, AOSP WebView, cold boot, and Quick Boot all pass.
