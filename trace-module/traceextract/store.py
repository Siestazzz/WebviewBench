"""Storage: a per-session ``events.jsonl`` plus a SQLite index.

Two artifacts per session:

* ``events.jsonl`` -- one :class:`CanonicalEvent` per line.  A re-run with
  unchanged source is skipped entirely (see ``Store.session_ingested``); a
  re-run with *changed* source rebuilds the file from scratch (overwrite, not
  accumulate) so the JSONL and SQLite index always describe the same events.

* ``index.sqlite`` -- a small relational index over the same events so that
  "give me every tool_call in this session" is a cheap query, plus a
  ``sessions`` table (metadata + ingest state) and a ``raw_files`` table
  (archive provenance).

Everything uses the stdlib ``sqlite3`` -- no external dependencies.
"""

from __future__ import annotations

import json
import sqlite3
import os
from pathlib import Path
from typing import Any, Iterable, Optional

from .events import CanonicalEvent, DiscoveredSession

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    session_id   TEXT PRIMARY KEY,
    agent        TEXT NOT NULL,
    source_kind  TEXT,
    source_root  TEXT,
    completeness TEXT,
    started_at   TEXT,
    source_hash  TEXT,
    event_count  INTEGER,
    ingested_at  TEXT
);
CREATE TABLE IF NOT EXISTS events (
    session_id  TEXT NOT NULL,
    seq         INTEGER NOT NULL,
    kind        TEXT,
    role        TEXT,
    name        TEXT,
    call_id     TEXT,
    status      TEXT,
    ts          TEXT,
    source_file TEXT,
    source_line INTEGER,
    PRIMARY KEY (session_id, seq)
);
CREATE TABLE IF NOT EXISTS raw_files (
    session_id TEXT NOT NULL,
    relpath    TEXT NOT NULL,
    sha256     TEXT,
    size       INTEGER,
    PRIMARY KEY (session_id, relpath)
);
CREATE INDEX IF NOT EXISTS idx_events_session_kind ON events (session_id, kind);
CREATE INDEX IF NOT EXISTS idx_events_call_id ON events (session_id, call_id);
"""


def write_events_jsonl(path: Path, events: Iterable[CanonicalEvent]) -> int:
    """Write canonical events to ``path`` as JSON lines.

    Rebuilds the file from scratch (overwrite) so a re-ingest never accumulates
    a duplicate copy of the events.  Unchanged-source re-runs are already
    skipped upstream, so this only runs on a genuine (re)ingest.

    Returns the number of lines written.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    written = 0
    with path.open("w", encoding="utf-8") as fh:
        for e in events:
            fh.write(json.dumps(e.to_dict(), ensure_ascii=False) + "\n")
            written += 1
    os.chmod(path, 0o600)
    return written


class Store:
    """A SQLite index over extracted sessions."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(self.db_path.parent, 0o700)
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.executescript(_SCHEMA)
        self._conn.commit()
        os.chmod(self.db_path, 0o600)

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # -- sessions ---------------------------------------------------------

    def session_ingested(self, session_id: str, source_hash: str) -> bool:
        row = self._conn.execute(
            "SELECT source_hash FROM sessions WHERE session_id = ?", (session_id,)
        ).fetchone()
        return row is not None and row[0] == source_hash

    def session_completeness(self, session_id: str) -> Optional[str]:
        """Return the stored completeness grade for a session, or ``None``."""
        row = self._conn.execute(
            "SELECT completeness FROM sessions WHERE session_id = ?", (session_id,)
        ).fetchone()
        return row[0] if row else None

    def upsert_session(
        self,
        session: DiscoveredSession,
        *,
        completeness: str,
        source_hash: str,
        event_count: int,
        ingested_at: str,
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO sessions
                (session_id, agent, source_kind, source_root, completeness,
                 started_at, source_hash, event_count, ingested_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(session_id) DO UPDATE SET
                agent = excluded.agent,
                source_kind = excluded.source_kind,
                source_root = excluded.source_root,
                completeness = excluded.completeness,
                started_at = excluded.started_at,
                source_hash = excluded.source_hash,
                event_count = excluded.event_count,
                ingested_at = excluded.ingested_at
            """,
            (
                session.session_id,
                session.agent,
                session.source_kind.value,
                session.source_root,
                completeness,
                session.meta.get("started_at"),
                source_hash,
                event_count,
                ingested_at,
            ),
        )
        self._conn.commit()

    # -- events -----------------------------------------------------------

    def insert_events(self, session_id: str, events: Iterable[CanonicalEvent]) -> None:
        rows = (
            (
                session_id,
                e.seq,
                e.kind.value,
                e.role,
                e.name,
                e.call_id,
                e.status,
                e.ts,
                e.source_ref.file,
                e.source_ref.line,
            )
            for e in events
            if e.seq is not None
        )
        # Replace the whole session's events: clear first so a re-ingest that
        # yields fewer events does not leave stale rows past the new seq range.
        self._conn.execute("DELETE FROM events WHERE session_id = ?", (session_id,))
        self._conn.executemany(
            """
            INSERT INTO events
                (session_id, seq, kind, role, name, call_id, status, ts, source_file, source_line)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        self._conn.commit()

    # -- raw files --------------------------------------------------------

    def insert_raw_files(self, session_id: str, files: list[dict[str, Any]]) -> None:
        self._conn.executemany(
            "INSERT OR REPLACE INTO raw_files (session_id, relpath, sha256, size) VALUES (?, ?, ?, ?)",
            [(session_id, f["relpath"], f["sha256"], f["size"]) for f in files],
        )
        self._conn.commit()
