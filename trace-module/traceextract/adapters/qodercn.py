"""Adapter for the qoderclicn CLI (``qoder-state`` directory).

Verified against real ``logs/qoder-state/`` trees (2026-08-15).  The CLI keeps
the trace in two places, two views of the *same* conversation (the ``tool_call``
ids match across them):

1. ``logs/sessions/<project>/<session>/segments/*.jsonl`` -- the runtime event
   stream: every line has ``ts`` + ``seq``, and carries ``tool_call_id`` /
   ``turn_id`` / ``loop_id`` / ``request_id``.  Rich on *outcome* (exit code,
   status, output length) but has **no model prose or tool stdout text**.

2. ``projects/<project>/<session>.jsonl`` + ``.../subagents/agent-*.jsonl`` --
   the persisted conversation: ``user`` / ``assistant`` lines whose ``message``
   has ``content`` blocks of ``thinking`` / ``text`` / ``tool_use`` /
   ``tool_result``.  Rich on *content* (reasoning, prose, full tool input and
   full tool stdout) but has no exit-code/status metadata.

``projects/`` is often ``chmod 700`` (owned by the container uid), so from the
host it may be unreadable.  This adapter therefore:

* always reads ``segments`` (readable) for the runtime view;
* *tries* ``projects/``; when readable it becomes the primary conversation
  source and the segments' tool outcome metadata is merged into it by
  ``tool_call_id``, giving a **full** trace;
* otherwise it degrades to the segments-only view and grades **partial**.

See ``agent-docker/entrypoint.sh`` (``chmod -R a+rX .../projects .../tasks``
after qoder exits) for making ``projects/`` readable on new runs.
"""

from __future__ import annotations

import json
import os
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

QODER_STATE_DIR = "qoder-state"
PROJECTS_DIR = "projects"

# Segment event types mapped to a canonical (kind, role, name-override).
# Anything not listed here is still emitted as an OBSERVATION so no info is lost.
_SEGMENT_KINDS: dict[str, tuple[EventKind, str, Optional[str]]] = {
    "turn.started": (EventKind.LIFECYCLE, "system", "turn.started"),
    "turn.finished": (EventKind.LIFECYCLE, "system", "turn.finished"),
    "loop.iteration.started": (EventKind.LIFECYCLE, "system", "loop.iteration.started"),
    "loop.iteration.finished": (EventKind.LIFECYCLE, "system", "loop.iteration.finished"),
    "model.request.started": (EventKind.LIFECYCLE, "assistant", "model.request.started"),
    "model.response.completed": (EventKind.LIFECYCLE, "assistant", "model.response.completed"),
    "session.config.loaded": (EventKind.LIFECYCLE, "system", "session.config.loaded"),
    "session.phase.started": (EventKind.LIFECYCLE, "system", "session.phase.started"),
    "session.phase.finished": (EventKind.LIFECYCLE, "system", "session.phase.finished"),
    "hook.started": (EventKind.OBSERVATION, "system", "hook.started"),
    "hook.finished": (EventKind.OBSERVATION, "system", "hook.finished"),
    "attachment.generator.finished": (EventKind.OBSERVATION, "system", "attachment.generator.finished"),
}

# projects/ line types that are metadata, not conversation.
_PROJECTS_META_TYPES = {"workspace-directories", "runtime-config", "last-prompt"}


