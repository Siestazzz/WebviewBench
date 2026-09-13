"""Readable run IDs and stable short names for per-run Docker/AVD resources."""
from __future__ import annotations

import re
from uuid import uuid4


def _compact(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.lower())[:64] or "unknown"


def new_run_id(run_kind: str, profile: dict | None = None, sample_id: str | None = None) -> str:
    profile = profile or {}
    provider = profile.get("provider")
    agent = "claudecode" if provider == "claude" else str(provider or profile.get("id") or "manual")
    model = str(profile.get("model") or "unknown")
    sample = ""
    if sample_id is not None:
        # Preserve recognizable sample names while keeping the path component
        # safe and below the filesystem's 255-byte filename limit.
        label = re.sub(r"[^A-Za-z0-9_-]+", "-", sample_id).strip("-_")[:64] or "unknown"
        sample = f"-{label}"
    return f"{_compact(run_kind)}-{_compact(agent)}-{_compact(model)}{sample}-{uuid4().hex[:12]}"


def resource_id(run_id: str, length: int = 12) -> str:
    """Use the random suffix for new IDs; retain old resource names for old runs."""
    suffix = re.search(r"-([a-f0-9]{12})$", run_id)
    return (suffix.group(1) if suffix else run_id)[:length]
