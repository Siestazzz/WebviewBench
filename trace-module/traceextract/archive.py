"""Raw archival: copy source files verbatim + record sha256.

The raw archive exists so that normalisation bugs can be backtracked and the
extraction re-run from the exact same bytes.  For that to work, the archived
copy MUST be byte-for-byte identical to the source, so it is **not** redacted
(redaction would break the sha256 provenance and the ability to re-run).

Consequence (see README): the raw archive can contain credentials, so treat the
archive directory as sensitive and access-control it.  Redaction happens only in
the *normalised* events (``input``/``output``/``native``), never here.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .events import DiscoveredSession


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def archive_sources(session: DiscoveredSession, out_raw_dir: Path) -> list[dict[str, Any]]:
    """Copy ``session.files`` into ``out_raw_dir`` (preserving relative paths).

    Returns a list of ``{relpath, sha256, size}`` for the manifest and SQLite
    ``raw_files`` table.
    """
    out_raw_dir = Path(out_raw_dir)
    out_raw_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(out_raw_dir, 0o700)
    source_root = Path(session.source_root)
    records: list[dict[str, Any]] = []

    for file in session.files:
        src = Path(file)
        try:
            rel = src.relative_to(source_root)
        except ValueError:
            # File outside the source root (shouldn't happen) -- use its name.
            rel = Path(src.name)

        try:
            data = src.read_bytes()
        except OSError as exc:
            # A file that was discoverable but is now unreadable (permission
            # change, a race with the run) must not sink the whole session's
            # archive.  Record it as missing rather than failing the session.
            records.append({
                "relpath": str(rel),
                "sha256": None,
                "size": None,
                "error": f"{type(exc).__name__}: {exc}",
            })
            continue

        sha = _sha256(data)
        size = len(data)

        dest = out_raw_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(dest.parent, 0o700)
        dest.write_bytes(data)
        os.chmod(dest, 0o600)

        records.append({"relpath": str(rel), "sha256": sha, "size": size})

    return records


def write_manifest(
    out_raw_dir: Path,
    session_id: str,
    records: list[dict[str, Any]],
    archived_at: str | None = None,
) -> Path:
    """Write ``manifest.json`` describing the archived files."""
    out_raw_dir = Path(out_raw_dir)
    out_raw_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(out_raw_dir, 0o700)
    if archived_at is None:
        archived_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    manifest = {
        "session_id": session_id,
        "archived_at": archived_at,
        "files": records,
    }
    path = out_raw_dir / "manifest.json"
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(path, 0o600)
    return path
