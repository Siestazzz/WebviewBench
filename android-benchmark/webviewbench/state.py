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
                    replacements INTEGER NOT NULL DEFAULT 0,
                    max_replacements INTEGER NOT NULL DEFAULT 0,
                    generation INTEGER NOT NULL DEFAULT 0,
                    dryruns INTEGER NOT NULL DEFAULT 0,
                    device_json TEXT,
                    end_reason TEXT,
                    error TEXT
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
                row["name"]
                for row in db.execute("PRAGMA table_info(runs)").fetchall()
            }
            if "dryruns" not in columns:
                db.execute(
                    "ALTER TABLE runs ADD COLUMN dryruns INTEGER NOT NULL DEFAULT 0"
                )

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
    ) -> dict[str, Any]:
        created = datetime.now(UTC)
        deadline = created + timedelta(seconds=timeout_seconds)
        with self._lock, self._connect() as db:
            db.execute(
                "INSERT INTO runs(id, task_id, phase, slot, token_hash, created_at, deadline,"
                " replacements, max_replacements, dryruns) VALUES(?,?,?,?,?,?,?,0,0,0)",
                (
                    run_id,
                    task_id,
                    RunPhase.QUEUED,
                    slot,
                    self.hash_token(token),
                    created.isoformat(),
                    deadline.isoformat(),
                ),
            )
        self.add_event(run_id, "run.created", {"slot": slot, "task_id": task_id})
        return self.get_run(run_id)

    def get_run(self, run_id: str) -> dict[str, Any]:
        with self._connect() as db:
            row = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise KeyError(run_id)
        result = dict(row)
        result["device"] = json.loads(result.pop("device_json")) if result["device_json"] else None
        return result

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

    def next_dryrun(self, run_id: str, cap: int = 100) -> int:
        with self._lock, self._connect() as db:
            current = db.execute(
                "SELECT dryruns FROM runs WHERE id=?", (run_id,)
            ).fetchone()
            if current is None:
                raise KeyError(run_id)
            number = current["dryruns"] + 1
            if number > cap:
                raise ValueError("dry-run attempt limit reached")
            db.execute(
                "UPDATE runs SET dryruns=? WHERE id=?",
                (number, run_id),
            )
        return number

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

