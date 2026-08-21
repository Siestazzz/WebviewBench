"""Normalisation ("润色"): redact, pair, dedupe, order, assign seq/ts.

Input is the adapter's raw :class:`CanonicalEvent` list (``seq``/``ts`` may be
missing).  Output is the same list, in order, with:

1. secret redaction applied to ``input`` / ``output`` / ``native``;
2. ``tool_call`` / ``tool_result`` paired by ``call_id`` (with a name+order
   fallback), so a reader of the ``tool_call`` sees its outcome inline;
3. exact duplicates from the *same* source position dropped (a source line
   parsed twice, or a one-line-many-events overlap) -- never two distinct
   occurrences that merely share canonical content;
4. events ordered by timestamp (stable, so no-timestamp streams keep their
   file order);
5. a monotonic ``seq`` assigned.

No timestamps are fabricated by default: if a source has none (codex), ``ts``
stays ``None`` and the caller records a warning.  Callers *may* pass
``wall_clock_start`` to synthesise monotonic timestamps when they know the real
run start time.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from .events import CanonicalEvent, EventKind
from .redact import redact


def _canonical(value: Any) -> str:
    """A stable string form of a value, for duplicate detection."""
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)


def _pair_tool_events(events: list[CanonicalEvent]) -> list[CanonicalEvent]:
    """Pair tool calls with their results and merge the outcome into the call.

    Two pairing strategies, in order:

    1. ``call_id`` -- the normal case for both codex (``item.id``) and qodercn
       (``tool_call_id``).
    2. name + order -- a fallback for agents that omit a call id: a result with
       no ``call_id`` matches the nearest preceding unpaired call of the same
       name.

    A result that matches nothing is left as a standalone event (never dropped,
    never an error).
    """
    by_call_id: dict[str, CanonicalEvent] = {}
    for e in events:
        if e.kind == EventKind.TOOL_CALL and e.call_id and e.call_id not in by_call_id:
            by_call_id[e.call_id] = e

    # Fallback bookkeeping: unpaired calls per name, in order.
    unpaired_by_name: dict[str, list[CanonicalEvent]] = {}
    for e in events:
        if e.kind == EventKind.TOOL_CALL and e.name:
            # A call with an id that also exists in by_call_id is "paired-ready";
            # only track name-fallback for those without a usable id.
            if not e.call_id:
                unpaired_by_name.setdefault(e.name, []).append(e)

    def _merge(call: CanonicalEvent, result: CanonicalEvent) -> None:
        if call.output is None:
            call.output = result.output
        elif isinstance(call.output, dict) and isinstance(result.output, dict):
            merged = dict(call.output)
            merged.update(result.output)
            call.output = merged
        # A call's status is provisional until its result arrives: codex marks
        # ``item.started`` as ``in_progress``, which should give way to the
        # result's final ``completed``/``failed``.
        if result.status is not None and (call.status is None or call.status == "in_progress"):
            call.status = result.status

    for e in events:
        if e.kind != EventKind.TOOL_RESULT:
            continue
        call = by_call_id.get(e.call_id) if e.call_id else None
        if call is None and e.name:
            queue = unpaired_by_name.get(e.name)
            if queue:
                call = queue.pop(0)
        if call is not None:
            _merge(call, e)

    return events


def _dedupe(events: list[CanonicalEvent]) -> list[CanonicalEvent]:
    # The key includes the source position so that two *distinct* occurrences
    # that happen to have identical canonical content are kept.  codex's bare
    # ``turn.started`` / ``error`` events have no call_id, no ts and no
    # input/output, so a content-only key would collapse them into one and lose
    # information (e.g. several "Reconnecting... n/5" errors).
    seen: set[tuple] = set()
    out: list[CanonicalEvent] = []
    for e in events:
        key = (
            e.kind.value,
            e.name,
            e.call_id,
            e.role,
            e.ts,
            e.source_ref.file,
            e.source_ref.line,
            _canonical(e.input),
            _canonical(e.output),
        )
        if key in seen:
            continue
        seen.add(key)
        out.append(e)
    return out


def _ts_sort_key(ts: Optional[str]) -> tuple[int, Any]:
    """A sort key for event timestamps, robust to differing offsets.

    ``None`` (no timestamp) sorts first; well-formed ISO-8601 timestamps sort
    by actual time (so ``+08:00`` vs ``Z`` compare correctly rather than
    lexically); anything unparseable sorts last by its raw string.  Naive
    timestamps are assumed to be UTC.
    """
    if ts is None:
        return (0, "")
    try:
        s = ts[:-1] + "+00:00" if ts.endswith("Z") else ts
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (1, dt.astimezone(timezone.utc))
    except (ValueError, OverflowError):
        return (2, ts)


def _order_and_seq(events: list[CanonicalEvent]) -> list[CanonicalEvent]:
    # Stable sort: events with no ts (codex) keep their file order.
    ordered = sorted(events, key=lambda e: _ts_sort_key(e.ts))
    for i, e in enumerate(ordered, start=1):
        e.seq = i
    return ordered


def _synthesize_ts(events: list[CanonicalEvent], start: datetime) -> None:
    """Assign monotonic synthetic timestamps when a source has none.

    Only used when the caller explicitly supplies ``wall_clock_start``.  The
    clock advances only when a timestamp is actually synthesised, so events
    that already carry a ``ts`` do not eat into the gap between synthetic ones.
    """
    step = timedelta(milliseconds=1)
    t = start
    for e in events:
        if e.ts is None:
            e.ts = t.isoformat(timespec="milliseconds")
            t += step


def normalize(
    events: list[CanonicalEvent],
    *,
    wall_clock_start: Optional[datetime] = None,
) -> list[CanonicalEvent]:
    """Redact, pair, dedupe, order, and assign seq to ``events``.

    The event objects are mutated in place; the list itself is rebuilt (and may
    be reordered), so use the returned list.
    """
    for e in events:
        e.input = redact(e.input)
        e.output = redact(e.output)
        e.native = redact(e.native)

    events = _pair_tool_events(events)
    events = _dedupe(events)

    if wall_clock_start is not None:
        _synthesize_ts(events, wall_clock_start)

    return _order_and_seq(events)
