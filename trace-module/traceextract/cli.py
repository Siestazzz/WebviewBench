"""Command-line interface.

Examples::

    # List everything discoverable under the benchmark's run directory.
    python -m traceextract discover --run-root .state/runs

    # Extract codex + qodercn traces into ./output.
    python -m traceextract extract --run-root .state/runs --out ./output

    # Just one agent, and synthesise timestamps from a known run start.
    python -m traceextract extract --run-root .state/runs --out ./output \
        --agent codex --wall-clock-start 2026-08-03T10:04:02Z
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from .adapters import known_agents
from .pipeline import run


def _parse_iso(s: str) -> datetime:
    s = s.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    return datetime.fromisoformat(s)


def _agent_list(value: str) -> list[str]:
    if value == "all":
        return known_agents()
    agents = [a.strip() for a in value.split(",") if a.strip()]
    return agents


def _cmd_discover(args: argparse.Namespace) -> int:
    from .adapters import get_adapter

    agents = _agent_list(args.agent)
    found = 0
    for agent in agents:
        adapter = get_adapter(agent, Path(args.run_root))
        sessions = adapter.discover()
        found += len(sessions)
        for s in sessions:
            files = ", ".join(f"{Path(f).name}" for f in s.files) or "(no readable files)"
            print(f"[{agent}] {s.session_id}  ({s.source_kind.value})  files: {files}")
    print(f"\n{found} session(s) discovered.")
    return 0


def _cmd_extract(args: argparse.Namespace) -> int:
    agents = _agent_list(args.agent)
    wall_clock_start = _parse_iso(args.wall_clock_start) if args.wall_clock_start else None

    summary = run(
        Path(args.run_root),
        Path(args.out),
        agents=agents,
        wall_clock_start=wall_clock_start,
    )

    for row in summary:
        if row["status"] == "ingested":
            print(
                f"[{row['agent']}] {row['session_id']}  {row['status']}  "
                f"{row['event_count']} events  completeness={row['completeness']}"
            )
            for w in row.get("warnings") or []:
                print(f"      ! {w}")
        elif row["status"] == "skipped":
            print(f"[{row['agent']}] {row['session_id']}  skipped ({row['reason']})")
        else:
            print(f"[{row['agent']}] {row['session_id']}  {row['status']}: {row['reason']}")

    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="traceextract",
        description="Extract, normalise, store and archive agent traces.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    for name in ("discover", "extract"):
        p = sub.add_parser(name)
        p.add_argument("--run-root", required=True,
                       help="search root: a .state/runs dir, a single run dir, or an agent's native dir")
        p.add_argument("--agent", default="all",
                       help="comma-separated agent names, or 'all' (default: all)")
        p.set_defaults(func=_cmd_discover if name == "discover" else _cmd_extract)

    sub.choices["extract"].add_argument("--out", required=True, help="output directory")
    sub.choices["extract"].add_argument(
        "--wall-clock-start", default=None,
        help="ISO-8601 start time to synthesise timestamps for sources that lack them",
    )
    sub.choices["extract"].add_argument("--json", action="store_true",
                                        help="also print the machine-readable summary as JSON")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except KeyError as exc:
        # Unknown --agent (get_adapter already formats a helpful message).
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        # Bad --run-root / unwritable --out, etc.
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
