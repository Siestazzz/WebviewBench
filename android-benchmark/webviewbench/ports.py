"""Lease free TCP port ranges while retaining the existing base + slot mapping."""
from __future__ import annotations

import errno
import fcntl
import os
import socket
import tempfile
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Iterator

from .config import Settings

PORT_FIELDS = (
    "emulator_port_base", "adb_server_port_base", "service_proxy_port_base",
    "loopback_relay_port_base",
)


def runtime_ports(settings: Settings) -> dict[str, int]:
    return {field: getattr(settings, field) for field in PORT_FIELDS}


def _probe(port: int) -> list[socket.socket]:
    sockets = []
    try:
        # Wildcard binds also detect listeners on a specific interface.
        for family, address in ((socket.AF_INET, "0.0.0.0"), (socket.AF_INET6, "::")):
            try:
                sock = socket.socket(family, socket.SOCK_STREAM)
            except OSError as exc:
                if family == socket.AF_INET6 and exc.errno in (errno.EAFNOSUPPORT, errno.EPROTONOSUPPORT):
                    continue
                raise
            sockets.append(sock)
            # Match reusable servers: TIME_WAIT is not an active port owner.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if family == socket.AF_INET6:
                sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            sock.bind((address, port))
            sock.listen(1)
        return sockets
    except BaseException:
        for sock in sockets:
            sock.close()
        raise


def ensure_ports_free(ports: list[int]) -> None:
    """Reject a late external claimant before starting or reusing an ADB server."""
    probes = []
    try:
        for port in ports:
            try:
                probes.extend(_probe(port))
            except OSError as exc:
                raise RuntimeError(f"Reserved TCP port {port} was claimed before device startup") from exc
    finally:
        for sock in probes:
            sock.close()


def _lease_range(base: int, width: int, step: int, lock_root: Path) -> tuple[int, list[int]]:
    for candidate in range(base, 65536 - width + 1, step):
        locks, probes = [], []
        try:
            for port in range(candidate, candidate + width):
                fd = os.open(lock_root / f"{port}.lock", os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
                locks.append(fd)
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                probes.extend(_probe(port))
        except OSError as exc:
            for fd in locks:
                os.close(fd)
            if exc.errno not in (errno.EADDRINUSE, errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
                raise
        else:
            return candidate, locks
        finally:
            for sock in probes:
                sock.close()
    raise RuntimeError(f"No free TCP range of {width} ports at or above {base}")


@contextmanager
def reserve_port_ranges(settings: Settings, *, lock_root: Path | None = None) -> Iterator[Settings]:
    """Hold advisory locks across the whole stage, including all parallel slots.

    Cooperating benchmark processes, even with different state roots, cannot
    select the same ports before their services actually start listening.
    """
    root = lock_root or Path(tempfile.gettempdir()) / f"webviewbench-ports-{os.getuid()}"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    locks, selected = [], {}
    try:
        for field in PORT_FIELDS:
            width = settings.max_concurrency * (2 if field == "emulator_port_base" else 1)
            step = 2 if field == "emulator_port_base" else 1
            base = getattr(settings, field)
            if base < 1 or width < 1 or base + width - 1 > 65535 or (step == 2 and base % 2):
                raise ValueError(f"Invalid TCP range for {field}: base={base}, width={width}")
            selected[field], handles = _lease_range(base, width, step, root)
            locks.extend(handles)
        yield replace(settings, **selected)
    finally:
        for fd in locks:
            os.close(fd)
