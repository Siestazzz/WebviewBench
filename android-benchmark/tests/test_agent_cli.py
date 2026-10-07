import os
import subprocess
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
CLI = PROJECT_ROOT / "scripts" / "webviewbench-agent"


def run_cli(tmp_path: Path, *args: str) -> tuple[subprocess.CompletedProcess[str], Path]:
    marker = tmp_path / "curl-called"
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir(exist_ok=True)
    curl = fake_bin / "curl"
    curl.write_text(
        "#!/bin/sh\nprintf '%s\\n' \"$*\" > \"$CURL_MARKER\"\n",
        encoding="utf-8",
    )
    curl.chmod(0o755)
    environment = {
        **os.environ,
        "PATH": f"{fake_bin}:/usr/bin:/bin",
        "CURL_MARKER": str(marker),
        "WEBVIEWBENCH_API": "http://control.invalid",
        "WEBVIEWBENCH_TOKEN": "token",
    }
    result = subprocess.run(
        [str(CLI), *args], env=environment, text=True, capture_output=True
    )
    return result, marker


def test_help_never_calls_control_api(tmp_path: Path) -> None:
    for arguments in (("--help",), ("final", "--help"), ("loopback", "--help"), ("validate", "--help"), ("service-clear", "--help"), ("loopback-clear", "--help")):
        result, marker = run_cli(tmp_path, *arguments)
        assert result.returncode == 0
        assert "usage:" in result.stdout
        assert not marker.exists()


def test_final_rejects_extra_arguments_without_calling_api(tmp_path: Path) -> None:
    result, marker = run_cli(tmp_path, "final", "unexpected")
    assert result.returncode == 64
    assert not marker.exists()


def test_exact_final_calls_control_api(tmp_path: Path) -> None:
    result, marker = run_cli(tmp_path, "final")
    assert result.returncode == 0
    assert "/v1/device/final" in marker.read_text(encoding="utf-8")
