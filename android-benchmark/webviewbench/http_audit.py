"""HTTP/1 forwarding for registered services, including persistent TLS clients."""
from __future__ import annotations

import base64
import fcntl
import json
import os
import select
import socket
from datetime import UTC, datetime
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit, urlunsplit

import h11


MAX_BODY = 100 * 1024 * 1024


def record_request(path: Path, payload: dict) -> None:
    """Serialize complete JSON lines across domain and loopback processes."""
    event = {**payload, "timestamp": datetime.now(UTC).isoformat()}
    data = (json.dumps(event, sort_keys=True) + "\n").encode()
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        remaining = memoryview(data)
        while remaining:
            written = os.write(fd, remaining)
            if not written:
                raise OSError("incomplete audit append")
            remaining = remaining[written:]
    finally:
        os.close(fd)


def _event(connection: h11.Connection, sock: socket.socket):
    while True:
        event = connection.next_event()
        if event is not h11.NEED_DATA:
            return event
        connection.receive_data(sock.recv(65536))


def _send(connection: h11.Connection, sock: socket.socket, event) -> None:
    data = connection.send(event)
    if data:
        sock.sendall(data)


def _headers(headers, *, upgrade: bool = False):
    tokens = {
        item.strip().lower()
        for name, value in headers if name.lower() == b"connection"
        for item in value.split(b",")
    }
    blocked = {b"connection", b"proxy-connection", b"proxy-authorization",
               b"keep-alive", b"te", b"trailer", b"transfer-encoding"} | tokens
    if upgrade:
        blocked -= {b"connection", b"upgrade"}
    return [(name, value) for name, value in headers if name.lower() not in blocked]


def _tunnel(client, upstream, downstream, outgoing) -> None:
    # h11 may have already read bytes following the Upgrade handshake.
    to_backend, _ = downstream.trailing_data
    to_client, _ = outgoing.trailing_data
    if to_backend:
        upstream.sendall(to_backend)
    if to_client:
        client.sendall(to_client)
    while True:
        if hasattr(client, "pending") and client.pending():
            readable = [client]
        else:
            readable, _, _ = select.select([client, upstream], [], [], 30)
        for source in readable:
            data = source.recv(65536)
            if not data:
                return
            (upstream if source is client else client).sendall(data)


def forward_http(
    client: socket.socket,
    backend: dict,
    record: Callable[[dict], None],
    *,
    route_type: str,
    scheme: str,
    domain: str | None = None,
    device_port: int | None = None,
    initial: bytes = b"",
    resolve: Callable | None = None,
) -> None:
    """Decode framing, stream bodies, and audit every request on this connection.

    The destination is fixed by the registered route, never by the Host header.
    A separate backend connection per request permits even HTTP/1.0 services to
    serve persistent clients; h11 reframes close-delimited/chunked responses.
    """
    client.settimeout(30)
    downstream = h11.Connection(h11.SERVER, max_incomplete_event_size=65536)
    if initial:
        downstream.receive_data(initial)
    while True:
        request = _event(downstream, client)
        if isinstance(request, h11.ConnectionClosed):
            return
        if not isinstance(request, h11.Request):
            raise ValueError("expected an HTTP request")
        method = request.method.decode("ascii")
        target = request.target.decode("ascii")
        parsed = urlsplit(target)
        target = urlunsplit(("", "", parsed.path or "/", parsed.query, "")) if parsed.scheme else target
        authority = next((value.decode("ascii") for name, value in request.headers if name == b"host"),
                         domain or f"127.0.0.1:{device_port}")
        route_backend, audit_domain, forward_target = backend, domain, target
        if resolve is not None:
            resolved = resolve(request.target.decode("ascii"), authority)
            if resolved is None:
                _send(downstream, client, h11.Response(status_code=403, headers=[
                    (b"content-length", b"0"), (b"connection", b"close")]))
                _send(downstream, client, h11.EndOfMessage())
                return
            route_backend, audit_domain, forward_target = resolved
        upgrade = any(name == b"upgrade" for name, _ in request.headers)
        headers = _headers(request.headers, upgrade=upgrade)
        if not any(name == b"host" for name, _ in headers):
            headers.append((b"host", authority.encode("ascii")))
        if any(name == b"transfer-encoding" for name, _ in request.headers):
            headers.append((b"transfer-encoding", b"chunked"))
        # We acknowledge Expect locally, before consuming the request body.
        if downstream.they_are_waiting_for_100_continue:
            _send(downstream, client, h11.InformationalResponse(status_code=100, headers=[]))
        headers = [(name, value) for name, value in headers if name != b"expect"]
        if not upgrade:
            headers.append((b"connection", b"close"))
        with socket.create_connection((route_backend["host"], int(route_backend["port"])), timeout=10) as upstream:
            upstream.settimeout(30)
            outgoing = h11.Connection(h11.CLIENT, max_incomplete_event_size=65536)
            _send(outgoing, upstream, h11.Request(method=request.method, target=forward_target.encode("ascii"), headers=headers))
            audited = resolve is None or audit_domain is not None
            payload = {
                "kind": "request", "route_type": route_type, "scheme": scheme,
                "domain": audit_domain or urlsplit("//" + authority).hostname, "authority": authority,
                "method": method, "path": target,
                "request": f"{method} {target} HTTP/{request.http_version.decode('ascii')}",
                "backend": route_backend,
                "headers": [[name.decode("latin-1"), value.decode("latin-1")]
                            for name, value in request.headers.raw_items()],
                **({"device_port": device_port} if device_port is not None else {}),
            }
            body = bytearray()
            size = 0
            complete = False
            trailers = []
            try:
                while True:
                    event = _event(downstream, client)
                    if isinstance(event, h11.Data):
                        size += len(event.data)
                        if size > MAX_BODY:
                            raise ValueError("HTTP request body exceeds 100 MiB")
                        if audited:
                            body.extend(event.data)
                        _send(outgoing, upstream, event)
                    elif isinstance(event, h11.EndOfMessage):
                        trailers = [[name.decode("latin-1"), value.decode("latin-1")]
                                    for name, value in event.headers.raw_items()]
                        _send(outgoing, upstream, event)
                        complete = True
                        break
                    else:
                        raise ValueError("incomplete HTTP request body")
            finally:
                if audited:
                    try:
                        content = body.decode("utf-8")
                        encoding = "utf-8"
                    except UnicodeDecodeError:
                        content = base64.b64encode(body).decode("ascii")
                        encoding = "base64"
                    record({**payload, "body": content, "body_encoding": encoding,
                            "body_bytes": len(body), "body_complete": complete,
                            "trailers": trailers})
            while True:
                event = _event(outgoing, upstream)
                if isinstance(event, h11.InformationalResponse):
                    _send(downstream, client, h11.InformationalResponse(
                        status_code=event.status_code, reason=event.reason,
                        headers=_headers(event.headers, upgrade=event.status_code == 101),
                    ))
                    if event.status_code == 101:
                        _tunnel(client, upstream, downstream, outgoing)
                        return
                elif isinstance(event, h11.Response):
                    _send(downstream, client, h11.Response(
                        status_code=event.status_code, reason=event.reason,
                        headers=_headers(event.headers),
                    ))
                elif isinstance(event, (h11.Data, h11.EndOfMessage)):
                    _send(downstream, client, event)
                    if isinstance(event, h11.EndOfMessage):
                        break
                else:
                    raise ValueError("incomplete HTTP response")
        if downstream.our_state is h11.MUST_CLOSE or downstream.their_state is h11.MUST_CLOSE:
            return
        downstream.start_next_cycle()
