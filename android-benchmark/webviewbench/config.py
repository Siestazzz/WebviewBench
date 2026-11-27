from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = PROJECT_ROOT / "benchmark.yaml"
DEFAULT_SMOKE_CONFIG = PROJECT_ROOT / "benchmark.smoke.yaml"
DEFAULT_NETWORK_SMOKE_CONFIG = PROJECT_ROOT / "benchmark.network-smoke.yaml"
SAMPLE_COLUMNS = ["sampleid", "apk", "metadata", "preinstalled_avd", "network_route"]
REMOTE_SAMPLE_COLUMNS = [*SAMPLE_COLUMNS, "remote_device"]
MIXED_SAMPLE_COLUMNS = [*REMOTE_SAMPLE_COLUMNS, "device_backend"]


def _project_path(value: Path, project_root: Path) -> Path:
    value = value.expanduser()
    return value.resolve() if value.is_absolute() else (project_root / value).resolve()


class RemoteDeviceConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str | None = None
    expected_serial: str = Field(min_length=1, pattern=r"^[A-Za-z0-9._-]+$")
    endpoint: str
    ca_dir: Path
    adb_server_port: int = Field(default=5037, ge=1, le=65535)
    command_timeout_seconds: int = Field(default=30, ge=1, le=120)
    # Shared across state roots/worktrees so the same phone cannot be double-booked.
    lease_root: Path = Path.home() / ".local/state/webviewbench/device-leases"

    @field_validator("id")
    @classmethod
    def valid_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value or any(
            char not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-"
            for char in value
        ):
            raise ValueError("remote device id may only contain letters, numbers, dot, underscore and dash")
        return value

    @field_validator("endpoint")
    @classmethod
    def valid_endpoint(cls, value: str) -> str:
        parsed = urlsplit("//" + value)
        if (not parsed.hostname or parsed.port is None or not 1 <= parsed.port <= 65535
                or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment):
            raise ValueError("remote endpoint must be host:port (the connection port, not pairing port)")
        return value


class RuntimeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    device_backend: Literal["avd", "remote", "mixed"] = "avd"
    avd_parallel: int | None = Field(default=None, ge=1, le=32)
    remote_device: RemoteDeviceConfig | None = None
    remote_devices: tuple[RemoteDeviceConfig, ...] = ()
    android_sdk_root: Path
    system_image_root: Path | None = None
    jadx_path: Path
    state_root: Path
    predecompiled_root: Path
    test_agent_image: str = "webviewbench-test-agent:dev"
    judge_agent_image: str = "webviewbench-judge:dev"
    parallel: int = Field(default=1, ge=1, le=32)
    repetitions: int = Field(default=1, ge=1)
    boot_timeout_seconds: int = Field(default=300, ge=1)
    submission_start_timeout_seconds: int = Field(default=300, ge=1, le=3600)
    emulator_port_base: int = Field(default=5580, ge=1, le=65534)
    adb_server_port_base: int = Field(default=15037, ge=1, le=65535)
    service_proxy_port_base: int = Field(default=19000, ge=1, le=65535)
    upstream_proxy: str | None = None
    public_passthrough_ports: tuple[int, ...] = (80, 443)
    device_loopback_port_min: int = Field(default=20000, ge=1024, le=65535)
    device_loopback_port_max: int = Field(default=20999, ge=1024, le=65535)
    loopback_relay_port_base: int = Field(default=22000, ge=1024, le=65535)

    @model_validator(mode="after")
    def validate_device(self) -> "RuntimeConfig":
        if self.device_backend == "mixed":
            if self.avd_parallel is None:
                raise ValueError("mixed backend requires avd_parallel")
            if "parallel" in self.model_fields_set:
                raise ValueError("mixed backend uses avd_parallel plus the remote device count, not parallel")
        elif self.avd_parallel is not None:
            raise ValueError("avd_parallel is only used by mixed backend; otherwise use parallel")
        if self.device_backend in {"remote", "mixed"}:
            if self.remote_device is not None and self.remote_devices:
                raise ValueError("configure either runtime.remote_device or runtime.remote_devices, not both")
            devices = self.configured_remote_devices
            if not devices:
                raise ValueError("remote backend requires runtime.remote_device or runtime.remote_devices")
            if self.device_backend == "remote" and self.parallel != len(devices):
                raise ValueError(
                    f"remote backend with {len(devices)} phone(s) requires parallel: {len(devices)}"
                )
            serials = [item.expected_serial for item in devices]
            endpoints = [item.endpoint for item in devices]
            if len(set(serials)) != len(serials):
                raise ValueError("remote device expected_serial values must be unique")
            if len(set(endpoints)) != len(endpoints):
                raise ValueError("remote device endpoints must be unique")
            if len(devices) > 1 or self.device_backend == "mixed":
                ids = [item.id for item in devices]
                if any(item is None for item in ids):
                    raise ValueError("every pooled remote device requires an id")
                if len(set(ids)) != len(ids):
                    raise ValueError("remote device ids must be unique")
        elif self.remote_device is not None or self.remote_devices:
            raise ValueError("remote_device/remote_devices require device_backend: remote")
        return self

    @property
    def slot_count(self) -> int:
        return (self.avd_parallel + len(self.configured_remote_devices)
                if self.device_backend == "mixed" else self.parallel)

    @property
    def configured_remote_devices(self) -> tuple[RemoteDeviceConfig, ...]:
        return self.remote_devices or ((self.remote_device,) if self.remote_device is not None else ())

    @field_validator("public_passthrough_ports")
    @classmethod
    def valid_public_passthrough_ports(cls, value: tuple[int, ...]) -> tuple[int, ...]:
        if not value or any(not 1 <= port <= 65535 for port in value):
            raise ValueError("public_passthrough_ports must contain valid TCP ports")
        if len(set(value)) != len(value):
            raise ValueError("public_passthrough_ports must not contain duplicates")
        return value

    @field_validator("upstream_proxy")
    @classmethod
    def valid_upstream_proxy(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parsed = urlsplit(value.strip())
        if (
            parsed.scheme.lower() != "http"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError(
                "upstream_proxy must be an unauthenticated http://host:port URL"
            )
        try:
            port = parsed.port
        except ValueError as exc:
            raise ValueError("upstream_proxy has an invalid port") from exc
        if port is None:
            raise ValueError("upstream_proxy must include an explicit port")
        host = parsed.hostname
        authority = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
        return f"http://{authority}"

    @field_validator("test_agent_image", "judge_agent_image")
    @classmethod
    def nonempty_image(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("image name must not be empty")
        return value.strip()


class AgentProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    provider: Literal["claude", "codex", "qodercn", "mini"]
    model: str
    auth: Path
    timeout_seconds: int = Field(ge=1, le=3600)
    reasoning_effort: str = ""
    thinking: Literal["", "auto", "adaptive", "enabled", "disabled"] = ""
    thinking_budget: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def validate_thinking(self) -> "AgentProfile":
        if self.provider == "mini" and (self.thinking not in ("", "enabled", "disabled") or self.thinking_budget is not None or self.reasoning_effort):
            raise ValueError("mini supports thinking enabled/disabled; no thinking_budget/reasoning_effort")
        if self.provider == "qodercn" and self.thinking == "enabled" and self.thinking_budget is None:
            raise ValueError("Qoder thinking=enabled requires thinking_budget")
        if self.provider == "qodercn" and self.thinking == "disabled" and self.thinking_budget is not None:
            raise ValueError("Qoder thinking=disabled must not set thinking_budget")
        return self

    @field_validator("id")
    @classmethod
    def valid_id(cls, value: str) -> str:
        if not value or any(
            char not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-"
            for char in value
        ):
            raise ValueError("agent id may only contain letters, numbers, dot, underscore and dash")
        return value

    @field_validator("model")
    @classmethod
    def nonempty_model(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("agent model must not be empty")
        return value.strip()


class BenchmarkConfigDocument(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: Literal[1]
    samples: Path
    runtime: RuntimeConfig
    test_agents: list[AgentProfile] = Field(min_length=1)
    judge_agents: list[AgentProfile] = Field(min_length=1)

    @model_validator(mode="after")
    def independent_judge(self):
        if any(agent.provider == "mini" for agent in self.judge_agents):
            raise ValueError("mini is a Test-only provider; keep an independent Judge")
        return self


@dataclass(frozen=True)
class SampleSpec:
    sampleid: str
    apk: Path
    metadata: Path
    preinstalled_avd: Path | None
    network_route: Literal["direct", "upstream"] = "direct"
    remote_device_id: str | None = None
    device_backend: str | None = None


@dataclass(frozen=True)
class BenchmarkConfig:
    path: Path
    project_root: Path
    samples_path: Path
    runtime: RuntimeConfig
    test_agents: tuple[AgentProfile, ...]
    judge_agents: tuple[AgentProfile, ...]
    samples: tuple[SampleSpec, ...]

    @classmethod
    def load(
        cls,
        path: Path | None = None,
        *,
        project_root: Path = PROJECT_ROOT,
        validate_samples: bool = True,
        stage: Literal["all", "test", "judge"] = "all",
    ) -> "BenchmarkConfig":
        config_path = _project_path(path or (project_root / "benchmark.yaml"), project_root)
        try:
            raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise FileNotFoundError(
                f"benchmark config not found: {config_path}; copy benchmark.example.yaml first"
            ) from exc
        if not isinstance(raw, dict):
            raise ValueError(f"benchmark config must be a YAML object: {config_path}")
        try:
            document = BenchmarkConfigDocument.model_validate(raw)
        except ValidationError as exc:
            raise ValueError(f"invalid benchmark config {config_path}: {exc}") from exc

        runtime_paths = {
            name: _project_path(getattr(document.runtime, name), project_root)
            for name in (
                "android_sdk_root",
                "jadx_path",
                "state_root",
                "predecompiled_root",
            )
        }
        if document.runtime.system_image_root is not None:
            runtime_paths["system_image_root"] = _project_path(
                document.runtime.system_image_root, project_root
            )
        if document.runtime.remote_device is not None:
            remote = document.runtime.remote_device
            runtime_paths["remote_device"] = remote.model_copy(update={
                "ca_dir": _project_path(remote.ca_dir, project_root),
                "lease_root": _project_path(remote.lease_root, project_root),
            })
        if document.runtime.remote_devices:
            runtime_paths["remote_devices"] = tuple(
                remote.model_copy(update={
                    "ca_dir": _project_path(remote.ca_dir, project_root),
                    "lease_root": _project_path(remote.lease_root, project_root),
                })
                for remote in document.runtime.remote_devices
            )
        runtime = document.runtime.model_copy(update=runtime_paths)
        test_agents = tuple(
            profile.model_copy(update={"auth": _project_path(profile.auth, project_root)})
            for profile in document.test_agents
        )
        judge_agents = tuple(
            profile.model_copy(update={"auth": _project_path(profile.auth, project_root)})
            for profile in document.judge_agents
        )
        cls._validate_unique_profiles(test_agents, judge_agents)
        profiles_to_validate = (
            (*test_agents, *judge_agents)
            if stage == "all"
            else (test_agents if stage == "test" else judge_agents)
        )
        for profile in profiles_to_validate:
            if not profile.auth.is_file():
                raise FileNotFoundError(f"agent auth file not found for {profile.id}: {profile.auth}")

        samples_path = _project_path(document.samples, project_root)
        samples = (
            ()
            if stage == "judge"
            else cls._load_samples(
                samples_path,
                project_root,
                validate_samples,
                remote_devices=(
                    runtime.configured_remote_devices
                    if runtime.device_backend in {"remote", "mixed"}
                    else ()
                ),
                mixed=runtime.device_backend == "mixed",
            )
        )
        return cls(
            path=config_path,
            project_root=project_root.resolve(),
            samples_path=samples_path,
            runtime=runtime,
            test_agents=test_agents,
            judge_agents=judge_agents,
            samples=samples,
        )

    @staticmethod
    def _validate_unique_profiles(
        test_agents: tuple[AgentProfile, ...], judge_agents: tuple[AgentProfile, ...]
    ) -> None:
        for role, profiles in (("test", test_agents), ("judge", judge_agents)):
            ids = [profile.id for profile in profiles]
            duplicates = sorted({item for item in ids if ids.count(item) > 1})
            if duplicates:
                raise ValueError(f"duplicate {role} agent ids: {', '.join(duplicates)}")

    @staticmethod
    def _load_samples(
        path: Path,
        project_root: Path,
        validate_paths: bool,
        *,
        remote_devices: tuple[RemoteDeviceConfig, ...] = (),
        mixed: bool = False,
    ) -> tuple[SampleSpec, ...]:
        try:
            handle = path.open(encoding="utf-8-sig", newline="")
        except OSError as exc:
            raise FileNotFoundError(f"samples CSV not found: {path}") from exc
        with handle:
            reader = csv.DictReader(handle)
            remote = bool(remote_devices)
            allowed_headers = [SAMPLE_COLUMNS]
            if remote:
                allowed_headers.append(REMOTE_SAMPLE_COLUMNS)
            if mixed:
                allowed_headers = [MIXED_SAMPLE_COLUMNS]
            if reader.fieldnames not in allowed_headers:
                expected = " or ".join(",".join(item) for item in allowed_headers)
                raise ValueError(
                    f"samples CSV header must be exactly {expected}: {path}"
                )
            has_remote_device = reader.fieldnames in (REMOTE_SAMPLE_COLUMNS, MIXED_SAMPLE_COLUMNS)
            rows = list(reader)
        if not rows:
            raise ValueError(f"samples CSV must contain at least one sample: {path}")

        samples: list[SampleSpec] = []
        seen: set[str] = set()
        for number, row in enumerate(rows, start=2):
            if None in row:
                raise ValueError(f"samples CSV row {number} contains extra columns")
            backend = row.get("device_backend") if mixed else ("remote" if remote_devices else "avd")
            if backend not in {"avd", "remote"}:
                raise ValueError(f"invalid device_backend at CSV row {number}: {backend}")
            remote = backend == "remote"
            if mixed and ((remote and row["preinstalled_avd"].strip()) or
                          (not remote and row["remote_device"].strip())):
                raise ValueError(f"sample backend conflicts with its device selector at CSV row {number}")
            optional = {"preinstalled_avd"} if remote else ({"remote_device"} if mixed else set())
            if remote and len(remote_devices) == 1 and not mixed:
                optional.add("remote_device")
            if any(
                value is None or not isinstance(value, str) or not value.strip()
                for key, value in row.items()
                if key not in optional
            ):
                raise ValueError(f"samples CSV row {number} contains an empty field")
            sampleid = row["sampleid"].strip()
            if any(
                char not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-"
                for char in sampleid
            ):
                raise ValueError(f"invalid sampleid at CSV row {number}: {sampleid}")
            if sampleid in seen:
                raise ValueError(f"duplicate sampleid in samples CSV: {sampleid}")
            seen.add(sampleid)
            remote_device_id = (
                row.get("remote_device", "").strip() if has_remote_device else None
            ) or None
            if remote:
                device_ids = {item.id for item in remote_devices if item.id is not None}
                if (len(remote_devices) > 1 or mixed) and remote_device_id is None:
                    raise ValueError(
                        f"samples CSV row {number} must select a remote_device"
                    )
                if remote_device_id is not None and remote_device_id not in device_ids:
                    raise ValueError(
                        f"unknown remote_device at CSV row {number}: {remote_device_id}"
                    )
            sample = SampleSpec(
                sampleid=sampleid,
                apk=_project_path(Path(row["apk"].strip()), project_root),
                metadata=_project_path(Path(row["metadata"].strip()), project_root),
                preinstalled_avd=_project_path(
                    Path(row["preinstalled_avd"].strip()), project_root
                ) if row["preinstalled_avd"].strip() else None,
                network_route=row["network_route"].strip(),
                remote_device_id=remote_device_id,
                device_backend=backend,
            )
            if sample.network_route not in {"direct", "upstream"}:
                raise ValueError(
                    f"invalid network_route at CSV row {number}: "
                    f"{sample.network_route}; expected direct or upstream"
                )
            if validate_paths:
                if sample.apk.suffix.lower() != ".apk" or not sample.apk.is_file():
                    raise FileNotFoundError(f"sample APK not found for {sampleid}: {sample.apk}")
                if sample.metadata.suffix.lower() != ".json" or not sample.metadata.is_file():
                    raise FileNotFoundError(
                        f"sample metadata not found for {sampleid}: {sample.metadata}"
                    )
                if not remote and (sample.preinstalled_avd is None or sample.preinstalled_avd.suffix != ".avd" or not (
                    sample.preinstalled_avd / "config.ini"
                ).is_file()):
                    raise FileNotFoundError(
                        f"preinstalled AVD not found for {sampleid}: {sample.preinstalled_avd}"
                    )
            samples.append(sample)
        return tuple(samples)

    def settings(self, *, require_jadx: bool = True) -> "Settings":
        return Settings.from_config(self, require_jadx=require_jadx)


@dataclass(frozen=True)
class Settings:
    project_root: Path
    state_root: Path
    android_sdk_root: Path
    system_image_root: Path
    predecompiled_root: Path
    jadx_path: Path | None
    device_backend: str = "avd"
    avd_parallel: int = 0
    remote_device: RemoteDeviceConfig | None = None
    remote_devices: tuple[RemoteDeviceConfig, ...] = ()
    max_concurrency: int = 1
    emulator_port_base: int = 5580
    adb_server_port_base: int = 15037
    boot_timeout_seconds: int = 300
    test_agent_image: str = "webviewbench-test-agent:dev"
    judge_image: str = "webviewbench-judge:dev"
    service_proxy_port_base: int = 19000
    upstream_proxy: str | None = None
    public_passthrough_ports: tuple[int, ...] = (80, 443)
    device_loopback_port_min: int = 20000
    device_loopback_port_max: int = 20999
    loopback_relay_port_base: int = 22000
    base_avd_name: str = "webviewbench_api31_base"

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
    def from_config(
        cls, config: BenchmarkConfig, *, require_jadx: bool = True
    ) -> "Settings":
        runtime = config.runtime
        settings = cls(
            project_root=config.project_root,
            device_backend=runtime.device_backend,
            avd_parallel=runtime.avd_parallel or 0,
            remote_device=(
                runtime.configured_remote_devices[0]
                if runtime.configured_remote_devices
                else None
            ),
            remote_devices=runtime.configured_remote_devices,
            state_root=runtime.state_root,
            android_sdk_root=runtime.android_sdk_root,
            system_image_root=runtime.system_image_root or runtime.android_sdk_root,
            predecompiled_root=runtime.predecompiled_root,
            jadx_path=runtime.jadx_path,
            max_concurrency=runtime.slot_count,
            emulator_port_base=runtime.emulator_port_base,
            adb_server_port_base=runtime.adb_server_port_base,
            boot_timeout_seconds=runtime.boot_timeout_seconds,
            test_agent_image=runtime.test_agent_image,
            judge_image=runtime.judge_agent_image,
            service_proxy_port_base=runtime.service_proxy_port_base,
            upstream_proxy=runtime.upstream_proxy,
            public_passthrough_ports=runtime.public_passthrough_ports,
            device_loopback_port_min=runtime.device_loopback_port_min,
            device_loopback_port_max=runtime.device_loopback_port_max,
            loopback_relay_port_base=runtime.loopback_relay_port_base,
        )
        settings.validate(require_jadx=require_jadx)
        settings.state_root.mkdir(parents=True, exist_ok=True)
        return settings

    @classmethod
    def load(
        cls,
        project_root: Path = PROJECT_ROOT,
        config_path: Path | None = None,
    ) -> "Settings":
        return BenchmarkConfig.load(config_path, project_root=project_root).settings()

    def validate(self, *, require_jadx: bool = True) -> None:
        if self.emulator_port_base % 2:
            raise ValueError("runtime.emulator_port_base must be even")
        if self.device_loopback_port_min > self.device_loopback_port_max:
            raise ValueError("runtime device loopback port range is reversed")
        if self.loopback_relay_port_base + self.max_concurrency - 1 > 65535:
            raise ValueError("runtime loopback relay port range exceeds 65535")
        if self.device_backend in {"remote", "mixed"}:
            devices = self.remote_devices or (
                (self.remote_device,) if self.remote_device is not None else ()
            )
            if not devices or self.max_concurrency != len(devices) + self.avd_parallel:
                raise ValueError("remote backend concurrency must equal the configured phone count")
            ca_dirs = {item.ca_dir.resolve() for item in devices}
            if len(ca_dirs) != 1:
                raise ValueError("all pooled remote devices must use the same fixed CA directory")
            for name in ("ca.cert.pem", "ca.key.pem"):
                path = devices[0].ca_dir / name
                if not path.is_file():
                    raise FileNotFoundError(f"fixed phone CA is missing: {path}")
        required_tools = (self.adb,) if self.device_backend == "remote" else (self.adb, self.emulator, self.avdmanager)
        for required in required_tools:
            if not required.is_file():
                raise FileNotFoundError(f"Android SDK tool not found: {required}")
        if require_jadx and (self.jadx_path is None or not self.jadx_path.is_file()):
            raise FileNotFoundError(f"JADX executable not found: {self.jadx_path}")
