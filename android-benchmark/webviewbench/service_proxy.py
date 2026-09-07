from __future__ import annotations

import argparse
import ipaddress
import json
import select
import socket
import socketserver
import ssl
from datetime import UTC, datetime
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit, urlunsplit


class TargetDenied(ValueError):
    pass


def read_headers(sock: socket.socket, limit: int = 65536) -> bytes:
    data = bytearray()
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(4096)
        if not chunk:
            break
        data.extend(chunk)
        if len(data) > limit:
            raise ValueError("headers too large")
    return bytes(data)


def relay(left: socket.socket, right: socket.socket) -> None:
    sockets = [left, right]
    while True:
        readable, _, _ = select.select(sockets, [], [], 30)
        for source in readable:
            data = source.recv(1024 * 1024)
            if not data:
                return
            (right if source is left else left).sendall(data)


def parse_authority(value: str, default_port: int) -> tuple[str, int]:
    parsed = urlsplit(f"//{value}")
    host = parsed.hostname
    if not host:
        raise ValueError("request target is missing a host")
    try:
        port = parsed.port or default_port
    except ValueError as exc:
        raise ValueError("request target has an invalid port") from exc
    return host.lower().rstrip("."), port


def host_header(headers: bytes) -> str:
    for line in headers.split(b"\r\n")[1:]:
        name, separator, value = line.partition(b":")
        if separator and name.strip().lower() == b"host":
            return value.decode("ascii", "replace").strip()
    raise ValueError("HTTP proxy request is missing a Host header")


def origin_form(target: str) -> str:
    parsed = urlsplit(target)
    if parsed.scheme:
        if parsed.scheme.lower() != "http" or not parsed.hostname:
            raise ValueError("non-CONNECT proxy requests must use HTTP")
        return urlunsplit(("", "", parsed.path or "/", parsed.query, ""))
    return target


def replace_request_target(headers: bytes, target: str) -> bytes:
    first, separator, remainder = headers.partition(b"\r\n")
    method, _, version = first.decode("ascii", "replace").split(" ", 2)
    return f"{method} {target} {version}".encode("ascii") + separator + remainder


def parse_upstream_proxy(value: str | None) -> tuple[str, int] | None:
    if value is None:
        return None
    parsed = urlsplit(value)
    if parsed.scheme.lower() != "http" or not parsed.hostname or parsed.port is None:
        raise ValueError("upstream proxy must be http://host:port")
    return parsed.hostname, parsed.port


