from __future__ import annotations

import argparse
import json
import select
import socket
import socketserver
import ssl
from datetime import UTC, datetime
from pathlib import Path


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


class ProxyServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address: tuple[str, int], route: Path, audit: Path):
        self.route = route
        self.audit = audit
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
            method, target, _ = first.split(" ", 2)
            if method.upper() != "CONNECT":
                self.request.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                return
            domain = target.rsplit(":", 1)[0].lower()
            config = self.server.config()  # type: ignore[attr-defined]
            domain_config = config.get("domains", {}).get(domain)
            backend = config.get("backend")
            if not domain_config or not backend:
                self.server.record({"kind": "denied", "domain": domain})  # type: ignore[attr-defined]
                self.request.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                return
            self.request.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(domain_config["cert"], domain_config["key"])
            with context.wrap_socket(self.request, server_side=True) as client:
                request_data = read_headers(client)
                first_http = request_data.split(b"\r\n", 1)[0].decode("ascii", "replace")
                with socket.create_connection((backend["host"], int(backend["port"])), timeout=10) as upstream:
                    upstream.sendall(request_data)
                    self.server.record(  # type: ignore[attr-defined]
                        {"kind": "request", "domain": domain, "request": first_http, "backend": backend}
                    )
                    relay(client, upstream)
        except (OSError, ssl.SSLError, ValueError, KeyError) as exc:
            self.server.record({"kind": "error", "detail": str(exc)})  # type: ignore[attr-defined]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--route", type=Path, required=True)
    parser.add_argument("--audit", type=Path, required=True)
    args = parser.parse_args()
    args.audit.parent.mkdir(parents=True, exist_ok=True)
    ProxyServer((args.host, args.port), args.route, args.audit).serve_forever()


if __name__ == "__main__":
    main()
