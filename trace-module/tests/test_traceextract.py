"""Tests for traceextract.

Run from ``trace-module/`` with::

    python3 -m unittest discover tests -v

Unit tests use synthetic fixtures; one integration test runs against the real
benchmark traces if the directory exists (skipped otherwise).
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

# Make `traceextract` importable regardless of where the test is launched from.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from traceextract.adapters.codex import CodexAdapter  # noqa: E402
from traceextract.adapters.claude import ClaudeAdapter  # noqa: E402
from traceextract.adapters.qodercn import QoderCNAdapter  # noqa: E402
from traceextract.events import (  # noqa: E402
    CanonicalEvent,
    Completeness,
    EventKind,
    SourceRef,
)
from traceextract.normalize import normalize  # noqa: E402
from traceextract.redact import redact_text  # noqa: E402

CODEX_LOG = """Reading additional input from stdin...
{"type":"thread.started","thread_id":"t1"}
{"type":"turn.started"}
{"type":"item.completed","item":{"id":"item_0","type":"agent_message","text":"hi"}}
{"type":"item.started","item":{"id":"item_1","type":"command_execution","command":"adb devices","aggregated_output":"","exit_code":null,"status":"in_progress"}}
{"type":"item.completed","item":{"id":"item_1","type":"command_execution","command":"adb devices","aggregated_output":"device\\n","exit_code":0,"status":"completed"}}
{"type":"item.completed","item":{"id":"item_2","type":"file_change","changes":[{"path":"/x","kind":"add"}],"status":"completed"}}
{"type":"turn.completed","usage":{"input_tokens":10,"output_tokens":2}}
"""


class CodexTest(unittest.TestCase):
    def _extract(self) -> list[CanonicalEvent]:
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "run1"
            (run_dir / "logs").mkdir(parents=True)
            (run_dir / "logs" / "agent-console.log").write_text(CODEX_LOG)
            adapter = CodexAdapter(run_dir)
            sessions = adapter.discover()
            self.assertEqual(len(sessions), 1)
            result = adapter.extract(sessions[0])
            self.assertEqual(result.completeness, Completeness.FULL)
            return result.events

    def test_kind_counts(self):
        events = self._extract()
        counts = {k: sum(1 for e in events if e.kind == k) for k in EventKind}
        self.assertEqual(counts[EventKind.LIFECYCLE], 3)
        self.assertEqual(counts[EventKind.ASSISTANT_MESSAGE], 1)
        self.assertEqual(counts[EventKind.TOOL_CALL], 1)
        self.assertEqual(counts[EventKind.TOOL_RESULT], 1)
        self.assertEqual(counts[EventKind.OBSERVATION], 1)

    def test_stderr_noise_is_skipped(self):
        events = self._extract()
        # The "Reading additional input..." line must not produce an event.
        self.assertTrue(all("Reading additional" not in (e.native or {})
                            if isinstance(e.native, dict) else True for e in events))

    def test_pairing(self):
        events = normalize(self._extract())
        call = next(e for e in events if e.kind == EventKind.TOOL_CALL)
        self.assertEqual(call.call_id, "item_1")
        # normalize merges the tool_result output into the tool_call.
        self.assertEqual(call.output.get("exit_code"), 0)
        self.assertIn("device", call.output.get("aggregated_output", ""))
        # The final status comes from the result, not the "in_progress" started mark.
        self.assertEqual(call.status, "completed")

    def test_turn_usage_preserved(self):
        events = self._extract()
        turn = next(e for e in events if e.name == "turn.completed")
        self.assertEqual(turn.output["input_tokens"], 10)


class CodexErrorTest(unittest.TestCase):
    def test_error_events_not_collapsed(self):
        # Real codex logs emit several "error" lines (e.g. reconnect attempts).
        # They have no call_id/ts/content in the canonical shape, so a content-only
        # dedup would collapse them into one and lose the distinct messages.
        log = "\n".join([
            '{"type":"error","message":"Reconnecting... 2/5 (request timed out)"}',
            '{"type":"error","message":"Reconnecting... 3/5 (request timed out)"}',
        ])
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "run1"
            (run_dir / "logs").mkdir(parents=True)
            (run_dir / "logs" / "agent-console.log").write_text(log)
            adapter = CodexAdapter(run_dir)
            result = adapter.extract(adapter.discover()[0])
            events = normalize(result.events)
            errs = [e for e in events if e.name == "error"]
            self.assertEqual(len(errs), 2)


class ThreeAgentTraceTest(unittest.TestCase):
    def test_claude_test_and_judge_roles_are_separate_sessions(self):
        with tempfile.TemporaryDirectory() as td:
            run = Path(td) / "run"
            (run / "logs").mkdir(parents=True)
            (run / "judge-logs").mkdir()
            (run / "logs" / "agent.json").write_text('{"provider":"claude"}')
            (run / "judge-logs" / "judge-1.json").write_text(
                '{"provider":"claude"}'
            )
            terminal = '{"type":"result","is_error":false}\n'
            (run / "logs" / "agent-console.log").write_text(terminal)
            (run / "judge-logs" / "judge-console-1.log").write_text(terminal)
            sessions = ClaudeAdapter(run).discover()
            self.assertEqual(
                {session.session_id for session in sessions},
                {"run-test", "run-judge"},
            )
            self.assertEqual(
                {session.meta["role"] for session in sessions}, {"test", "judge"}
            )

    def test_claude_blocks_pairing_prompt_and_terminal(self):
        lines = [
            "non-json startup noise",
            json.dumps({"type": "system", "subtype": "init", "session_id": "s1"}),
            json.dumps({"type": "assistant", "message": {"content": [
                {"type": "thinking", "thinking": "inspect safely"},
                {"type": "text", "text": "starting"},
                {"type": "tool_use", "id": "c1", "name": "Bash", "input": {"command": "jadx app.apk"}},
            ]}}),
            json.dumps({"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": "c1", "content": "ok"}
            ]}}),
            json.dumps({"type": "tool_progress", "tool_use_id": "c1", "elapsed_time_seconds": 1}),
            json.dumps({"type": "result", "is_error": False, "usage": {"input_tokens": 2}}),
        ]
        with tempfile.TemporaryDirectory() as td:
            run = Path(td) / "run"
            (run / "logs").mkdir(parents=True)
            (run / "metadata.json").write_text('{"agent":"claude"}')
            (run / "prompt.txt").write_text("analyze exact apk")
            (run / "logs" / "agent-console.log").write_text("\n".join(lines))
            adapter = ClaudeAdapter(run)
            sessions = adapter.discover()
            self.assertEqual(len(sessions), 1)
            result = adapter.extract(sessions[0])
            self.assertEqual(result.completeness, Completeness.FULL)
            kinds = {e.kind for e in result.events}
            self.assertTrue({EventKind.USER_MESSAGE, EventKind.ASSISTANT_MESSAGE,
                             EventKind.REASONING, EventKind.TOOL_CALL,
                             EventKind.TOOL_RESULT}.issubset(kinds))
            paired = [e for e in normalize(result.events) if e.call_id == "c1"]
            self.assertTrue(any(e.kind == EventKind.TOOL_CALL and e.output for e in paired))

    def test_claude_missing_result_is_partial(self):
        with tempfile.TemporaryDirectory() as td:
            run = Path(td) / "run"
            (run / "logs").mkdir(parents=True)
            (run / "metadata.json").write_text('{"agent":"claude"}')
            (run / "logs" / "agent-console.log").write_text('{"type":"system","subtype":"init"}\n')
            adapter = ClaudeAdapter(run)
            self.assertEqual(adapter.extract(adapter.discover()[0]).completeness, Completeness.PARTIAL)

    def test_metadata_prevents_codex_claiming_claude_console(self):
        with tempfile.TemporaryDirectory() as td:
            run = Path(td) / "run"
            (run / "logs").mkdir(parents=True)
            (run / "metadata.json").write_text('{"agent":"claude"}')
            (run / "logs" / "agent-console.log").write_text('{"type":"result"}\n')
            self.assertEqual(CodexAdapter(run).discover(), [])

    def test_codex_native_reasoning_and_prompt(self):
        with tempfile.TemporaryDirectory() as td:
            run = Path(td) / "run"
            sessions = run / "logs" / "codex-state" / "sessions" / "2026" / "08" / "19"
            sessions.mkdir(parents=True)
            (run / "metadata.json").write_text('{"agent":"codex"}')
            (run / "prompt.txt").write_text("full initial prompt")
            (run / "logs" / "agent-console.log").write_text(CODEX_LOG)
            rollout = [
                {"timestamp": "2026-08-19T00:00:00Z", "type": "response_item", "payload": {
                    "type": "message", "role": "developer", "content": [{"type": "input_text", "text": "rules"}]}},
                {"timestamp": "2026-08-19T00:00:01Z", "type": "response_item", "payload": {
                    "type": "reasoning", "summary": [{"type": "summary_text", "text": "reason summary"}]}},
            ]
            (sessions / "rollout-test.jsonl").write_text("\n".join(json.dumps(x) for x in rollout))
            adapter = CodexAdapter(run)
            result = adapter.extract(adapter.discover()[0])
            self.assertTrue(any(e.kind == EventKind.REASONING for e in result.events))
            self.assertTrue(any(e.kind == EventKind.USER_MESSAGE and e.name == "prompt" for e in result.events))

    def test_raw_archive_permissions(self):
        from traceextract.pipeline import run as extract_run
        with tempfile.TemporaryDirectory() as td:
            source = Path(td) / "run"
            (source / "logs").mkdir(parents=True)
            (source / "metadata.json").write_text('{"agent":"codex"}')
            (source / "logs" / "agent-console.log").write_text(CODEX_LOG)
            out = Path(td) / "out"
            extract_run(source, out, agents=["codex"])
            session = out / "codex" / "run-test"
            self.assertEqual(os.stat(out).st_mode & 0o777, 0o700)
            self.assertEqual(os.stat(session / "raw").st_mode & 0o777, 0o700)
            self.assertEqual(os.stat(session / "events.jsonl").st_mode & 0o777, 0o600)
            self.assertEqual(os.stat(out / "index.sqlite").st_mode & 0o777, 0o600)


QODER_MANIFEST = json.dumps({
    "run_id": "run-qoder-1",
    "started_at": "2026-08-03T10:04:02.705Z",
    "cli_version": "1.1.11",
    "cwd": "/workspace",
    "project_id": "-workspace",
    "argv": ["node", "qoderclicn", "--print", "THE FULL TASK PROMPT"],
})

QODER_SEGMENT = "\n".join([
    json.dumps({"ts": "2026-08-03T10:05:05.456Z", "seq": 33, "type": "tool.requested",
                "tool_call_id": "call_1", "data": {"tool_name": "Bash",
                "args": {"command": "adb devices", "description": "list"}}}),
    json.dumps({"ts": "2026-08-03T10:05:05.554Z", "seq": 39, "type": "tool.shell.finished",
                "tool_call_id": "call_1",
                "data": {"pid": 86, "exit_code": 0, "output_length": 154,
                         "output_path": "/tmp/x.output"}}),
    json.dumps({"ts": "2026-08-03T10:05:05.652Z", "seq": 46, "type": "tool.execution.finished",
                "tool_call_id": "call_1",
                "data": {"tool_name": "Bash", "status": "success",
                         "content_type": "text", "text_chars": 154}}),
    json.dumps({"ts": "2026-08-03T10:05:13.992Z", "seq": 63, "type": "tool.requested",
                "tool_call_id": "call_2", "data": {"tool_name": "Write",
                "args": {"file_path": "/w/x.js", "content": "const x=1"}}}),
    json.dumps({"ts": "2026-08-03T10:05:14.595Z", "seq": 76, "type": "tool.execution.finished",
                "tool_call_id": "call_2",
                "data": {"tool_name": "Write", "status": "success",
                         "content_type": "text", "text_chars": 12}}),
])

QODER_PROJECTS_MAIN = "\n".join([
    json.dumps({"type": "workspace-directories", "uuid": "wd1",
                "directories": ["/workspace"]}),
    json.dumps({"type": "user", "uuid": "u1", "timestamp": "2026-08-03T10:05:00.000Z",
                "message": {"role": "user", "content": "run the benchmark task"}}),
    json.dumps({"type": "assistant", "uuid": "a1", "timestamp": "2026-08-03T10:05:01.000Z",
                "message": {"role": "assistant", "content": [
                    {"type": "thinking", "thinking": "let me think", "signature": ""},
                    {"type": "text", "text": "I will run a command"},
                    {"type": "tool_use", "id": "call_1", "name": "Bash",
                     "input": {"command": "adb devices"}},
                ]}}),
    json.dumps({"type": "user", "uuid": "u2", "timestamp": "2026-08-03T10:05:02.000Z",
                "message": {"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": "call_1", "content": "device\n"},
                ]}}),
])


class QoderCNTest(unittest.TestCase):
    def _extract(self) -> list[CanonicalEvent]:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = root / "run1" / "logs" / "qoder-state"
            (state / "logs" / "runs" / "run-qoder-1").mkdir(parents=True)
            (state / "logs" / "sessions" / "-workspace" / "s1" / "segments").mkdir(parents=True)
            (state / "logs" / "runs" / "run-qoder-1" / "manifest.json").write_text(QODER_MANIFEST)
            (state / "logs" / "sessions" / "-workspace" / "s1" / "segments" / "seg.jsonl").write_text(QODER_SEGMENT)
            # No projects/ dir -> the runtime segment view only -> partial.

            adapter = QoderCNAdapter(root)
            sessions = adapter.discover()
            self.assertEqual(len(sessions), 1)
            self.assertEqual(sessions[0].session_id, "run-qoder-1-test")
            result = adapter.extract(sessions[0])
            self.assertEqual(result.completeness, Completeness.PARTIAL)
            return result.events

    def test_user_message_from_manifest(self):
        events = self._extract()
        um = next(e for e in events if e.kind == EventKind.USER_MESSAGE)
        self.assertIn("THE FULL TASK PROMPT", um.output["text"])

    def test_tool_pairing_and_ts(self):
        events = normalize(self._extract())
        call = next(e for e in events if e.call_id == "call_1" and e.kind == EventKind.TOOL_CALL)
        self.assertEqual(call.name, "Bash")
        self.assertEqual(call.input["command"], "adb devices")
        # exit_code merged from the shell event into the tool_result, then the call.
        self.assertEqual(call.output["exit_code"], 0)
        self.assertEqual(call.output["status"], "success")
        self.assertEqual(call.ts, "2026-08-03T10:05:05.456Z")

    def test_projects_readable_gives_full(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = root / "run1" / "logs" / "qoder-state"
            (state / "logs" / "runs" / "run-qoder-1").mkdir(parents=True)
            (state / "logs" / "sessions" / "-workspace" / "s1" / "segments").mkdir(parents=True)
            (state / "projects" / "-workspace").mkdir(parents=True)
            (state / "logs" / "runs" / "run-qoder-1" / "manifest.json").write_text(QODER_MANIFEST)
            (state / "logs" / "sessions" / "-workspace" / "s1" / "segments" / "seg.jsonl").write_text(QODER_SEGMENT)
            (state / "projects" / "-workspace" / "s1.jsonl").write_text(QODER_PROJECTS_MAIN)

            adapter = QoderCNAdapter(root)
            sessions = adapter.discover()
            self.assertEqual(len(sessions), 1)
            result = adapter.extract(sessions[0])
            self.assertEqual(result.completeness, Completeness.FULL)
            # Every event (incl. projects/ metadata lines) must carry the session id.
            self.assertTrue(all(e.session_id == sessions[0].session_id for e in result.events))

            events = normalize(result.events)
            kinds = {e.kind for e in events}
            self.assertIn(EventKind.REASONING, kinds)
            self.assertIn(EventKind.ASSISTANT_MESSAGE, kinds)

            call = next(e for e in events if e.kind == EventKind.TOOL_CALL and e.call_id == "call_1")
            self.assertEqual(call.name, "Bash")
            self.assertEqual(call.input["command"], "adb devices")
            # outcome meta merged from the segment stream into the projects/ tool event
            self.assertEqual(call.output.get("exit_code"), 0)
            self.assertEqual(call.output.get("status"), "success")

            result_evt = next(e for e in events if e.kind == EventKind.TOOL_RESULT and e.call_id == "call_1")
            self.assertIn("device", result_evt.output.get("content", ""))

    def test_segment_exit_code_when_shell_comes_after(self):
        # shell.finished AFTER execution.finished: exit_code must still land on
        # the tool_result (order-independent enrichment), even in partial mode.
        seg = "\n".join([
            json.dumps({"ts": "2026-08-03T10:05:01.000Z", "seq": 1, "type": "tool.requested",
                        "tool_call_id": "c1", "data": {"tool_name": "Bash",
                        "args": {"command": "adb devices"}}}),
            json.dumps({"ts": "2026-08-03T10:05:02.000Z", "seq": 2, "type": "tool.execution.finished",
                        "tool_call_id": "c1",
                        "data": {"tool_name": "Bash", "status": "success",
                                 "content_type": "text", "text_chars": 5}}),
            json.dumps({"ts": "2026-08-03T10:05:03.000Z", "seq": 3, "type": "tool.shell.finished",
                        "tool_call_id": "c1",
                        "data": {"pid": 1, "exit_code": 0, "output_length": 5,
                                 "output_path": "/tmp/o"}}),
        ])
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = root / "run1" / "logs" / "qoder-state"
            (state / "logs" / "runs" / "run-qoder-1").mkdir(parents=True)
            (state / "logs" / "sessions" / "-workspace" / "s1" / "segments").mkdir(parents=True)
            (state / "logs" / "runs" / "run-qoder-1" / "manifest.json").write_text(QODER_MANIFEST)
            (state / "logs" / "sessions" / "-workspace" / "s1" / "segments" / "seg.jsonl").write_text(seg)

            adapter = QoderCNAdapter(root)
            result = adapter.extract(adapter.discover()[0])
            tr = next(e for e in result.events if e.kind == EventKind.TOOL_RESULT)
            self.assertEqual(tr.output.get("exit_code"), 0)


class NormalizeTest(unittest.TestCase):
    def _ev(self, kind, call_id=None, name=None, **kw):
        return CanonicalEvent(
            session_id="s", source="codex", source_ref=SourceRef(file="f", line=1),
            kind=kind, call_id=call_id, name=name, **kw,
        )

    def test_assigns_seq_in_order(self):
        events = normalize([self._ev(EventKind.TOOL_CALL, call_id="a"),
                            self._ev(EventKind.TOOL_RESULT, call_id="a")])
        self.assertEqual([e.seq for e in events], [1, 2])

    def test_dedupes_exact_duplicates(self):
        a = self._ev(EventKind.ASSISTANT_MESSAGE, output={"text": "same"})
        b = self._ev(EventKind.ASSISTANT_MESSAGE, output={"text": "same"})
        self.assertEqual(len(normalize([a, b])), 1)

    def test_dedup_keeps_distinct_source_lines(self):
        # Two content-identical events from different source lines are distinct
        # occurrences (codex "turn.started" / "error" have no call_id/ts/content)
        # and must both survive -- a content-only key would wrongly collapse them.
        a = self._ev(EventKind.LIFECYCLE, name="turn.started")
        b = self._ev(EventKind.LIFECYCLE, name="turn.started")
        b.source_ref.line = 2
        self.assertEqual(len(normalize([a, b])), 2)

    def test_redacts_input_output(self):
        e = self._ev(EventKind.TOOL_CALL, input={"cmd": "curl -H 'Authorization: Bearer abcDEF1234567890'"})
        normalize([e])
        self.assertIn("<REDACTED>", e.input["cmd"])

    def test_orders_by_actual_time_across_offsets(self):
        # "10:00+08:00" == 02:00 UTC, earlier than "03:00Z"; a lexical sort
        # would wrongly put "03:00Z" first.
        a = self._ev(EventKind.LIFECYCLE, name="east", ts="2026-08-03T10:00:00+08:00")
        b = self._ev(EventKind.LIFECYCLE, name="utc", ts="2026-08-03T03:00:00Z")
        b.source_ref.line = 2
        self.assertEqual([e.name for e in normalize([a, b])], ["east", "utc"])

    def test_synthesize_ts_skips_existing(self):
        from datetime import datetime
        a = self._ev(EventKind.LIFECYCLE, name="a", ts="2026-08-03T03:00:00Z")
        b = self._ev(EventKind.LIFECYCLE, name="b")
        c = self._ev(EventKind.LIFECYCLE, name="c")
        b.source_ref.line = 2
        c.source_ref.line = 3
        out = normalize([a, b, c], wall_clock_start=datetime.fromisoformat("2026-08-03T00:00:00+00:00"))
        by_name = {e.name: e.ts for e in out}
        self.assertEqual(by_name["b"], "2026-08-03T00:00:00.000+00:00")
        self.assertEqual(by_name["c"], "2026-08-03T00:00:00.001+00:00")


class RedactTest(unittest.TestCase):
    def test_bearer_keeps_prefix(self):
        out = redact_text("curl -H 'Authorization: Bearer abcDEF1234567890'")
        self.assertIn("Authorization: Bearer <REDACTED>", out)
        self.assertNotIn("abcDEF1234567890", out)

    def test_no_secret_unchanged(self):
        self.assertEqual(redact_text("adb devices -l"), "adb devices -l")


class StoreTest(unittest.TestCase):
    def _ev(self, seq):
        return CanonicalEvent(
            session_id="s", source="codex", source_ref=SourceRef(file="f", line=seq),
            kind=EventKind.LIFECYCLE, name="n", seq=seq,
        )

    def test_write_events_jsonl_overwrites(self):
        from traceextract.store import write_events_jsonl
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "events.jsonl"
            write_events_jsonl(p, [self._ev(1), self._ev(2), self._ev(3)])
            write_events_jsonl(p, [self._ev(1), self._ev(2)])
            self.assertEqual(p.read_text().count("\n"), 2)

    def test_insert_events_replaces_shrunk_session(self):
        import sqlite3
        from traceextract.store import Store
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "index.sqlite"
            with Store(db) as store:
                store.insert_events("s", [self._ev(1), self._ev(2), self._ev(3)])
            with Store(db) as store:
                store.insert_events("s", [self._ev(1), self._ev(2)])
            with sqlite3.connect(str(db)) as conn:
                n = conn.execute("SELECT COUNT(*) FROM events WHERE session_id='s'").fetchone()[0]
            self.assertEqual(n, 2)


_REAL_RUNS = os.environ.get(
    "TRACEEXTRACT_TEST_RUNS",
    "/home/d3008/phy/workspace/WebViewGPT/WebViewBench/android-benchmark/.state/runs",
)


@unittest.skipUnless(
    os.path.isdir(_REAL_RUNS),
    "real benchmark traces not present (set TRACEEXTRACT_TEST_RUNS to enable)",
)
class IntegrationTest(unittest.TestCase):
    def test_extract_real_codex_and_qodercn(self):
        with tempfile.TemporaryDirectory() as td:
            from traceextract.pipeline import run
            summary = run(Path(_REAL_RUNS), Path(td))
            agents = {s["agent"] for s in summary}
            self.assertIn("codex", agents)
            self.assertIn("qodercn", agents)
            self.assertTrue(all(s["status"] in ("ingested", "skipped") for s in summary))


if __name__ == "__main__":
    unittest.main()
