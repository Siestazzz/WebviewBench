# Rooted compatibility APK retest report

Date: 2026-08-23

## Outcome

- 17/17 general samples installed with their required complete APK/split set.
- 15/17 reached a stable, interactive UI for 60 seconds.
- `com.ss.android.article.video` installed normally on API30 but both cold
  starts ended in `FATAL EXCEPTION` followed by `SIGABRT`.
- `com.opera.browser` installed normally on API30; after handling the Android
  compatibility and permission-review dialogs, both cold starts ended in
  `SIGSEGV`.
- The three vendor-framework packages remain hard installation exceptions:
  `touchwiz`, `micloud-sdk`, and `com.samsung.device` are unavailable. No stub
  framework, manifest deletion, resigning, or other sample alteration was used.

## Formal AVD allocation

- `wvb-avd-11` / `api30-compat`: 10 samples, preserved with installed apps.
- `wvb-avd-12` / `api30-compat`: 1 sample, preserved with installed app.
- `wvb-avd-13` / `api33-modern`: 6 samples, preserved with installed apps.

All three formal instances were restarted after testing. Cold boot and Quick
Boot retained their assigned packages, Magisk 30.7, shell UID 0 root, and
MoveCertificate 1.5.8. The API33 instance's first generated snapshot had an
incomplete cache/GPU state; it was isolated under the API33 work directory and
recreated with the same explicit `swiftshader_indirect` option used by the base
verification. The replacement loaded `default_boot` successfully.

Every split set was checked using the manifest's exact `split=` value, common
package/version/signature, and post-install `pm path` count. No install failure
was retried as base-only.

## Rejected legacy fallbacks

The plan's conditional legacy fallback was evaluated but not used:

- API28 was not published because the pinned rootAVD project explicitly marks
  Pie as unsupported and Magisk 30.7 did not initialize.
- API29 x86 rooted successfully, but the current official image exposed only
  `x86` at runtime and therefore failed the required ARMv7 ABI gate.

Using either staging image would have violated the requirement that all fallback
images pass the same root, module, ABI, SELinux and certificate gates.

## Evidence and CSV

- Runtime evidence: `android-benchmark/.state/manual-apk-validation/compat-retest-20260823T142000Z`
- API28 rejected build logs: `/HDD/d3008/webviewbench-api28-magisk307-cert/logs`
- API29 rejected build logs: `/HDD/d3008/webviewbench-api29-magisk307-cert/logs`
- Replaced API33 snapshot archive: `/HDD/d3008/webviewbench-api33-magisk307-cert/rejected-formal-snapshots/wvb-avd-13-20260823T153600Z`
- CSV backup: `files/metadata/AVD_App安装结果表.csv.backup-20260823T151446Z`

Final CSV validation: 97 data rows, 11 columns per row, continuous global
sequence 1–97, 93 ordinary installation successes, 1 existing resign success,
3 vendor-framework failures, and no `成功(base-only)` entries.
