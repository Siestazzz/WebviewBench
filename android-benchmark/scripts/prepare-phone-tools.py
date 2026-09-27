#!/usr/bin/env python3
"""Install pinned tools on one explicitly selected ARM64 phone; never restart ADB.

Does not reboot automatically. Reboot the selected phone once after installation,
then reconnect (wireless debugging may change ports) and use --verify.
"""
import argparse
import hashlib
from pathlib import Path
import subprocess
import shlex
import zipfile

ROOT = Path(__file__).resolve().parents[1]
MOVE_SHA256 = "a120b45630b1b94975060d0ef4a35f4219860ab7b42d62302c6615ce33ae1fbb"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--move-certificate", type=Path)
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    if args.serial.startswith("emulator-"):
        parser.error("This installer is for physical phones only")

    def adb(*words):
        result = subprocess.run(["adb", "-s", args.serial, *words], check=True,
                                capture_output=True, text=True, timeout=120)
        return result.stdout.strip()

    def root(command):
        return adb("shell", "su", "-c", shlex.quote(command))

    if adb("get-state") != "device":
        raise RuntimeError("Device is not ready")
    if adb("shell", "getprop", "ro.kernel.qemu") == "1":
        raise RuntimeError("Refusing to install on an emulator")
    if int(adb("shell", "getprop", "ro.build.version.sdk")) < 29:
        raise RuntimeError("curl requires Android 10 / API 29 or newer")
    if "arm64-v8a" not in adb("shell", "getprop", "ro.product.cpu.abilist"):
        raise RuntimeError("An ARM64 phone is required")
    if not root("magisk -v"):
        raise RuntimeError("This module installer requires Magisk")
    if "uid=0(root)" not in root("id"):
        raise RuntimeError("Non-interactive root is required")

    binary = ROOT / "assets/android/arm64-v8a/curl"
    wrapper = ROOT / "assets/android/x86_64/curl-wrapper"
    expected = (ROOT / "assets/android/arm64-v8a/curl.sha256").read_text().split()[0]
    actual = hashlib.sha256(binary.read_bytes()).hexdigest()
    if actual != expected:
        raise RuntimeError("ARM64 curl checksum mismatch")

    if args.verify:
        prop = root("cat /data/adb/modules/MoveCertificate/module.prop")
        if "version=v1.5.8" not in prop.splitlines():
            raise RuntimeError("MoveCertificate version mismatch")
        for name in ("MoveCertificate", "webviewbench_curl"):
            root(f"test ! -e /data/adb/modules/{name}/disable && test ! -e /data/adb/modules/{name}/remove")
        remote = adb("shell", "sha256sum", "/system/bin/curl.bin").split()[0]
        if remote != expected:
            raise RuntimeError("Installed curl checksum mismatch")
        if adb("shell", "sha256sum", "/system/bin/curl").split()[0] != hashlib.sha256(wrapper.read_bytes()).hexdigest():
            raise RuntimeError("Installed wrapper checksum mismatch")
        version = adb("shell", "curl", "--version")
        if not version.startswith("curl 8.21.0 "):
            raise RuntimeError("Unexpected curl version")
        root("test -d /data/local/tmp/cert")
        print(prop)
        print(version)
        print("Verified installed modules and curl. CA trust/network routing are not configured by this tool.")
        return

    if not args.move_certificate:
        parser.error("--move-certificate ZIP is required for installation")
    if hashlib.sha256(args.move_certificate.read_bytes()).hexdigest() != MOVE_SHA256:
        raise RuntimeError("MoveCertificate ZIP checksum mismatch")
    output = ROOT / ".state/phone-setup"
    output.mkdir(parents=True, exist_ok=True)
    module = output / "webviewbench-curl-arm64.zip"
    with zipfile.ZipFile(module, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("META-INF/com/google/android/update-binary",
                         '#!/sbin/sh\numask 022\nOUTFD=$2\nZIPFILE=$3\n. /data/adb/magisk/util_functions.sh\ninstall_module\nexit 0\n')
        archive.writestr("META-INF/com/google/android/updater-script", "#MAGISK\n")
        archive.writestr("module.prop", "id=webviewbench_curl\nname=WebViewBench curl\nversion=8.21.0\nversionCode=82100\nauthor=WebViewBench\ndescription=Android ARM64 curl for benchmark devices\n")
        archive.writestr("customize.sh", 'SKIPUNZIP=0\nset_perm "$MODPATH/system/bin/curl.bin" 0 0 0755\nset_perm "$MODPATH/system/bin/curl" 0 0 0755\n')
        archive.writestr("system/bin/curl.bin", binary.read_bytes())
        archive.writestr("system/bin/curl", wrapper.read_bytes())
    staging = "/data/local/tmp/webviewbench-tools-setup"
    adb("shell", "mkdir", "-p", staging)
    for local in (args.move_certificate, module):
        if not all(c.isalnum() or c in "._-" for c in local.name):
            raise RuntimeError("Unsupported module filename")
        remote = staging + "/" + local.name
        adb("push", str(local), remote)
        if adb("shell", "sha256sum", remote).split()[0] != hashlib.sha256(local.read_bytes()).hexdigest():
            raise RuntimeError("Uploaded module checksum mismatch")
        print(root(f"magisk --install-module {remote}"))
        adb("shell", "rm", remote)
    adb("shell", "rmdir", staging)
    print("Installed. Reboot ONLY the selected phone, reconnect, then run --verify.")


if __name__ == "__main__":
    main()
