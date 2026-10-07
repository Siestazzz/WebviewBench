from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path

import docker

from .run_names import resource_id
from .ports import ensure_ports_free
from .config import Settings
from .models import DeviceRecord, TaskManifest


class DeviceError(RuntimeError):
    pass


CURL_SHA256 = "4b9a4b09695fba118c2c4dc6b983d754b1bf65efc5ca4812df8f6440405645c5"
DEVICE_PROXY_PORT = 19000


from .domain_routing import DomainRoutingMixin


class HostEmulatorBackend(DomainRoutingMixin):
    """Runs emulators on the host while keeping every run on a private ADB server."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.docker = docker.from_env(timeout=300)
        self.base_home = settings.state_root / "base-avd"
        self._base_lock = threading.Lock()

    def prepare_base(self) -> None:
        with self._base_lock:
            self._prepare_base_locked()

    def _prepare_base_locked(self) -> None:
        avd_dir = self.base_home / f"{self.settings.base_avd_name}.avd"
        if (avd_dir / "config.ini").is_file():
            return
        self.base_home.mkdir(parents=True, exist_ok=True)
        env = self._android_env(self.base_home)
        command = [
            str(self.settings.avdmanager),
            "create",
            "avd",
            "--force",
            "--name",
            self.settings.base_avd_name,
            "--package",
            "system-images;android-31;google_apis;x86_64",
            "--device",
            "pixel_4",
        ]
        result = subprocess.run(command, input="no\n", text=True, env=env, capture_output=True)
        if result.returncode:
            raise DeviceError(f"avdmanager failed: {result.stderr.strip()}")
        with (avd_dir / "config.ini").open("a", encoding="utf-8") as handle:
            handle.write(
                "\ndisk.dataPartition.size=4G\n"
                "fastboot.forceColdBoot=yes\nfastboot.forceFastBoot=no\n"
                "hw.cpu.ncore=4\nhw.ramSize=4096\n"
                "hw.gpu.enabled=yes\nhw.gpu.mode=swiftshader_indirect\n"
                "hw.lcd.width=720\nhw.lcd.height=1280\nhw.lcd.density=320\n"
                "showDeviceFrame=no\n"
            )

    def create_network(self, run_id: str) -> tuple[str, str]:
        name = f"wvb-{resource_id(run_id, 12)}"
        try:
            network = self.docker.networks.get(name)
        except docker.errors.NotFound:
            network = self.docker.networks.create(
                name,
                driver="bridge",
                internal=True,
                labels={"webviewbench.run_id": run_id},
            )
        network.reload()
        configs = network.attrs.get("IPAM", {}).get("Config", [])
        gateway = next((item.get("Gateway") for item in configs if item.get("Gateway")), None)
        if not gateway:
            raise DeviceError(f"Docker did not assign a gateway to {name}")
        return name, str(gateway)

    def allocate(self, run_id: str, generation: int, slot: int, task: TaskManifest) -> DeviceRecord:
        run_root = self.settings.state_root / "runs" / run_id
        device_root = run_root / "devices" / f"device-{generation}"
        avd_home = device_root / "avd"
        logs = device_root / "logs"
        avd_home.mkdir(parents=True, exist_ok=False)
        logs.mkdir(parents=True)

        avd_name = f"wvb_{resource_id(run_id, 8)}_{generation}"
        if task.app_source == "preinstalled":
            source_dir = self._preinstalled_avd_source(task)
        else:
            self.prepare_base()
            source_dir = self.base_home / f"{self.settings.base_avd_name}.avd"
        target_dir = avd_home / f"{avd_name}.avd"
        self._clone_avd(source_dir, target_dir)
        (avd_home / f"{avd_name}.ini").write_text(
            f"avd.ini.encoding=UTF-8\npath={target_dir}\npath.rel=avd/{avd_name}.avd\ntarget=android-31\n",
            encoding="utf-8",
        )
        self._rewrite_avd_identity(target_dir / "config.ini", avd_name)
        self._rewrite_avd_runtime_paths(target_dir, avd_home)
        system_image_dir = self._system_image_dir(target_dir / "config.ini")

        emulator_port = self.settings.emulator_port_base + slot * 2
        adb_server_port = self.settings.adb_server_port_base + slot
        ensure_ports_free([emulator_port, emulator_port + 1, adb_server_port])
        serial = f"emulator-{emulator_port}"
        env = self._android_env(avd_home)
        env["ADB_SERVER_PORT"] = str(adb_server_port)
        env["ANDROID_ADB_SERVER_PORT"] = str(adb_server_port)
        self._adb(adb_server_port, "start-server", check=True)

        stdout = (logs / "emulator.stdout.log").open("wb")
        stderr = (logs / "emulator.stderr.log").open("wb")
        process = subprocess.Popen(
            [
                str(self.settings.emulator),
                "-avd",
                avd_name,
                "-sysdir",
                str(system_image_dir),
                "-port",
                str(emulator_port),
                "-no-window",
                "-no-audio",
                "-no-boot-anim",
                "-no-snapshot",
                "-no-snapshot-save",
                # Keep Wi-Fi inside this emulator. A shared netsimd child can
                # lose its hostapd when another emulator's process group exits.
                "-feature",
                "-WiFiPacketStream",
                "-gpu",
                "swiftshader_indirect",
                "-camera-back",
                "none",
                "-camera-front",
                "none",
            ],
            env=env,
            stdout=stdout,
            stderr=stderr,
            start_new_session=True,
        )
        stdout.close()
        stderr.close()

        network_name, gateway = self.create_network(run_id)
        proxy_log = (logs / "adb-proxy.log").open("wb")
        proxy = subprocess.Popen(
            [
                sys.executable,
                str(Path(__file__).with_name("adb_proxy.py")),
                "--listen-host",
                gateway,
                "--listen-port",
                "5037",
                "--target-port",
                str(adb_server_port),
                "--serial",
                serial,
            ],
            stdout=proxy_log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        proxy_log.close()
        record = DeviceRecord(
            run_id=run_id,
            generation=generation,
            slot=slot,
            avd_name=avd_name,
            serial=serial,
            emulator_port=emulator_port,
            adb_server_port=adb_server_port,
            emulator_pid=process.pid,
            adb_proxy_pid=proxy.pid,
            docker_network=network_name,
            docker_gateway=gateway,
            work_dir=str(device_root),
        )
        (device_root / "device.json").write_text(json.dumps(record.asdict(), indent=2), encoding="utf-8")
        try:
            self.wait_ready(record)
            self._install_curl(record)
            if task.app_source == "preinstalled":
                self.verify_preinstalled_app(record, task)
            elif task.apk:
                self._adb(adb_server_port, "-s", serial, "install", "-r", str(task.apk), check=True)
            record.ready = True
            (device_root / "device.json").write_text(json.dumps(record.asdict(), indent=2), encoding="utf-8")
            return record
        except Exception:
            self.destroy(record)
            self.remove_network(record.docker_network)
            raise

    def wait_ready(self, device: DeviceRecord) -> None:
        deadline = time.monotonic() + self.settings.boot_timeout_seconds
        booted = False
        next_wifi_reconnect = 0.0
        while time.monotonic() < deadline:
            if not self._pid_alive(device.emulator_pid):
                raise DeviceError(f"emulator exited before boot: {device.serial}")
            state = self._adb(device.adb_server_port, "-s", device.serial, "get-state")
            completed = self._adb(
                device.adb_server_port, "-s", device.serial, "shell", "getprop", "sys.boot_completed"
            )
            if state.stdout.strip() == "device" and completed.stdout.strip() == "1":
                booted = True
                connectivity = self._adb(
                    device.adb_server_port, "-s", device.serial,
                    "shell", "dumpsys", "connectivity",
                )
                # Boot completion can precede Wi-Fi association. Do not hand an
                # offline device to an agent that relies on Android's network state.
                if re.search(r"Active default network:\s*\d+", connectivity.stdout):
                    self.configure_reverse_proxy(device)
                    return
                if time.monotonic() >= next_wifi_reconnect:
                    # A cloned template may remember AndroidWifi as permanently
                    # disabled after failed Internet validation. Explicitly select
                    # the emulator AP periodically: Android can disable it again
                    # while booting without Internet. Never change the template.
                    self._adb(device.adb_server_port, "-s", device.serial, "shell", "svc", "wifi", "enable")
                    self._adb(
                        device.adb_server_port, "-s", device.serial,
                        # Android 13 restricts connect-network to root; adbd
                        # remains the unprivileged shell for the agent.
                        "shell", "su", "-c", "cmd wifi connect-network AndroidWifi open",
                    )
                    next_wifi_reconnect = time.monotonic() + 15
            time.sleep(2)
        if booted:
            raise DeviceError(f"timed out waiting for default network on {device.serial}")
        raise DeviceError(f"timed out waiting for {device.serial}")

    def _install_curl(self, device: DeviceRecord) -> None:
        local = self.settings.project_root / "assets" / "android" / "x86_64" / "curl"
        wrapper = local.with_name("curl-wrapper")
        if not local.is_file():
            raise DeviceError(f"Android curl asset not found: {local}")
        if not wrapper.is_file():
            raise DeviceError(f"Android curl wrapper not found: {wrapper}")
        actual_hash = hashlib.sha256(local.read_bytes()).hexdigest()
        if actual_hash != CURL_SHA256:
            raise DeviceError(
                f"Android curl asset checksum mismatch: expected {CURL_SHA256}, got {actual_hash}"
            )

        magisk = self.adb(device, "shell", "magisk", "-v", check=True).stdout.strip()
        if not magisk.startswith("30.7:"):
            raise DeviceError(f"unexpected Magisk version while installing curl: {magisk}")
        module_zip = Path(device.work_dir) / "webviewbench-curl-module.zip"
        update_binary = (
            "#!/sbin/sh\n\n"
            "umask 022\n"
            "OUTFD=$2\n"
            "ZIPFILE=$3\n"
            ". /data/adb/magisk/util_functions.sh\n"
            "install_module\n"
            "exit 0\n"
        )
        customize = (
            "SKIPUNZIP=0\n"
            "set_perm \"$MODPATH/system/bin/curl.bin\" 0 0 0755\n"
            "set_perm \"$MODPATH/system/bin/curl\" 0 0 0755\n"
        )
        module_prop = (
            "id=webviewbench_curl\n"
            "name=WebViewBench curl\n"
            "version=8.21.0\n"
            "versionCode=82100\n"
            "author=WebViewBench\n"
            "description=Systemless Android curl for benchmark devices\n"
        )
        with zipfile.ZipFile(module_zip, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("META-INF/com/google/android/update-binary", update_binary)
            archive.writestr("META-INF/com/google/android/updater-script", "#MAGISK\n")
            archive.writestr("customize.sh", customize)
            archive.writestr("module.prop", module_prop)
            archive.writestr("system/bin/curl.bin", local.read_bytes())
            archive.writestr("system/bin/curl", wrapper.read_bytes())

        staging = "/data/local/tmp/webviewbench-curl-module.zip"
        module = "/data/adb/modules/webviewbench_curl"
        binary_remote = "/system/bin/curl.bin"
        wrapper_remote = "/system/bin/curl"
        self.adb(device, "push", str(module_zip), staging, check=True)
        self.adb(
            device, "shell", "su", "-c", f"magisk --install-module {staging}", check=True
        )
        self.adb(device, "shell", "su", "-c", f"rm -f {staging}; sync", check=True)
        self.adb(device, "reboot", check=True)
        self.wait_ready(device)

        identity = self.adb(device, "shell", "id", check=True).stdout
        if "uid=2000(shell)" not in identity:
            raise DeviceError(f"curl install left adbd with unexpected identity: {identity.strip()}")
        self.adb(
            device, "shell", "su", "-c", f"test -f {module}/module.prop", check=True
        )
        remote_hash = self.adb(device, "shell", "sha256sum", binary_remote, check=True)
        if remote_hash.stdout.split(maxsplit=1)[0] != CURL_SHA256:
            raise DeviceError("installed Android curl checksum mismatch")
        version = self.adb(device, "shell", wrapper_remote, "--version", check=True)
        if not version.stdout.startswith("curl 8.21.0 "):
            raise DeviceError(f"installed Android curl failed its version check: {version.stdout.strip()}")

    def configure_reverse_proxy(self, device: DeviceRecord) -> None:
        """Restore the per-device localhost route after each adbd restart or reboot."""
        device_port = DEVICE_PROXY_PORT
        host_port = self.settings.service_proxy_port_base + device.slot
        reverse = self.adb(
            device,
            "reverse",
            f"tcp:{device_port}",
            f"tcp:{host_port}",
        )
        if reverse.returncode:
            detail = (reverse.stdout + reverse.stderr).strip()
            raise DeviceError(f"failed to configure adb reverse proxy: {detail}")
        self.adb(
            device,
            "shell",
            "settings",
            "put",
            "global",
            "http_proxy",
            f"127.0.0.1:{device_port}",
            check=True,
        )
        self.adb(
            device,
            "shell",
            "settings",
            "put",
            "global",
            "global_http_proxy_exclusion_list",
            "localhost,127.0.0.1,::1",
            check=True,
        )

    def destroy(self, device: DeviceRecord) -> None:
        self._adb(device.adb_server_port, "-s", device.serial, "emu", "kill")
        for pid in (device.adb_proxy_pid, device.emulator_pid):
            self._terminate_group(pid)
        self._adb(device.adb_server_port, "kill-server")
        self._remove_avd_storage(device)

    def revoke_agent_access(self, device: DeviceRecord) -> None:
        """Stop only the run-facing ADB proxy; the host grader keeps direct ADB access."""
        self._terminate_group(device.adb_proxy_pid)

    def grant_grader_access(self, device: DeviceRecord) -> None:
        """Create a fresh run-scoped ADB gateway after the test-agent container is gone."""
        logs = Path(device.work_dir) / "logs"
        proxy_log = (logs / "grader-adb-proxy.log").open("wb")
        proxy = subprocess.Popen(
            [
                sys.executable,
                str(Path(__file__).with_name("adb_proxy.py")),
                "--listen-host", device.docker_gateway,
                "--listen-port", "5037",
                "--target-port", str(device.adb_server_port),
                "--serial", device.serial,
            ],
            stdout=proxy_log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        proxy_log.close()
        time.sleep(0.2)
        if proxy.poll() is not None:
            raise DeviceError("hidden grader ADB gateway failed to start")
        device.adb_proxy_pid = proxy.pid
        (Path(device.work_dir) / "device.json").write_text(
            json.dumps(device.asdict(), indent=2), encoding="utf-8"
        )

    def verify_preinstalled_app(self, device: DeviceRecord, task: TaskManifest) -> dict[str, str]:
        metadata = task.load_metadata()
        package_name = str(metadata["package_name"])
        device.package_name = package_name
        expected_version = str(metadata["version"])
        paths = self.adb(device, "shell", "pm", "path", package_name, check=True).stdout.splitlines()
        apk_paths = [
            line.removeprefix("package:").strip()
            for line in paths
            if line.startswith("package:")
        ]
        if not apk_paths:
            raise DeviceError("preinstalled benchmark app is not installed")
        package_dump = self.adb(device, "shell", "dumpsys", "package", package_name, check=True).stdout
        versions = [
            line.split("=", 1)[1].strip()
            for line in package_dump.splitlines()
            if line.strip().startswith("versionName=")
        ]
        if expected_version not in versions:
            raise DeviceError("preinstalled benchmark app version does not match hidden metadata")
        return {
            "package": package_name,
            "version": expected_version,
            "path": apk_paths[0],
        }

    def _preinstalled_avd_source(self, task: TaskManifest) -> Path:
        if task.preinstalled_avd is None:
            raise DeviceError("preinstalled task does not define a preinstalled_avd path")
        source = task.preinstalled_avd.resolve()
        if source.suffix != ".avd":
            raise DeviceError(f"preinstalled AVD path must end in .avd: {source}")
        if not (source / "config.ini").is_file():
            raise DeviceError(f"preinstalled AVD template not found: {source}")
        return source

    def _clone_avd(self, source: Path, target: Path) -> None:
        """Clone an AVD without copying multi-gigabyte writable/snapshot layers."""
        reflink = subprocess.run(
            ["cp", "-a", "--reflink=always", "--sparse=always", str(source), str(target)],
            capture_output=True,
            text=True,
        )
        if reflink.returncode == 0:
            return

        shutil.rmtree(target, ignore_errors=True)

        copied = subprocess.run(
            [
                "rsync",
                "-a",
                "--sparse",
                "--exclude=*.qcow2",
                "--exclude=/snapshots/",
                f"{source}/",
                f"{target}/",
            ],
            capture_output=True,
            text=True,
        )
        if copied.returncode:
            raise DeviceError(f"failed to clone AVD files: {copied.stderr.strip()}")

        qemu_img = self.settings.emulator.parent / "qemu-img"
        if not qemu_img.is_file():
            raise DeviceError(f"qemu-img not found beside emulator: {qemu_img}")
        for source_overlay in sorted(source.glob("*.qcow2")):
            target_overlay = target / source_overlay.name
            overlay = subprocess.run(
                [
                    str(qemu_img),
                    "create",
                    "-f",
                    "qcow2",
                    "-F",
                    "qcow2",
                    "-b",
                    str(source_overlay.resolve()),
                    str(target_overlay),
                ],
                capture_output=True,
                text=True,
            )
            if overlay.returncode:
                raise DeviceError(
                    f"failed to create AVD overlay {source_overlay.name}: "
                    f"{overlay.stderr.strip()}"
                )

    def remove_network(self, name: str) -> None:
        try:
            self.docker.networks.get(name).remove()
        except (docker.errors.NotFound, docker.errors.APIError):
            pass

    def adb(self, device: DeviceRecord, *args: str, check: bool = False) -> subprocess.CompletedProcess[str]:
        return self._adb(device.adb_server_port, "-s", device.serial, *args, check=check)

    def _adb(self, port: int, *args: str, check: bool = False) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(self.settings.adb), "-P", str(port), *args],
            text=True,
            errors="replace",
            capture_output=True,
            check=check,
        )

    def _android_env(self, avd_home: Path) -> dict[str, str]:
        env = os.environ.copy()
        env.update(
            {
                "ANDROID_HOME": str(self.settings.android_sdk_root),
                "ANDROID_SDK_ROOT": str(self.settings.android_sdk_root),
                "ANDROID_AVD_HOME": str(avd_home),
                "ANDROID_USER_HOME": str(self.settings.state_root / "android-user"),
            }
        )
        return env

    def _remove_avd_storage(self, device: DeviceRecord) -> None:
        device_root = Path(device.work_dir).resolve()
        runs_root = (self.settings.state_root / "runs").resolve()
        if runs_root not in device_root.parents:
            raise DeviceError(f"refusing to clean device outside run storage: {device_root}")
        shutil.rmtree(device_root / "avd", ignore_errors=True)

    @staticmethod
    def _rewrite_avd_identity(config: Path, avd_name: str) -> None:
        lines = config.read_text(encoding="utf-8").splitlines()
        filtered = [line for line in lines if not line.startswith(("avd.id=", "avd.name="))]
        filtered.extend([f"avd.id={avd_name}", f"avd.name={avd_name}"])
        config.write_text("\n".join(filtered) + "\n", encoding="utf-8")

    @staticmethod
    def _rewrite_avd_runtime_paths(avd_dir: Path, avd_home: Path) -> None:
        hardware = avd_dir / "hardware-qemu.ini"
        if not hardware.is_file():
            return
        local_path_keys = {
            "disk.cachePartition.path",
            "disk.dataPartition.path",
            "disk.encryptionKeyPartition.path",
            "disk.ramdisk.path",
        }
        rewritten = []
        for line in hardware.read_text(encoding="utf-8").splitlines():
            if "=" not in line:
                rewritten.append(line)
                continue
            key, value = (part.strip() for part in line.split("=", 1))
            if key in local_path_keys:
                line = f"{key} = {avd_dir / Path(value).name}"
            elif key == "android.avd.home":
                line = f"{key} = {avd_home}"
            rewritten.append(line)
        hardware.write_text("\n".join(rewritten) + "\n", encoding="utf-8")

    def _system_image_dir(self, config: Path) -> Path:
        value = next(
            (
                line.split("=", 1)[1].strip()
                for line in config.read_text(encoding="utf-8").splitlines()
                if line.startswith("image.sysdir.1") and "=" in line
            ),
            "",
        )
        if not value:
            raise DeviceError(f"AVD config is missing image.sysdir.1: {config}")
        relative = Path(value)
        if relative.is_absolute() or ".." in relative.parts:
            raise DeviceError(f"AVD system image path must be relative: {value}")
        directory = (self.settings.system_image_root / relative).resolve()
        if not (directory / "system.img").is_file():
            raise DeviceError(f"AVD system image is missing: {directory}")
        return directory

    @staticmethod
    def _pid_alive(pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        try:
            state = (Path("/proc") / str(pid) / "stat").read_text(
                encoding="utf-8", errors="replace"
            ).split()[2]
        except (OSError, IndexError):
            return False
        return state != "Z"

    @staticmethod
    def _terminate_group(pid: int) -> None:
        try:
            os.killpg(pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and HostEmulatorBackend._pid_alive(pid):
            time.sleep(0.1)
        if HostEmulatorBackend._pid_alive(pid):
            try:
                os.killpg(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
