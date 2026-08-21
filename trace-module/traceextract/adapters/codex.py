"""Adapter for the OpenAI Codex CLI's ``--json`` event stream.

Source format (verified against real ``agent-console.log`` files):

* One JSON object per line, plus a leading stderr line
  ``Reading additional input from stdin...`` that is not JSON.
* Top-level event types: ``thread.started``, ``turn.started``,
  ``turn.completed`` (carries ``usage``), and ``item.started`` /
  ``item.completed``.
* ``item`` types: ``agent_message`` (completed only), ``command_execution``
  (started = the call, completed = the result with ``aggregated_output``,
  ``exit_code``, ``status``), ``file_change`` (started + completed).

Facts to preserve honestly:

* There are **no timestamps** anywhere in the stream; ``ts`` is left ``None``
  and the normaliser records a warning.
* There is **no explicit user message**; the first item is already the model's
  reply.  (The task prompt lives in the benchmark's manifest, not the agent log.)
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from ..events import (
    CanonicalEvent,
    Completeness,
    DiscoveredSession,
    EventKind,
    ExtractionResult,
    SourceKind,
    SourceRef,
)
from .base import BaseAdapter, register

CONSOLE_LOG = "agent-console.log"
QODER_STATE_DIR = "qoder-state"


@register
class CodexAdapter(BaseAdapter):
    agent = "codex"

    # -- discover ---------------------------------------------------------

    def discover(self) -> list[DiscoveredSession]:
        sessions: list[DiscoveredSession] = []
        for run_dir in self.run_dirs():
            for role, log_dir in self.role_log_dirs(run_dir):
                console_logs = sorted(log_dir.glob("*console*.log"))
                hint = self.agent_hint(run_dir, log_dir)
                if (hint and hint != self.agent) or not console_logs or (log_dir / QODER_STATE_DIR).is_dir():
                    continue
                files = [p for p in (run_dir / "metadata.json", run_dir / "prompt.txt") if p.is_file()]
                files.extend(console_logs)
                files.extend(sorted((log_dir / "codex-state" / "sessions").rglob("rollout-*.jsonl")))
                sessions.append(DiscoveredSession(
                    session_id=f"{run_dir.name}-{role}", agent=self.agent,
                    source_kind=SourceKind.BENCHMARK, source_root=str(run_dir),
                    files=[str(p) for p in files],
                    meta={"role": role, "log_dir": log_dir.name},
                ))
        return sessions

    # -- extract ----------------------------------------------------------

    def extract(self, session: DiscoveredSession) -> ExtractionResult:
        events: list[CanonicalEvent] = []
        warnings: list[str] = []
        thread_id: Optional[str] = None

        prompt = Path(session.source_root) / "prompt.txt"
        if prompt.is_file():
            events.append(self._mk(session, SourceRef(file="prompt.txt", line=1), EventKind.USER_MESSAGE,
                                   role="user", name="prompt", output={"text": prompt.read_text(encoding="utf-8")}))

        for path in session.files:
            path_obj = Path(path)
            if "console" not in path_obj.name and path_obj.name.startswith("rollout-"):
                events.extend(self._parse_rollout(path_obj, session, warnings))
                continue
            if "console" not in path_obj.name:
                continue
            for line_no, line in enumerate(path_obj.read_text().splitlines(), start=1):
                line = line.strip()
                if not line or not line.startswith("{"):
                    # Leading stderr noise, blank lines, etc.  Keep going.
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError as exc:
                    warnings.append(f"{Path(path).name}:{line_no}: not valid JSON: {exc}")
                    continue

                evt = self._parse_line(obj, session, Path(path).name, line_no)
                if evt is not None:
                    if evt.name == "thread.started":
                        thread_id = (obj.get("thread_id") or thread_id)
                    events.append(evt)

        if thread_id:
            session.meta["thread_id"] = thread_id
        if not any(e.ts for e in events):
            warnings.append("source has no timestamps (codex --json does not emit them)")

        completed = any(e.name == "turn.completed" for e in events)
        if not completed:
            warnings.append("terminal turn.completed event missing; run failed or was truncated")
        return ExtractionResult(
            session=session,
            events=events,
            completeness=Completeness.FULL if completed else Completeness.PARTIAL,
            warnings=warnings,
        )

    def _parse_rollout(self, path: Path, session: DiscoveredSession,
                       warnings: list[str]) -> list[CanonicalEvent]:
        """Extract framework-exposed messages and reasoning summaries only.

        Tool execution remains authoritative in ``codex exec --json``; the native
        rollout supplies the context that stream intentionally omits.
        """
        out: list[CanonicalEvent] = []
        try:
            rel = str(path.relative_to(Path(session.source_root)))
        except ValueError:
            rel = path.name
        for line_no, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            try:
                obj = json.loads(line)
            except json.JSONDecodeError as exc:
                warnings.append(f"{rel}:{line_no}: invalid JSON: {exc}")
                continue
            if obj.get("type") != "response_item":
                continue
            payload = obj.get("payload") or {}
            typ = payload.get("type")
            ref = SourceRef(rel, line_no, payload.get("id") or payload.get("call_id"))
            ts = obj.get("timestamp")
            if typ == "reasoning":
                summary = payload.get("summary") or []
                text = "\n".join(x.get("text", "") for x in summary if isinstance(x, dict))
                if text:
                    ev = self._mk(session, ref, EventKind.REASONING, role="assistant",
                                  output={"summary": text}, native=payload)
                    ev.ts = ts
                    out.append(ev)
            elif typ == "message" and payload.get("role") in ("system", "developer"):
                text = self._content_text(payload.get("content"))
                ev = self._mk(session, ref, EventKind.USER_MESSAGE, role=payload.get("role"),
                              name="native_message", output={"text": text}, native=payload)
                ev.ts = ts
                out.append(ev)
        return out

    @staticmethod
    def _content_text(content: Any) -> str:
        if isinstance(content, str):
            return content
        return "\n".join(str(x.get("text", "")) for x in (content or []) if isinstance(x, dict))

    # -- per-line parsing -------------------------------------------------

    def _parse_line(
        self, obj: dict[str, Any], session: DiscoveredSession, filename: str, line_no: int
    ) -> Optional[CanonicalEvent]:
        etype = obj.get("type")
        ref = SourceRef(file=filename, line=line_no)

        # thread / turn boundaries -------------------------------------------------
        if etype in ("thread.started", "turn.started", "turn.completed", "turn.failed"):
            output: Any = None
            if etype == "thread.started":
                output = {"thread_id": obj.get("thread_id")}
                ref.native_id = obj.get("thread_id")
            elif etype == "turn.completed":
                output = obj.get("usage")  # token usage lives here
            elif etype == "turn.failed":
                output = obj.get("error")
            return self._mk(session, ref, EventKind.LIFECYCLE, name=etype, output=output)

        # items -------------------------------------------------------------------
        if etype in ("item.started", "item.completed"):
            return self._parse_item(etype, obj.get("item") or {}, session, ref)

        # Unknown event type: keep it as a lifecycle/observation so nothing is lost.
        return self._mk(
            session, ref, EventKind.OBSERVATION,
            name=etype, native=obj,
            warnings=[f"unknown codex event type {etype!r}"],
        )

    def _parse_item(
        self, etype: str, item: dict[str, Any], session: DiscoveredSession, ref: SourceRef
    ) -> Optional[CanonicalEvent]:
        itype = item.get("type")
        iid = item.get("id")
        if iid is not None:
            ref.native_id = iid

        if itype == "agent_message":
            # Only ever appears as item.completed.
            if etype == "item.completed":
                return self._mk(
                    session, ref, EventKind.ASSISTANT_MESSAGE,
                    role="assistant", output={"text": item.get("text")},
                    native=item,
                )
            return None

        if itype == "command_execution":
            command = item.get("command")
            if etype == "item.started":
                # The started event only marks the call; its final status arrives
                # with item.completed, which normalisation merges in.  Setting
                # ``status="in_progress"`` here would otherwise freeze the call
                # in that state (see normalize._merge).
                return self._mk(
                    session, ref, EventKind.TOOL_CALL,
                    role="assistant", name="command_execution", call_id=iid,
                    input={"command": command}, native=item,
                )
            # item.completed carries the result.
            return self._mk(
                session, ref, EventKind.TOOL_RESULT,
                role="tool", name="command_execution", call_id=iid,
                input={"command": command},
                output={
                    "aggregated_output": item.get("aggregated_output"),
                    "exit_code": item.get("exit_code"),
                },
                status=item.get("status"), native=item,
            )

        if itype == "file_change":
            # codex emits file_change only as item.completed (see PLAN §1.1);
            # the completed one carries the authoritative final ``changes`` list.
            if etype != "item.completed":
                return None
            return self._mk(
                session, ref, EventKind.OBSERVATION,
                name="file_change", output={"changes": item.get("changes")},
                status=item.get("status"), native=item,
            )

        # Unknown item type -- preserve as an observation.
        return self._mk(
            session, ref, EventKind.OBSERVATION,
            name=itype, native=item,
            warnings=[f"unknown codex item type {itype!r}"],
        )

    @staticmethod
    def _mk(
        session: DiscoveredSession,
        ref: SourceRef,
        kind: EventKind,
        *,
        role: str = "",
        name: Optional[str] = None,
        call_id: Optional[str] = None,
        input: Any = None,
        output: Any = None,
        status: Optional[str] = None,
        native: Any = None,
        warnings: Optional[list[str]] = None,
    ) -> CanonicalEvent:
        return CanonicalEvent(
            session_id=session.session_id,
            source=session.agent,
            source_ref=ref,
            kind=kind,
            role=role,
            name=name,
            call_id=call_id,
            input=input,
            output=output,
            status=status,
            native=native,
            warnings=warnings or [],
        )