def format_authority(host: str, port: int) -> str:
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def validate_public_target(domain: str, port: int, allowed_ports: tuple[int, ...]) -> str:
    if port not in allowed_ports:
        raise TargetDenied(f"TCP port {port} is not allowed")
    try:
        addresses = [ipaddress.ip_address(domain)]
    except ValueError:
        try:
            answers = socket.getaddrinfo(domain, port, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise TargetDenied(f"target DNS resolution failed: {exc}") from exc
        addresses = []
        for answer in answers:
            address = ipaddress.ip_address(answer[4][0])
            if address not in addresses:
                addresses.append(address)
    if not addresses:
        raise TargetDenied("target has no usable IP address")
    public = [str(address) for address in addresses if address.is_global]
    if not public:
        raise TargetDenied(
            "target has no public address: " + ", ".join(str(item) for item in addresses)
        )
    return public[0]


def request_with_body(client: socket.socket, initial: bytes) -> bytes:
    headers, separator, remainder = initial.partition(b"\r\n\r\n")
    if not separator:
        raise ValueError("incomplete HTTP headers")
    content_length = 0
    for line in headers.split(b"\r\n")[1:]:
        name, colon, value = line.partition(b":")
        if not colon:
            raise ValueError("malformed HTTP header")
        lowered = name.strip().lower()
        if lowered == b"transfer-encoding" and value.strip().lower() != b"identity":
            raise ValueError("chunked proxy requests are not supported")
        if lowered == b"content-length":
            content_length = int(value.strip())
    if not 0 <= content_length <= 100 * 1024 * 1024:
        raise ValueError("invalid HTTP request body size")
    body = bytearray(remainder[:content_length])
    while len(body) < content_length:
        chunk = client.recv(min(1024 * 1024, content_length - len(body)))
        if not chunk:
            raise ValueError("incomplete HTTP request body")
        body.extend(chunk)
    return headers + separator + bytes(body)


def sanitize_request_headers(request: bytes, target: str) -> bytes:
    headers, separator, body = request.partition(b"\r\n\r\n")
    lines = headers.split(b"\r\n")
    method, _, version = lines[0].decode("ascii", "replace").split(" ", 2)
    connection_tokens: set[bytes] = set()
    for line in lines[1:]:
        name, colon, value = line.partition(b":")
        if colon and name.strip().lower() == b"connection":
            connection_tokens.update(
                item.strip().lower() for item in value.split(b",") if item.strip()
            )
    blocked = {b"connection", b"proxy-connection", b"proxy-authorization"}
    blocked.update(connection_tokens)
    clean = [f"{method} {target} {version}".encode("ascii")]
    for line in lines[1:]:
        name, colon, _ = line.partition(b":")
        if colon and name.strip().lower() in blocked:
            continue
        clean.append(line)
    clean.append(b"Connection: close")
    return b"\r\n".join(clean) + separator + body


class ProxyServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        address: tuple[str, int],
        route: Path,
        audit: Path,
        upstream_proxy: str | None = None,
        allowed_ports: tuple[int, ...] = (80, 443),
        target_policy: Callable[[str, int], str] | None = None,
    ):
        self.route = route
        self.audit = audit
        self.upstream_proxy = parse_upstream_proxy(upstream_proxy)
        self.target_policy = target_policy or (
            lambda domain, port: validate_public_target(domain, port, allowed_ports)
        )
        super().__init__(address, ProxyHandler)

    def config(self) -> dict:
        try:
            return json.loads(self.route.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    def record(self, payload: dict) -> None:
        payload["timestamp"] = datetime.now(UTC).isoformat()
        with self.audit.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, sort_keys=True) + "\n")


class ProxyHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        try:
            initial = read_headers(self.request)
            first = initial.split(b"\r\n", 1)[0].decode("ascii", "replace")
            method, target, version = first.split(" ", 2)
            config = self.server.config()  # type: ignore[attr-defined]
            if method.upper() == "CONNECT":
                self._connect(target, config)
            else:
                self._http(method, target, version, initial, config)
        except (OSError, ssl.SSLError, ValueError, KeyError) as exc:
            self.server.record({"kind": "error", "detail": str(exc)})  # type: ignore[attr-defined]

    def _connect(self, target: str, config: dict) -> None:
        domain, port = parse_authority(target, 443)
        domains = config.get("domains", {})
        if domain not in domains:
            try:
                public_address = self.server.target_policy(domain, port)  # type: ignore[attr-defined]
            except TargetDenied as exc:
                self.server.record(  # type: ignore[attr-defined]
                    {
                        "kind": "target-denied", "domain": domain,
                        "port": port, "reason": str(exc),
                    }
                )
                self.request.sendall(
                    b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n"
                )
                return
            proxy = self.server.upstream_proxy  # type: ignore[attr-defined]
            destination = proxy or (public_address, port)
            with socket.create_connection(destination, timeout=10) as upstream:
                if proxy:
                    authority = format_authority(public_address, port)
                    upstream.sendall((
                        f"CONNECT {authority} HTTP/1.1\r\n"
                        f"Host: {authority}\r\n"
                        "Proxy-Connection: Keep-Alive\r\n\r\n"
                    ).encode("ascii"))
                    response = read_headers(upstream)
                    status = response.split(b"\r\n", 1)[0].split()
                    if len(status) < 2 or not status[1].startswith(b"2"):
                        self.request.sendall(response)
                        self.server.record(  # type: ignore[attr-defined]
                            {
                                "kind": "upstream-denied",
                                "domain": domain,
                                "port": port,
                            }
                        )
                        return
                self.request.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                self.server.record(  # type: ignore[attr-defined]
                    {
                        "kind": "passthrough",
                        "domain": domain,
                        "port": port,
                        "via_upstream_proxy": bool(proxy),
                        "resolved_address": public_address,
                    }
                )
                relay(self.request, upstream)
            return

        backend = config.get("backend")
        if not backend:
            self.server.record({"kind": "denied", "domain": domain})  # type: ignore[attr-defined]
            self.request.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
            return
        domain_config = domains[domain]
        self.request.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(domain_config["cert"], domain_config["key"])
        with context.wrap_socket(self.request, server_side=True) as client:
            request_data = read_headers(client)
            first_http = request_data.split(b"\r\n", 1)[0].decode("ascii", "replace")
            with socket.create_connection(
                (backend["host"], int(backend["port"])), timeout=10
            ) as upstream:
                upstream.sendall(request_data)
                self.server.record(  # type: ignore[attr-defined]
                    {
                        "kind": "request",
                        "domain": domain,
                        "request": first_http,
                        "backend": backend,
                    }
                )
                relay(client, upstream)

    def _http(
        self, method: str, target: str, version: str, initial: bytes, config: dict
    ) -> None:
        parsed = urlsplit(target)
        authority = parsed.netloc if parsed.scheme else host_header(initial)
        domain, port = parse_authority(authority, 80)
        domains = config.get("domains", {})
        backend = config.get("backend") if domain in domains else None
        if domain in domains and not backend:
            self.server.record({"kind": "denied", "domain": domain})  # type: ignore[attr-defined]
            self.request.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
            return
        public_address = domain
        if domain not in domains:
            try:
                public_address = self.server.target_policy(domain, port)  # type: ignore[attr-defined]
            except TargetDenied as exc:
                self.server.record(  # type: ignore[attr-defined]
                    {
                        "kind": "target-denied", "domain": domain,
                        "port": port, "reason": str(exc),
                    }
                )
                self.request.sendall(
                    b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n"
                )
                return
        proxy = self.server.upstream_proxy  # type: ignore[attr-defined]
        destination = (
            (backend["host"], int(backend["port"]))
            if backend
            else (proxy or (public_address, port))
        )
        if not backend and proxy:
            proxy_authority = format_authority(public_address, port)
            proxy_target = f"http://{proxy_authority}{origin_form(target)}"
            request_target = proxy_target
        else:
            request_target = origin_form(target)
        request_data = sanitize_request_headers(
            request_with_body(self.request, initial), request_target
        )
        with socket.create_connection(destination, timeout=10) as upstream:
            upstream.sendall(request_data)
            self.server.record(  # type: ignore[attr-defined]
                {
                    "kind": "request" if backend else "passthrough",
                    "domain": domain,
                    "request": f"{method} {origin_form(target)} {version}",
                    **(
                        {"backend": backend}
                        if backend
                        else {"port": port, "via_upstream_proxy": bool(proxy)}
                    ),
                }
            )
            while data := upstream.recv(1024 * 1024):
                self.request.sendall(data)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--route", type=Path, required=True)
    parser.add_argument("--audit", type=Path, required=True)
    parser.add_argument("--upstream-proxy")
    parser.add_argument("--allowed-ports", default="80,443")
    args = parser.parse_args()
    args.audit.parent.mkdir(parents=True, exist_ok=True)
    allowed_ports = tuple(int(item) for item in args.allowed_ports.split(",") if item)
    ProxyServer(
        (args.host, args.port), args.route, args.audit, args.upstream_proxy,
        allowed_ports,
    ).serve_forever()


if __name__ == "__main__":
    main()
