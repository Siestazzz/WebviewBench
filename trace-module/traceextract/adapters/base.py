"""Adapter interface: one adapter per agent.

An adapter does exactly two things, always read-only:

* ``discover`` -- find sessions for this agent under a search root and return
  them as :class:`DiscoveredSession` objects (no parsing yet).
* ``extract``  -- parse one discovered session into a list of
  :class:`CanonicalEvent` and an honest :class:`Completeness` grade.

The point of the two-step split is that ``discover`` is *format-agnostic*: it can
look in the benchmark's captured logs *and* in the agent's native on-disk
location, and report whatever it finds with a ``source_kind``.  ``extract`` then
does not care where the files came from, only what they contain.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
import json
from typing import ClassVar, Optional

from ..events import DiscoveredSession, ExtractionResult


class BaseAdapter(ABC):
    """Abstract base class for every agent adapter.

    Subclasses set :attr:`agent` to the short name used across the module
    (``"codex"``, ``"qodercn"``, ...).  They must remain read-only with respect
    to the source files: we copy for archival, never move or modify in place.
    """

    agent: ClassVar[str]

    def __init__(self, run_root: Path):
        self.run_root = Path(run_root)

    def run_dirs(self) -> list[Path]:
        root = self.run_root
        if any((root / name).is_dir() for name in ("logs", "judge-logs")):
            return [root]
        if not root.is_dir():
            return []
        try:
            children = list(root.iterdir())
        except PermissionError:
            return []
        found: list[Path] = []
        for path in children:
            try:
                if any((path / name).is_dir() for name in ("logs", "judge-logs")):
                    found.append(path)
            except PermissionError:
                continue
        return sorted(found)

    @staticmethod
    def role_log_dirs(run_dir: Path) -> list[tuple[str, Path]]:
        return [
            (role, path)
            for role, path in (
                ("test", run_dir / "logs"),
                ("judge", run_dir / "judge-logs"),
            )
            if path.is_dir()
        ]

    @staticmethod
    def agent_hint(run_dir: Path, log_dir: Path | None = None) -> Optional[str]:
        """Read only the runner metadata used to disambiguate console formats."""
        logs = log_dir or run_dir / "logs"
        candidates = [run_dir / "metadata.json", logs / "agent.json"]
        candidates.extend(sorted(logs.glob("judge-*.json")))
        for path in candidates:
            try:
                metadata = json.loads(path.read_text(encoding="utf-8"))
                value = metadata.get("provider", metadata.get("agent"))
            except (OSError, json.JSONDecodeError, AttributeError):
                continue
            if isinstance(value, str):
                return value
        return None

    @abstractmethod
    def discover(self) -> list[DiscoveredSession]:
        """Find this agent's sessions under ``run_root``.

        ``run_root`` may be either a single session/run directory (containing a
        ``logs/`` subdirectory) or a parent directory full of run directories.
        """
        raise NotImplementedError

    @abstractmethod
    def extract(self, session: DiscoveredSession) -> ExtractionResult:
        """Parse ``session.files`` into canonical events."""
        raise NotImplementedError


# --------------------------------------------------------------------------
# Registry
# --------------------------------------------------------------------------

# Populated by ``adapters/__init__.py`` so the pipeline can look an adapter up
# by its ``agent`` name without importing every module up front.
_REGISTRY: dict[str, type[BaseAdapter]] = {}


def register(cls: type[BaseAdapter]) -> type[BaseAdapter]:
    _REGISTRY[cls.agent] = cls
    return cls


def get_adapter(agent: str, run_root: Path) -> BaseAdapter:
    """Return an adapter instance for ``agent``, or raise ``KeyError``.

    ``KeyError`` (not a bespoke exception) keeps the CLI's error path simple: an
    unknown agent is just "there is no adapter for that name yet".
    """
    try:
        cls = _REGISTRY[agent]
    except KeyError:
        known = ", ".join(sorted(_REGISTRY)) or "(none)"
        raise KeyError(
            f"unknown agent {agent!r}; known adapters: {known}"
        ) from None
    return cls(run_root)


def known_agents() -> list[str]:
    return sorted(_REGISTRY)
