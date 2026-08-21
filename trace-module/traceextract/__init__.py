"""traceextract -- extract + normalise + store + archive agent traces.

A small, dependency-free module that turns each supported agent's raw trace
into a unified :class:`~traceextract.events.CanonicalEvent` stream, stores it as
per-session JSONL + a SQLite index (idempotent: unchanged source is skipped,
changed source is rebuilt), and archives the raw source with sha256 provenance.

Use it as a library (``from traceextract.pipeline import run``) or from the
command line (``python -m traceextract extract --run-root ... --out ...``).
"""

from . import events  # noqa: F401
from .pipeline import run  # noqa: F401

__version__ = "0.1.0"
__all__ = ["run", "events", "__version__"]
