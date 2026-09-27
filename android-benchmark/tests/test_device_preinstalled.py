import inspect
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from webviewbench.device import HostEmulatorBackend


class FakeTask:
    app_source = "preinstalled"
    apk = None

    def load_metadata(self) -> dict:
        return {"package_name": "example.app", "version": "1.2.3"}


def test_preinstalled_app_is_verified_without_installing() -> None:
    backend = HostEmulatorBackend.__new__(HostEmulatorBackend)
    calls: list[tuple[str, ...]] = []

    def adb(device, *args: str, check: bool = False):
        calls.append(args)
        if args[:3] == ("shell", "pm", "path"):
            stdout = "package:/data/app/example/base.apk\n"
        elif args[:3] == ("shell", "dumpsys", "package"):
            stdout = "  versionName=1.2.3\n"
        else:
            raise AssertionError(args)
        return subprocess.CompletedProcess(args, 0, stdout, "")

    backend.adb = adb
    result = backend.verify_preinstalled_app(SimpleNamespace(), FakeTask())
    assert "sha256" not in result
    assert all("sha256sum" not in call for call in calls)
    assert all("install" not in call for call in calls)
    source = inspect.getsource(HostEmulatorBackend.allocate)
    assert 'if task.app_source == "preinstalled"' in source
    assert "elif task.apk" in source


def test_split_preinstalled_app_uses_package_path_without_hashing() -> None:
    backend = HostEmulatorBackend.__new__(HostEmulatorBackend)

    def adb(device, *args: str, check: bool = False):
        if args[:3] == ("shell", "pm", "path"):
            stdout = (
                "package:/data/app/example/base.apk\n"
                "package:/data/app/example/split_config.arm64_v8a.apk\n"
            )
        elif args[:3] == ("shell", "dumpsys", "package"):
            stdout = "  versionName=1.2.3\n"
        else:
            raise AssertionError(args)
        return subprocess.CompletedProcess(args, 0, stdout, "")

    backend.adb = adb
    result = backend.verify_preinstalled_app(SimpleNamespace(), FakeTask())
    assert result["path"].endswith("base.apk")


def test_preinstalled_avd_uses_direct_task_path(tmp_path: Path) -> None:
    avd = tmp_path / "wvb-avd-04-test.avd"
    avd.mkdir(parents=True)
    (avd / "config.ini").write_text("avd.id=old\n", encoding="utf-8")
    backend = HostEmulatorBackend.__new__(HostEmulatorBackend)
    task = SimpleNamespace(preinstalled_avd=avd)
    assert backend._preinstalled_avd_source(task) == avd


def test_avd_system_image_is_resolved_from_runtime_root(tmp_path: Path) -> None:
    image = tmp_path / "runtime-sdk/system-images/android-33/google_apis/x86_64"
    image.mkdir(parents=True)
    (image / "system.img").write_bytes(b"image")
    config = tmp_path / "config.ini"
    config.write_text(
        "image.sysdir.1 = system-images/android-33/google_apis/x86_64/\n",
        encoding="utf-8",
    )
    backend = HostEmulatorBackend.__new__(HostEmulatorBackend)
    backend.settings = SimpleNamespace(system_image_root=tmp_path / "runtime-sdk")
    assert backend._system_image_dir(config) == image


