"""Pipeline: discover -> extract -> normalize -> store -> archive.

The one entry point that ties the pieces together.  Call :func:`run` with a
search root (a benchmark ``.state/runs`` directory, a single run directory, or
an agent's native directory) and an output directory.
"""

from __future__ import annotations

import hashlib
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .adapters import get_adapter, known_agents
from .archive import archive_sources, write_manifest
from .events import DiscoveredSession
from .normalize import normalize
from .store import Store, write_events_jsonl


def _source_hash(session: DiscoveredSession) -> str:
    """A content hash over the session's source files.

    Used for idempotency: if the source files haven't changed, a re-run is a
    no-op.  Hashing bytes + relative paths means a moved-but-identical file still
    counts as unchanged.
    """
    h = hashlib.sha256()
    for file in sorted(session.files):
        src = Path(file)
        try:
            rel = str(src.relative_to(Path(session.source_root)))
        except ValueError:
            rel = src.name
        h.update(rel.encode("utf-8", "surrogateescape"))
        h.update(b"\0")
        try:
            h.update(src.read_bytes())
        except OSError:
            h.update(b"<unreadable>")
        h.update(b"\0")
    return h.hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def extract_session(
    adapter: Any,
    session: DiscoveredSession,
    out_root: Path,
    store: Store,
    *,
    wall_clock_start: Optional[datetime] = None,
) -> dict[str, Any]:
    """Extract, normalise, store and archive a single session."""
    out_root = Path(out_root)

    # Hash first so an already-ingested session is skipped before we pay for a
    # full re-parse of its source files.
    source_hash = _source_hash(session)
    if store.session_ingested(session.session_id, source_hash):
        return {
            "session_id": session.session_id,
            "agent": session.agent,
            "status": "skipped",
            "reason": "source unchanged (already ingested)",
            "completeness": store.session_completeness(session.session_id),
            "event_count": 0,
            "out_dir": str(out_root / session.agent / session.session_id),
        }

    result = adapter.extract(session)
    events = normalize(result.events, wall_clock_start=wall_clock_start)

    out_dir = out_root / session.agent / session.session_id
    write_events_jsonl(out_dir / "events.jsonl", events)

    raw_records = archive_sources(session, out_dir / "raw")
    write_manifest(out_dir / "raw", session.session_id, raw_records, _now())

    store.insert_events(session.session_id, events)
    store.insert_raw_files(session.session_id, raw_records)
    store.upsert_session(
        session,
        completeness=result.completeness.value,
        source_hash=source_hash,
        event_count=len(events),
        ingested_at=_now(),
    )

    return {
        "session_id": session.session_id,
        "agent": session.agent,
        "status": "ingested",
        "completeness": result.completeness.value,
        "event_count": len(events),
        "warnings": result.warnings,
        "out_dir": str(out_dir),
    }


def run(
    run_root: Path,
    out_root: Path,
    *,
    agents: Optional[list[str]] = None,
    wall_clock_start: Optional[datetime] = None,
) -> list[dict[str, Any]]:
    """Run the full pipeline over ``run_root`` for the given agents.

    ``agents`` defaults to all registered adapters.  Returns a per-session
    summary list suitable for printing or JSON output.
    """
    run_root = Path(run_root)
    out_root = Path(out_root)
    out_root.mkdir(parents=True, exist_ok=True)
    os.chmod(out_root, 0o700)

    agents = list(agents) if agents else known_agents()

    summary: list[dict[str, Any]] = []
    with Store(out_root / "index.sqlite") as store:
        for agent in agents:
            adapter = get_adapter(agent, run_root)
            for session in adapter.discover():
                try:
                    summary.append(
                        extract_session(
                            adapter, session, out_root, store,
                            wall_clock_start=wall_clock_start,
                        )
                    )
                except Exception as exc:  # noqa: BLE001 -- one bad session must not sink the run
                    summary.append({
                        "session_id": session.session_id,
                        "agent": agent,
                        "status": "error",
                        "reason": f"{type(exc).__name__}: {exc}",
                    })
    return summary
