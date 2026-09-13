from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .models import ALLOWED_TRANSITIONS, RunPhase


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


class StateStore:
    def __init__(self, database: Path):
        self.database = database
        self.database.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    def _init_schema(self) -> None:
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    phase TEXT NOT NULL,
                    slot INTEGER NOT NULL,
                    token_hash TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL,
                    deadline TEXT NOT NULL,
                    generation INTEGER NOT NULL DEFAULT 0,
                    device_json TEXT,
                    end_reason TEXT,
                    error TEXT
                );
                CREATE TABLE IF NOT EXISTS batches (
                    id TEXT PRIMARY KEY,
                    task_kind TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    config_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL REFERENCES runs(id),
                    created_at TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS idempotency (
                    run_id TEXT NOT NULL REFERENCES runs(id),
                    operation TEXT NOT NULL,
                    key TEXT NOT NULL,
                    response_json TEXT NOT NULL,
                    PRIMARY KEY (run_id, operation, key)
                );
                """
            )
            columns = {
                row["name"] for row in db.execute("PRAGMA table_info(runs)").fetchall()
            }
            additions = {
                "run_kind": "TEXT NOT NULL DEFAULT 'legacy'",
                "batch_id": "TEXT",
                "source_run_id": "TEXT",
                "profile_id": "TEXT",
                "attempt": "INTEGER",
                "agent_started_at": "TEXT",
            }
            for name, declaration in additions.items():
                if name not in columns:
                    db.execute(f"ALTER TABLE runs ADD COLUMN {name} {declaration}")
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_runs_batch ON runs(batch_id, run_kind, created_at)"
            )
            # Legacy replacement/dry-run columns are intentionally left in existing
            # databases, but the two-container runtime no longer reads or updates them.

    @staticmethod
    def hash_token(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def create_run(
        self,
        run_id: str,
        task_id: str,
        slot: int,
        token: str,
        timeout_seconds: int,
        *,
        run_kind: str = "test",
        batch_id: str | None = None,
        source_run_id: str | None = None,
        profile_id: str | None = None,
        attempt: int | None = None,
    ) -> dict[str, Any]:
        created = datetime.now(UTC)
        deadline = created + timedelta(seconds=timeout_seconds)
        with self._lock, self._connect() as db:
            existing = {
                row["name"] for row in db.execute("PRAGMA table_info(runs)").fetchall()
            }
            legacy = [
                name
                for name in ("replacements", "max_replacements", "dryruns")
                if name in existing
            ]
            columns = [
                "id", "task_id", "phase", "slot", "token_hash", "created_at", "deadline",
                "run_kind", "batch_id", "source_run_id", "profile_id", "attempt",
            ] + legacy
            values: list[Any] = [
                run_id,
                task_id,
                RunPhase.QUEUED,
                slot,
                self.hash_token(token),
                created.isoformat(),
                deadline.isoformat(),
                run_kind,
                batch_id,
                source_run_id,
                profile_id,
                attempt,
            ] + [0] * len(legacy)
            db.execute(
                f"INSERT INTO runs({', '.join(columns)}) "
                f"VALUES({', '.join('?' for _ in columns)})",
                values,
            )
        self.add_event(run_id, "run.created", {"slot": slot, "task_id": task_id})
        return self.get_run(run_id)

    def create_batch(self, batch_id: str, task_kind: str, config: dict[str, Any]) -> dict[str, Any]:
        created_at = utc_now()
        with self._lock, self._connect() as db:
            db.execute(
                "INSERT INTO batches(id, task_kind, created_at, config_json) VALUES(?,?,?,?)",
                (batch_id, task_kind, created_at, json.dumps(config, sort_keys=True)),
            )
        return self.get_batch(batch_id)

    def get_batch(self, batch_id: str) -> dict[str, Any]:
        with self._connect() as db:
            row = db.execute("SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone()
        if row is None:
            raise KeyError(batch_id)
        result = dict(row)
        result["config"] = json.loads(result.pop("config_json"))
        return result

    def batch_runs(self, batch_id: str, run_kind: str | None = None) -> list[dict[str, Any]]:
        query = "SELECT id FROM runs WHERE batch_id=?"
        values: list[Any] = [batch_id]
        if run_kind is not None:
            query += " AND run_kind=?"
            values.append(run_kind)
        query += " ORDER BY created_at, id"
        with self._connect() as db:
            rows = db.execute(query, values).fetchall()
        return [self.get_run(str(row["id"])) for row in rows]

    def next_attempt(self, source_run_id: str, profile_id: str) -> int:
        with self._lock, self._connect() as db:
            row = db.execute(
                "SELECT COALESCE(MAX(attempt), 0) AS value FROM runs "
                "WHERE run_kind='judge' AND source_run_id=? AND profile_id=?",
                (source_run_id, profile_id),
            ).fetchone()
        return int(row["value"]) + 1

    def get_run(self, run_id: str) -> dict[str, Any]:
        with self._connect() as db:
            row = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise KeyError(run_id)
        result = dict(row)
        result["device"] = json.loads(result.pop("device_json")) if result["device_json"] else None
        return result

    def start_agent_clock(self, run_id: str, timeout_seconds: int) -> dict[str, Any]:
        now = datetime.now(UTC)
        with self._lock, self._connect() as db:
            row = db.execute("SELECT phase, agent_started_at FROM runs WHERE id=?", (run_id,)).fetchone()
            if row is None:
                raise KeyError(run_id)
            if row["agent_started_at"] is None:
                if row["phase"] != RunPhase.PRACTICE:
                    raise ValueError("Agent clock can only start in PRACTICE")
                db.execute("UPDATE runs SET agent_started_at=?, deadline=? WHERE id=? AND agent_started_at IS NULL",
                           (now.isoformat(), (now + timedelta(seconds=timeout_seconds)).isoformat(), run_id))
        return self.get_run(run_id)

    def get_run_by_token(self, token: str) -> dict[str, Any]:
        with self._connect() as db:
            row = db.execute(
                "SELECT id FROM runs WHERE token_hash=?", (self.hash_token(token),)
            ).fetchone()
        if row is None:
            raise KeyError("invalid token")
        return self.get_run(str(row["id"]))

    def transition(self, run_id: str, target: RunPhase, **updates: Any) -> dict[str, Any]:
        with self._lock:
            current = self.get_run(run_id)
            source = RunPhase(current["phase"])
            if target not in ALLOWED_TRANSITIONS[source]:
                raise ValueError(f"invalid transition {source} -> {target}")
            allowed = {"end_reason", "error"}
            assignments = ["phase=?"]
            values: list[Any] = [target]
            for key, value in updates.items():
                if key not in allowed:
                    raise ValueError(f"invalid transition update: {key}")
                assignments.append(f"{key}=?")
                values.append(value)
            values.append(run_id)
            with self._connect() as db:
                db.execute(f"UPDATE runs SET {', '.join(assignments)} WHERE id=?", values)
        self.add_event(run_id, "run.transition", {"from": source, "to": target})
        return self.get_run(run_id)

    def set_device(self, run_id: str, device: dict[str, Any] | None) -> dict[str, Any]:
        with self._lock, self._connect() as db:
            db.execute(
                "UPDATE runs SET device_json=? WHERE id=?",
                (json.dumps(device, sort_keys=True) if device else None, run_id),
            )
        self.add_event(run_id, "device.updated", {"device": device})
        return self.get_run(run_id)

    def next_generation(self, run_id: str) -> int:
        with self._lock, self._connect() as db:
            current = db.execute(
                "SELECT generation FROM runs WHERE id=?", (run_id,)
            ).fetchone()
            if current is None:
                raise KeyError(run_id)
            generation = current["generation"] + 1
            db.execute(
                "UPDATE runs SET generation=? WHERE id=?",
                (generation, run_id),
            )
        return generation

    def add_event(self, run_id: str, kind: str, payload: dict[str, Any]) -> None:
        with self._connect() as db:
            db.execute(
                "INSERT INTO events(run_id, created_at, kind, payload_json) VALUES(?,?,?,?)",
                (run_id, utc_now(), kind, json.dumps(payload, sort_keys=True, default=str)),
            )

    def events(self, run_id: str) -> list[dict[str, Any]]:
        with self._connect() as db:
            rows = db.execute(
                "SELECT created_at, kind, payload_json FROM events WHERE run_id=? ORDER BY id", (run_id,)
            ).fetchall()
        return [
            {"created_at": row["created_at"], "kind": row["kind"], "payload": json.loads(row["payload_json"])}
            for row in rows
        ]
