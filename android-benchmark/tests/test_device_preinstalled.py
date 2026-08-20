import inspect
import subprocess
from types import SimpleNamespace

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
