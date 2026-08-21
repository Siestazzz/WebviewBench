"""Core data model for the trace extraction module.

Everything the module moves around is one of these small dataclasses.  The
central object is :class:`CanonicalEvent` -- the "one shape" that every agent's
raw events are translated into.

The model is deliberately serialisable to plain JSON (via ``to_dict``) so that
the JSONL store, the SQLite index, and any future consumer can all read the same
representation without importing this module.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional


class EventKind(str, Enum):
    """The type of a canonical event.

    These are the unified event kinds all agents map into.  Keep the set small
    and stable -- adding a new kind means every adapter and the normaliser have
    to agree on its meaning.
    """

    USER_MESSAGE = "user_message"          # a prompt / task given to the agent
    ASSISTANT_MESSAGE = "assistant_message"  # prose the model produced
    REASONING = "reasoning"                # model's internal reasoning / thinking
    TOOL_CALL = "tool_call"                # the agent asked to run a tool/command
    TOOL_RESULT = "tool_result"            # the outcome of a tool/command run
    OBSERVATION = "observation"            # a side effect / note (e.g. file changed)
    LIFECYCLE = "lifecycle"                # turn/thread/request boundaries, tokens


class Completeness(str, Enum):
    """How much of an agent's trace we actually managed to extract.

    This is the honest signal we carry through the whole pipeline: when an agent
    hides or locks part of its trace (e.g. qodercn's ``projects/`` directory is
    ``chmod 700``), we do NOT pretend we got everything.
    """

    FULL = "full"        # the whole trajectory is present
    PARTIAL = "partial"  # some parts are missing / unreadable
    SUMMARY = "summary"  # only a final summary is available, no step-by-step
    UNKNOWN = "unknown"  # cannot determine how complete this is


class SourceKind(str, Enum):
    """Where a session was discovered from."""

    BENCHMARK = "benchmark"   # the benchmark's captured logs (`.state/runs/<id>/logs/`)
    NATIVE = "native"         # the agent's own on-disk location (e.g. `~/.codex/`)


@dataclass
class SourceRef:
    """A pointer back to the exact place a canonical event came from.

    Every canonical event carries one of these so that a reader can jump back to
    the raw line that produced it.  ``file`` is a path relative to the session's
    source root (so it stays stable after archival), ``line`` is the 1-based line
    number in that file, and ``native_id`` is the agent's own event id when one
    exists (codex ``item.id``, qoder ``tool_call_id``, ...).
    """

    file: str = ""
    line: Optional[int] = None
    native_id: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "file": self.file,
            "line": self.line,
            "native_id": self.native_id,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "SourceRef":
        return cls(
            file=d.get("file") or "",
            line=d.get("line"),
            native_id=d.get("native_id"),
        )


@dataclass
class CanonicalEvent:
    """One unified event in a trajectory.

    Fields mirror the design in ``PLAN.md`` §4.3.  ``seq`` and ``ts`` may be
    ``None`` when the event is first produced by an adapter; the normaliser fills
    them in (see :mod:`traceextract.normalize`).
    """

    session_id: str
    source: str                       # agent name: "codex", "qodercn", ...
    source_ref: SourceRef
    kind: EventKind
    role: str = ""                    # user / assistant / system / tool
    name: Optional[str] = None        # tool or action name, e.g. "command_execution", "Bash"
    call_id: Optional[str] = None     # links tool_call <-> tool_result
    input: Any = None                 # redacted input (command, args, prompt, ...)
    output: Any = None                # redacted output (text, exit_code, usage, ...)
    status: Optional[str] = None      # success / failed / blocked / unknown
    ts: Optional[str] = None          # ISO-8601 timestamp; None if the source had none
    seq: Optional[int] = None         # monotonic index within the session, assigned later
    native: Any = None                # the original raw event (redacted), for fidelity
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "source": self.source,
            "source_ref": self.source_ref.to_dict(),
            "kind": self.kind.value,
            "role": self.role,
            "name": self.name,
            "call_id": self.call_id,
            "input": self.input,
            "output": self.output,
            "status": self.status,
            "ts": self.ts,
            "seq": self.seq,
            "native": self.native,
            "warnings": self.warnings,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "CanonicalEvent":
        return cls(
            session_id=d["session_id"],
            source=d["source"],
            source_ref=SourceRef.from_dict(d.get("source_ref") or {}),
            kind=EventKind(d.get("kind", EventKind.LIFECYCLE.value)),
            role=d.get("role") or "",
            name=d.get("name"),
            call_id=d.get("call_id"),
            input=d.get("input"),
            output=d.get("output"),
            status=d.get("status"),
            ts=d.get("ts"),
            seq=d.get("seq"),
            native=d.get("native"),
            warnings=list(d.get("warnings") or []),
        )


@dataclass
class DiscoveredSession:
    """A single agent session found on disk, before any parsing.

    ``files`` is the concrete set of source files the adapter will read; it is
    intentionally a list so an adapter can spread one session across several
    files (qodercn does exactly this).
    """

    session_id: str
    agent: str
    source_kind: SourceKind
    source_root: str                   # absolute path of the session's source root
    files: list[str] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "agent": self.agent,
            "source_kind": self.source_kind.value,
            "source_root": self.source_root,
            "files": self.files,
            "meta": self.meta,
        }


@dataclass
class ExtractionResult:
    """What an adapter produced for one session.

    ``events`` are pre-normalisation (``seq``/``ts`` may be missing); the
    pipeline passes them through :func:`traceextract.normalize.normalize`.
    ``warnings`` are session-level notes (missing timestamps, locked dirs, ...).
    """

    session: DiscoveredSession
    events: list[CanonicalEvent]
    completeness: Completeness
    warnings: list[str] = field(default_factory=list)
