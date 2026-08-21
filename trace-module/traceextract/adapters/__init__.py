"""Agent adapters.

Importing this package registers every built-in adapter with the registry in
:mod:`traceextract.adapters.base`.  To add a new agent (e.g. ``claude``), write a
subclass of :class:`BaseAdapter`, give it an ``agent`` name, decorate it with
``@register``, and import it here.
"""

from .base import BaseAdapter, get_adapter, known_agents, register
from . import codex  # noqa: F401  (import for side effect: registration)
from . import qodercn  # noqa: F401
from . import claude  # noqa: F401

__all__ = ["BaseAdapter", "get_adapter", "known_agents", "register"]
