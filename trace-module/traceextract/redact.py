"""Best-effort secret redaction.

Trace files often contain credentials (API keys, bearer tokens, cookies, JWTs).
Before any event hits the JSONL store or SQLite index we scrub the obvious ones.

This is deliberately conservative and best-effort: it catches the common,
high-signal shapes and never crashes on unexpected input.  The **raw archive**
is *not* redacted -- see :mod:`traceextract.archive` for why (provenance /
sha256 integrity), and the README for the access-control note.
"""

from __future__ import annotations

import re
from typing import Any

_REDACTED = "<REDACTED>"

# Patterns where the *entire* match is the secret (no key prefix to keep).
_WHOLE_SECRETS: list[tuple[re.Pattern, str]] = [
    (re.compile(r'\b(sk-ant-[A-Za-z0-9_\-]{10,})\b'), "api_key"),   # Anthropic
    (re.compile(r'\b(sk-[A-Za-z0-9]{10,})\b'), "api_key"),           # OpenAI & similar
    (re.compile(r'\b(gh[pousr]_[A-Za-z0-9]{20,})\b'), "token"),      # GitHub
    (re.compile(r'\b(AKIA[0-9A-Z]{16})\b'), "aws_key"),              # AWS access key id
    (re.compile(r'\beyJ[A-Za-z0-9._\-]{10,}\b'), "jwt"),             # JWT
]

# Patterns with a key prefix to keep: group(1) = prefix (kept), group(2) = value
# (replaced).  Applied first so a `KEY=value` assignment is caught as a whole and
# the whole-secret patterns above don't then re-match inside the redacted value.
_PREFIXED_SECRETS: list[tuple[re.Pattern, str]] = [
    (re.compile(r'(?i)(authorization\s*[:=]\s*(?:bearer\s+)?)([A-Za-z0-9._\-+/=]{8,})'), "auth"),
    (re.compile(
        r'(?i)(\b(?:api[_-]?key|access[_-]?token|auth[_-]?token|secret|password|passwd)\b'
        r'\s*[:=]\s*["\']?)([^\s"\'},]{6,})'
    ), "secret"),
]


def redact_text(text: str) -> str:
    """Redact a single string, best-effort."""
    for pattern, label in _PREFIXED_SECRETS:
        text = pattern.sub(lambda m: f"{m.group(1)}{_REDACTED}:{label}", text)
    for pattern, label in _WHOLE_SECRETS:
        text = pattern.sub(f"{_REDACTED}:{label}", text)
    return text


def redact(value: Any) -> Any:
    """Recursively redact strings inside dicts/lists/strings.

    Returns a new structure; the input is not mutated.  Non-string scalars
    (ints, bools, None) pass through unchanged.
    """
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {k: redact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value