def test_pid_alive_rejects_zombie_state(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("webviewbench.device.os.kill", lambda pid, signal: None)
    monkeypatch.setattr(
        "webviewbench.device.Path.read_text",
        lambda self, **kwargs: "123 (qemu-system-x86) Z 1 2 3",
    )
    assert not HostEmulatorBackend._pid_alive(123)


def test_ready_waits_for_default_network(monkeypatch: pytest.MonkeyPatch) -> None:
    backend = HostEmulatorBackend.__new__(HostEmulatorBackend)
    backend.settings = SimpleNamespace(boot_timeout_seconds=300)
    networks = iter(["Active default network: none\n", "Active default network: 100\n"])
    calls = []

    def adb(port, *args):
        if args[-1] == "get-state":
            value = "device\n"
        elif args[-1] == "sys.boot_completed":
            value = "1\n"
        elif args[-3:] == ("svc", "wifi", "enable"):
            calls.append("enabled_wifi")
            value = ""
        elif args[-3:] == ("su", "-c", "cmd wifi connect-network AndroidWifi open"):
            calls.append("connected_wifi")
            value = "Connection initiated\n"
        else:
            assert args[-2:] == ("dumpsys", "connectivity")
            value = next(networks)
        return subprocess.CompletedProcess(args, 0, value, "")

    backend._adb = adb
    backend.configure_reverse_proxy = lambda device: calls.append("configured")
    monkeypatch.setattr(backend, "_pid_alive", lambda pid: True)
    monkeypatch.setattr("webviewbench.device.time.sleep", lambda seconds: calls.append("waited"))
    backend.wait_ready(SimpleNamespace(adb_server_port=15037, serial="emulator-5580", emulator_pid=123))
    assert calls == ["enabled_wifi", "connected_wifi", "waited", "configured"]


def test_ready_reports_offline_device(monkeypatch: pytest.MonkeyPatch) -> None:
    from webviewbench.device import DeviceError

    backend = HostEmulatorBackend.__new__(HostEmulatorBackend)
    backend.settings = SimpleNamespace(boot_timeout_seconds=1)
    clock = iter([0, 0, 0, 0, 2])
    monkeypatch.setattr("webviewbench.device.time.monotonic", lambda: next(clock))
    monkeypatch.setattr("webviewbench.device.time.sleep", lambda seconds: None)
    monkeypatch.setattr(backend, "_pid_alive", lambda pid: True)

    def adb(port, *args):
        value = "device\n" if args[-1] == "get-state" else "1\n" if args[-1] == "sys.boot_completed" else "Active default network: none\n"
        return subprocess.CompletedProcess(args, 0, value, "")

    backend._adb = adb
    backend.configure_reverse_proxy = lambda device: pytest.fail("Offline device must not be handed off")
    with pytest.raises(DeviceError, match="default network"):
        backend.wait_ready(SimpleNamespace(adb_server_port=15037, serial="emulator-5580", emulator_pid=123))


def test_wait_ready_retries_wifi_reconnect_within_boot_budget(monkeypatch):
    from types import SimpleNamespace
    from webviewbench.device import HostEmulatorBackend
    backend = HostEmulatorBackend.__new__(HostEmulatorBackend)
    backend.settings = SimpleNamespace(boot_timeout_seconds=40)
    backend._pid_alive = lambda pid: True
    elapsed = [0.0]
    reconnects = []
    configured = []
    monkeypatch.setattr("webviewbench.device.time.monotonic", lambda: elapsed[0])
    monkeypatch.setattr("webviewbench.device.time.sleep", lambda seconds: elapsed.__setitem__(0, elapsed[0] + seconds))
    def adb(port, *args):
        output = ""
        if args[-1] == "get-state":
            output = "device"
        elif args[-1] == "sys.boot_completed":
            output = "1"
        elif args[-1] == "connectivity":
            output = "Active default network: 100" if len(reconnects) >= 2 else "Active default network: none"
        elif any("connect-network" in arg for arg in args):
            assert args[-3:] == ("su", "-c", "cmd wifi connect-network AndroidWifi open")
            reconnects.append(elapsed[0])
        return SimpleNamespace(stdout=output)
    backend._adb = adb
    backend.configure_reverse_proxy = lambda device: configured.append(True)
    backend.wait_ready(SimpleNamespace(emulator_pid=1, adb_server_port=1, serial="smoke"))
    assert len(reconnects) == 2
    assert reconnects[1] - reconnects[0] >= 15
    assert configured == [True]