@register
class QoderCNAdapter(BaseAdapter):
    agent = "qodercn"

    # -- discover ---------------------------------------------------------

    def discover(self) -> list[DiscoveredSession]:
        sessions: list[DiscoveredSession] = []
        for state_dir in self._state_dirs():
            run_dir = state_dir.parent.parent
            role = "judge" if state_dir.parent.name == "judge-logs" else "test"
            hint = self.agent_hint(run_dir, state_dir.parent)
            if hint and hint != self.agent:
                continue
            manifests = sorted(state_dir.rglob("logs/runs/*/manifest.json"))
            segments = sorted(state_dir.rglob("logs/sessions/**/segments/*.jsonl"))

            if not manifests and not segments:
                sessions.append(
                    DiscoveredSession(
                        session_id=state_dir.parent.parent.name,
                        agent=self.agent,
                        source_kind=SourceKind.BENCHMARK,
                        source_root=str(state_dir),
                        files=[],
                        meta={"empty": True},
                    )
                )
                continue

            meta = self._read_manifests(manifests)
            native_id = meta.get("run_id") or (segments[0].stem if segments else run_dir.name)
            session_id = f"{native_id}-{role}"
            meta.update({"role": role, "log_dir": state_dir.parent.name, "native_run_id": native_id})

            # Add projects/ conversation files if they are readable; discover()
            # records the *files*, extract() decides how complete they make the
            # trace based on whether they can actually be read.
            projects_files = sorted(state_dir.rglob(f"{PROJECTS_DIR}/**/*.jsonl"))

            runner_files = [p for p in (run_dir / "metadata.json", run_dir / "prompt.txt") if p.is_file()]
            runner_files.extend(sorted(state_dir.parent.glob("*console*.log")))
            files = ([str(p) for p in runner_files] + [str(m) for m in manifests]
                     + [str(s) for s in segments] + [str(p) for p in projects_files])
            sessions.append(
                DiscoveredSession(
                    session_id=session_id,
                    agent=self.agent,
                    source_kind=SourceKind.BENCHMARK,
                    source_root=str(state_dir),
                    files=files,
                    meta=meta,
                )
            )
        return sessions

    def _state_dirs(self) -> list[Path]:
        """Return the qoder-state directories under ``run_root``.

        Accepts either a single run dir (``<run>/logs/qoder-state``) or a parent
        dir containing many run dirs.
        """
        root = self.run_root
        if root.name == QODER_STATE_DIR and root.is_dir():
            return [root]
        found: list[Path] = []
        for run_dir in self.run_dirs():
            for _, log_dir in self.role_log_dirs(run_dir):
                state = log_dir / QODER_STATE_DIR
                if state.is_dir():
                    found.append(state)
        return sorted(found)

    def _read_manifests(self, manifests: list[Path]) -> dict[str, Any]:
        meta: dict[str, Any] = {}
        for m in manifests:
            try:
                obj = json.loads(m.read_text())
            except (OSError, json.JSONDecodeError):
                continue
            for key in ("run_id", "started_at", "cli_version", "cwd", "project_id", "pid", "platform", "arch"):
                if key in obj and key not in meta:
                    meta[key] = obj[key]
            argv = obj.get("argv")
            if isinstance(argv, list) and len(argv) >= 2 and "prompt" not in meta:
                meta["prompt"] = argv[-1]
        return meta

    # -- extract ----------------------------------------------------------

    def extract(self, session: DiscoveredSession) -> ExtractionResult:
        events: list[CanonicalEvent] = []
        warnings: list[str] = []

        state_dir = Path(session.source_root)

        # 1. Run metadata + the (full) task prompt -> user_message.
        prompt = session.meta.get("prompt")
        prompt_file = Path(session.source_root).parent.parent / "prompt.txt"
        if not prompt and prompt_file.is_file():
            prompt = prompt_file.read_text(encoding="utf-8")
        if prompt:
            ref = SourceRef(file="manifest.json")
            events.append(self._mk(session, ref, EventKind.LIFECYCLE, role="system",
                                   name="run.metadata",
                                   output={k: v for k, v in session.meta.items() if k != "prompt"}))
            events.append(self._mk(session, ref, EventKind.USER_MESSAGE, role="user",
                                   name="prompt", output={"text": prompt}))
        else:
            warnings.append("no manifest prompt found; user message may be missing")

        # 2. The segment event stream (runtime view) -> events + per-call outcome meta.
        seg_events, tool_meta = self._parse_segments(session)

        # 3. The projects/ conversation (content view), if readable.
        proj_events, proj_status = self._extract_projects(state_dir, session)

        if proj_status == "readable":
            self._enrich_tools(proj_events, tool_meta)
            events.extend(proj_events)
            # Keep segments' non-tool events (lifecycle + shell observations)
            # for the runtime detail projects/ lacks (turn/loop boundaries,
            # exit codes); drop the tool call/result events that projects/
            # already provides with full content.
            events.extend(e for e in seg_events if e.kind not in (EventKind.TOOL_CALL, EventKind.TOOL_RESULT))
            completeness = Completeness.FULL
        else:
            events.extend(seg_events)
            completeness = Completeness.PARTIAL
            if proj_status == "locked":
                warnings.append(
                    "projects/ is permission-locked (chmod 700); model reasoning/final "
                    "text and sub-agent traces are NOT extractable from the host"
                )
            else:
                warnings.append("projects/ not present; only the runtime segment view is available")

        if not any(e.ts for e in events):
            warnings.append("source has no timestamps")

        return ExtractionResult(
            session=session,
            events=events,
            completeness=completeness,
            warnings=warnings,
        )

    # -- segments parsing -------------------------------------------------

    def _parse_segments(self, session: DiscoveredSession) -> tuple[list[CanonicalEvent], dict[str, dict[str, Any]]]:
        """Parse the readable segment stream.

        Returns ``(events, tool_meta)`` where ``tool_meta`` maps ``tool_call_id``
        to outcome metadata (status / exit_code / output_length / ...) gathered
        from ``tool.execution.finished`` and ``tool.shell.finished``.  That meta
        is reused later to enrich the projects/ tool events.
        """
        events: list[CanonicalEvent] = []
        tool_meta: dict[str, dict[str, Any]] = {}

        for f in sorted(p for p in session.files if p.endswith(".jsonl") and "projects" not in p):
            path = Path(f)
            try:
                lines = path.read_text().splitlines()
            except OSError:
                continue
            for line_no, line in enumerate(lines, start=1):
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue

                evts = self._parse_segment(obj, session, path.name, line_no, tool_meta)
                events.extend(evts)

        # Merge shell outcome meta (exit_code, output_length, ...) into the tool
        # events regardless of parse order: ``tool.shell.finished`` may arrive
        # after ``tool.execution.finished`` in the segment stream.
        self._enrich_tools(events, tool_meta)
        return events, tool_meta

    def _parse_segment(
        self,
        obj: dict[str, Any],
        session: DiscoveredSession,
        filename: str,
        line_no: int,
        tool_meta: dict[str, dict[str, Any]],
    ) -> list[CanonicalEvent]:
        etype = obj.get("type")
        data = obj.get("data") or {}
        call_id = obj.get("tool_call_id")
        ts = obj.get("ts")
        ref = SourceRef(file=filename, line=line_no, native_id=call_id or obj.get("request_id"))

        # Tool call (runtime view) -----------------------------------------
        if etype == "tool.requested":
            return [self._mk(
                session, ref, EventKind.TOOL_CALL, role="assistant",
                name=data.get("tool_name"), call_id=call_id,
                input=data.get("args"), ts=ts, native=obj,
            )]

        # Tool result (runtime view) ----------------------------------------
        if etype == "tool.execution.finished":
            output: dict[str, Any] = {
                "status": data.get("status"),
                "content_type": data.get("content_type"),
                "text_chars": data.get("text_chars"),
            }
            prior = tool_meta.get(call_id)
            if prior:
                output["exit_code"] = prior.get("exit_code")
                output["output_length"] = prior.get("output_length")
                output["output_path"] = prior.get("output_path")
            tool_meta.setdefault(call_id, {}).update({
                "status": data.get("status"),
                "text_chars": data.get("text_chars"),
                "content_type": data.get("content_type"),
                "tool_name": data.get("tool_name"),
            })
            return [self._mk(
                session, ref, EventKind.TOOL_RESULT, role="tool",
                name=data.get("tool_name"), call_id=call_id,
                output=output, status=data.get("status"), ts=ts, native=obj,
            )]

        # Shell-level events (for Bash tools) --------------------------------
        if etype == "tool.shell.finished":
            tool_meta.setdefault(call_id, {}).update({
                "exit_code": data.get("exit_code"),
                "output_length": data.get("output_length"),
                "output_path": data.get("output_path"),
                "pid": data.get("pid"),
                "aborted": data.get("aborted"),
            })
            return [self._mk(session, ref, EventKind.OBSERVATION, role="tool",
                             name=etype, call_id=call_id, output=data, ts=ts, native=obj)]

        if etype in ("tool.shell.started", "tool.shell.backgrounded"):
            return [self._mk(session, ref, EventKind.OBSERVATION, role="tool",
                             name=etype, call_id=call_id, output=data, ts=ts, native=obj)]

        # Prompt echo from the segment log (truncated) ------------------------
        # The full prompt already came from the manifest; skip the echo to avoid
        # a duplicate user_message.
        if etype in ("input.prompt.received", "input.prompt.submitted"):
            return []

        # Everything else: map via table, or preserve as an observation.
        kind, role, name = _SEGMENT_KINDS.get(etype, (EventKind.OBSERVATION, "system", etype))
        return [self._mk(session, ref, kind, role=role, name=name, output=data, ts=ts, native=obj)]

    # -- projects/ parsing -------------------------------------------------

    def _extract_projects(self, state_dir: Path, session: DiscoveredSession) -> tuple[list[CanonicalEvent], str]:
        """Parse the persisted conversation under ``projects/``.

        Returns ``(events, status)`` where status is one of ``readable``,
        ``locked`` (permission denied) or ``missing``.
        """
        projects = state_dir / PROJECTS_DIR
        if not projects.exists():
            return [], "missing"
        if not os.access(projects, os.R_OK):
            return [], "locked"

        events: list[CanonicalEvent] = []
        try:
            files = sorted(projects.rglob("*.jsonl"))
        except PermissionError:
            return [], "locked"

        for f in files:
            is_main = "subagents" not in f.parts
            events.extend(self._parse_projects_file(f, state_dir, is_main, session))
        return events, "readable"

    def _parse_projects_file(self, path: Path, state_dir: Path, is_main: bool, session: DiscoveredSession) -> list[CanonicalEvent]:
        events: list[CanonicalEvent] = []
        try:
            rel = str(path.relative_to(state_dir))
        except ValueError:
            rel = path.name

        try:
            lines = path.read_text().splitlines()
        except OSError:
            return events

        for line_no, line in enumerate(lines, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue

            events.extend(self._parse_projects_line(obj, rel, line_no, is_main, session))
        return events

    def _parse_projects_line(
        self, obj: dict[str, Any], filename: str, line_no: int, is_main: bool, session: DiscoveredSession
    ) -> list[CanonicalEvent]:
        etype = obj.get("type")
        ts = obj.get("timestamp") if isinstance(obj.get("timestamp"), str) else None
        ref = SourceRef(file=filename, line=line_no, native_id=obj.get("uuid"))
        message = obj.get("message") or {}

        # Metadata lines ----------------------------------------------------
        if etype in _PROJECTS_META_TYPES:
            return [self._mk(
                session, ref=ref, kind=EventKind.LIFECYCLE, role="system", name=etype,
                output={k: v for k, v in obj.items() if k not in ("type",)},
                ts=ts, native=obj,
            )]

        # User turn ---------------------------------------------------------
        if etype == "user":
            content = message.get("content")
            if isinstance(content, str):
                # The main session's first user message duplicates the manifest
                # prompt; sub-agent prompts are genuine user messages.
                if is_main:
                    return []
                return [self._mk(session, ref=ref, kind=EventKind.USER_MESSAGE,
                                 role="user", output={"text": content}, ts=ts, native=obj)]
            if isinstance(content, list):
                out = []
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        out.append(self._mk(
                            session, ref=ref, kind=EventKind.TOOL_RESULT, role="tool",
                            call_id=block.get("tool_use_id"),
                            output={"content": block.get("content")},
                            ts=ts, native=block,
                        ))
                return out
            return []

        # Assistant turn ----------------------------------------------------
        if etype == "assistant":
            out = []
            for block in message.get("content") or []:
                if not isinstance(block, dict):
                    continue
                btype = block.get("type")
                if btype == "thinking":
                    out.append(self._mk(
                        session, ref=ref, kind=EventKind.REASONING, role="assistant",
                        output={"thinking": block.get("thinking")}, ts=ts, native=block,
                    ))
                elif btype == "text":
                    out.append(self._mk(
                        session, ref=ref, kind=EventKind.ASSISTANT_MESSAGE, role="assistant",
                        output={"text": block.get("text")}, ts=ts, native=block,
                    ))
                elif btype == "tool_use":
                    out.append(self._mk(
                        session, ref=ref, kind=EventKind.TOOL_CALL, role="assistant",
                        name=block.get("name"), call_id=block.get("id"),
                        input=block.get("input"), ts=ts, native=block,
                    ))
                # Unknown block types are preserved as observations.
                else:
                    out.append(self._mk(
                        session, ref=ref, kind=EventKind.OBSERVATION, role="assistant",
                        name=btype, output=block, ts=ts, native=block,
                    ))
            return out

        return []

    def _enrich_tools(self, events: list[CanonicalEvent], tool_meta: dict[str, dict[str, Any]]) -> None:
        """Merge runtime outcome meta (exit code, status) into tool events."""
        for e in events:
            if e.kind not in (EventKind.TOOL_CALL, EventKind.TOOL_RESULT):
                continue
            if e.call_id and e.call_id in tool_meta:
                meta = tool_meta[e.call_id]
                if e.status is None:
                    e.status = meta.get("status")
                if e.output is None:
                    merged: dict[str, Any] = {}
                elif isinstance(e.output, dict):
                    merged = dict(e.output)
                else:
                    merged = {"content": e.output}
                for key in ("status", "exit_code", "output_length", "output_path", "text_chars", "content_type"):
                    if key in meta and meta[key] is not None:
                        merged.setdefault(key, meta[key])
                e.output = merged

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
        ts: Optional[str] = None,
        native: Any = None,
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
            ts=ts,
            native=native,
        )
