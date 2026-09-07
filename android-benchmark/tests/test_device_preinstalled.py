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

    def expected_analysis_apk_sha256(self, metadata: dict) -> str:
        return "a" * 64


def test_preinstalled_app_is_verified_without_installing() -> None:
    backend = HostEmulatorBackend.__new__(HostEmulatorBackend)
    calls: list[tuple[str, ...]] = []

    def adb(device, *args: str, check: bool = False):
        calls.append(args)
        if args[:3] == ("shell", "pm", "path"):
            stdout = "package:/data/app/example/base.apk\n"
        elif args[:3] == ("shell", "dumpsys", "package"):
            stdout = "  versionName=1.2.3\n"
        elif args[:2] == ("shell", "sha256sum"):
            stdout = f"{'a' * 64}  /data/app/example/base.apk\n"
        else:
            raise AssertionError(args)
        return subprocess.CompletedProcess(args, 0, stdout, "")

    backend.adb = adb
    result = backend.verify_preinstalled_app(SimpleNamespace(), FakeTask())
    assert result["sha256"] == "a" * 64
    assert all("install" not in call for call in calls)
    source = inspect.getsource(HostEmulatorBackend.allocate)
    assert 'if task.app_source == "preinstalled"' in source
    assert "elif task.apk" in source


def test_split_preinstalled_app_matches_analysis_apk() -> None:
    backend = HostEmulatorBackend.__new__(HostEmulatorBackend)

    def adb(device, *args: str, check: bool = False):
        if args[:3] == ("shell", "pm", "path"):
            stdout = (
                "package:/data/app/example/base.apk\n"
                "package:/data/app/example/split_config.arm64_v8a.apk\n"
            )
        elif args[:3] == ("shell", "dumpsys", "package"):
            stdout = "  versionName=1.2.3\n"
        elif args[:2] == ("shell", "sha256sum"):
            digest = "a" * 64 if args[2].endswith("base.apk") else "b" * 64
            stdout = f"{digest}  {args[2]}\n"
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
