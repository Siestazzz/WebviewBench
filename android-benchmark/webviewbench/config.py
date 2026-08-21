from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _load_project_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip("'\"")
    return values


@dataclass(frozen=True)
class Settings:
    project_root: Path
    state_root: Path
    android_sdk_root: Path
    max_concurrency: int = 8
    emulator_port_base: int = 5580
    adb_server_port_base: int = 15037
    boot_timeout_seconds: int = 300
    test_agent_image: str = "webviewbench-test-agent:dev"
    judge_image: str = "webviewbench-judge:dev"
    service_proxy_port_base: int = 19000
    base_avd_name: str = "webviewbench_api31_base"
    predecompiled_root: Path = Path(
        "/HDD/d3008/WebViewBench/WebViewBench-predecompiled"
    )

    @property
    def adb(self) -> Path:
        return self.android_sdk_root / "platform-tools" / "adb"

    @property
    def emulator(self) -> Path:
        return self.android_sdk_root / "emulator" / "emulator"

    @property
    def avdmanager(self) -> Path:
        return self.android_sdk_root / "cmdline-tools" / "latest" / "bin" / "avdmanager"

    @property
    def database(self) -> Path:
        return self.state_root / "runs.sqlite3"

    @classmethod
    def load(cls, project_root: Path = PROJECT_ROOT) -> "Settings":
        file_env = _load_project_env(project_root / ".env")

        def get(name: str, default: str) -> str:
            return os.environ.get(name, file_env.get(name, default))

        default_sdk = Path.home() / "phy/workspace/languages/Android/Sdk"
        state_value = Path(get("WEBVIEWBENCH_STATE_ROOT", ".state"))
        if not state_value.is_absolute():
            state_value = project_root / state_value
        settings = cls(
            project_root=project_root,
            state_root=state_value.resolve(),
            android_sdk_root=Path(
                get("ANDROID_SDK_ROOT", os.environ.get("ANDROID_HOME", str(default_sdk)))
            ).resolve(),
            max_concurrency=int(get("WEBVIEWBENCH_MAX_CONCURRENCY", "8")),
            emulator_port_base=int(get("WEBVIEWBENCH_EMULATOR_PORT_BASE", "5580")),
            adb_server_port_base=int(get("WEBVIEWBENCH_ADB_SERVER_PORT_BASE", "15037")),
            boot_timeout_seconds=int(get("WEBVIEWBENCH_BOOT_TIMEOUT_SECONDS", "300")),
            test_agent_image=get(
                "WEBVIEWBENCH_TEST_AGENT_IMAGE",
                get("WEBVIEWBENCH_AGENT_IMAGE", "webviewbench-test-agent:dev"),
            ),
            judge_image=get("WEBVIEWBENCH_JUDGE_IMAGE", "webviewbench-judge:dev"),
            service_proxy_port_base=int(get("WEBVIEWBENCH_SERVICE_PROXY_PORT_BASE", "19000")),
            predecompiled_root=Path(
                get(
                    "WEBVIEWBENCH_PREDECOMPILED_ROOT",
                    "/HDD/d3008/WebViewBench/WebViewBench-predecompiled",
                )
            ).resolve(),
        )
        settings.validate()
        settings.state_root.mkdir(parents=True, exist_ok=True)
        return settings

    def validate(self) -> None:
        if not 1 <= self.max_concurrency <= 32:
            raise ValueError("WEBVIEWBENCH_MAX_CONCURRENCY must be between 1 and 32")
        if self.emulator_port_base % 2:
            raise ValueError("WEBVIEWBENCH_EMULATOR_PORT_BASE must be even")
        for required in (self.adb, self.emulator, self.avdmanager):
            if not required.is_file():
                raise FileNotFoundError(f"Android SDK tool not found: {required}")
