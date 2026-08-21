"""Claude Code ``stream-json`` trace adapter."""
from __future__ import annotations
import json
from pathlib import Path
from typing import Any, Optional
from ..events import CanonicalEvent, Completeness, DiscoveredSession, EventKind, ExtractionResult, SourceKind, SourceRef
from .base import BaseAdapter, register

@register
class ClaudeAdapter(BaseAdapter):
    agent = "claude"

    def discover(self) -> list[DiscoveredSession]:
        found = []
        for run_dir in self.run_dirs():
            for role, log_dir in self.role_log_dirs(run_dir):
                if self.agent_hint(run_dir, log_dir) != self.agent:
                    continue
                console_logs = sorted(log_dir.glob("*console*.log"))
                if console_logs:
                    files = [p for p in (run_dir / "metadata.json", run_dir / "prompt.txt") if p.is_file()]
                    files.extend(console_logs)
                    found.append(DiscoveredSession(
                        f"{run_dir.name}-{role}", self.agent, SourceKind.BENCHMARK,
                        str(run_dir), [str(p) for p in files],
                        meta={"role": role, "log_dir": log_dir.name},
                    ))
        return found

    def extract(self, session: DiscoveredSession) -> ExtractionResult:
        events, warnings = [], []
        terminal = False
        prompt = Path(session.source_root) / "prompt.txt"
        if prompt.is_file():
            events.append(self._mk(session, SourceRef("prompt.txt", 1), EventKind.USER_MESSAGE,
                                   role="user", name="prompt", output={"text": prompt.read_text(encoding="utf-8")}))
        logs = [Path(path) for path in session.files if "console" in Path(path).name]
        for log in logs:
            for line_no, raw in enumerate(log.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                line = raw.strip()
                if not line or not line.startswith("{"):
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError as exc:
                    warnings.append(f"{session.meta.get('log_dir')}/{log.name}:{line_no}: invalid JSON: {exc}")
                    continue
                ref = SourceRef(f"{session.meta.get('log_dir')}/{log.name}", line_no, obj.get("uuid") or obj.get("session_id"))
                etype = obj.get("type")
                if etype in ("assistant", "user"):
                    events.extend(self._blocks(session, ref, obj, etype))
                elif etype == "tool_progress":
                    events.append(self._mk(session, ref, EventKind.OBSERVATION, role="tool", name=etype,
                                           call_id=obj.get("parent_tool_use_id") or obj.get("tool_use_id"), output=obj, native=obj))
                elif etype == "result":
                    terminal = True
                    events.append(self._mk(session, ref, EventKind.LIFECYCLE, role="system", name=etype,
                                           output={k: v for k, v in obj.items() if k != "type"},
                                           status="failed" if obj.get("is_error") else "completed", native=obj))
                elif etype == "system":
                    subtype = obj.get("subtype") or etype
                    kind = EventKind.REASONING if subtype == "thinking_tokens" else EventKind.LIFECYCLE
                    events.append(self._mk(session, ref, kind, role="assistant" if kind == EventKind.REASONING else "system",
                                           name=subtype, output=obj, native=obj))
                else:
                    events.append(self._mk(session, ref, EventKind.OBSERVATION, name=etype, output=obj,
                                           native=obj, warnings=[f"unknown claude event type {etype!r}"]))
        if not terminal:
            warnings.append("terminal result event missing; stream may be truncated or failed")
        return ExtractionResult(session, events, Completeness.FULL if terminal else Completeness.PARTIAL, warnings)

    def _blocks(self, session: DiscoveredSession, ref: SourceRef,
                obj: dict[str, Any], role: str) -> list[CanonicalEvent]:
        content = (obj.get("message") or {}).get("content", obj.get("content"))
        if isinstance(content, str):
            kind = EventKind.ASSISTANT_MESSAGE if role == "assistant" else EventKind.USER_MESSAGE
            return [self._mk(session, ref, kind, role=role, output={"text": content}, native=obj)]
        out = []
        for block in content or []:
            if not isinstance(block, dict):
                continue
            typ = block.get("type")
            if typ == "thinking":
                out.append(self._mk(session, ref, EventKind.REASONING, role="assistant",
                                    output={"thinking": block.get("thinking")}, native=block))
            elif typ == "text":
                kind = EventKind.ASSISTANT_MESSAGE if role == "assistant" else EventKind.USER_MESSAGE
                out.append(self._mk(session, ref, kind, role=role, output={"text": block.get("text")}, native=block))
            elif typ == "tool_use":
                out.append(self._mk(session, ref, EventKind.TOOL_CALL, role="assistant", name=block.get("name"),
                                    call_id=block.get("id"), input=block.get("input"), native=block))
            elif typ == "tool_result":
                out.append(self._mk(session, ref, EventKind.TOOL_RESULT, role="tool", call_id=block.get("tool_use_id"),
                                    output={"content": block.get("content")},
                                    status="failed" if block.get("is_error") else "completed", native=block))
            else:
                out.append(self._mk(session, ref, EventKind.OBSERVATION, role=role, name=typ, output=block, native=block))
        return out

    @staticmethod
    def _mk(session: DiscoveredSession, ref: SourceRef, kind: EventKind, *, role: str = "",
            name: Optional[str] = None, call_id: Optional[str] = None, input: Any = None,
            output: Any = None, status: Optional[str] = None, native: Any = None,
            warnings: Optional[list[str]] = None) -> CanonicalEvent:
        return CanonicalEvent(session.session_id, session.agent, ref, kind, role, name, call_id,
                              input, output, status, native=native, warnings=warnings or [])
