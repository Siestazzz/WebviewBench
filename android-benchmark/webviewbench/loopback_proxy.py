"""Dual HTTP/HTTPS reverse proxy for a single registered device loopback port."""
from __future__ import annotations

import argparse
import socket
import socketserver
import ssl
import sys
from pathlib import Path

import h11

if __package__:
    from .http_audit import forward_http, record_request
else:
    from http_audit import forward_http, record_request


class LoopbackServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address, backend: dict, audit: Path, cert: Path, key: Path, device_port: int):
        self.backend = backend
        self.audit = audit
        self.device_port = device_port
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.tls.load_cert_chain(cert, key)
        self.tls.set_alpn_protocols(["http/1.1"])
        super().__init__(address, LoopbackHandler)


class LoopbackHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        try:
            self.request.settimeout(30)
            first = self.request.recv(1, socket.MSG_PEEK)
            if not first:
                return
            tls = first == b"\x16"
            client = self.server.tls.wrap_socket(self.request, server_side=True) if tls else self.request
            with client:
                forward_http(
                    client, self.server.backend,
                    lambda event: record_request(self.server.audit, event),
                    route_type="loopback", scheme="https" if tls else "http",
                    device_port=self.server.device_port,
                )
        except (OSError, ValueError, h11.ProtocolError) as exc:
            # Diagnostics are separate from the registered-request audit.
            print(f"[loopback-proxy] {exc}", file=sys.stderr, flush=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--listen-host", default="127.0.0.1")
    parser.add_argument("--listen-port", required=True, type=int)
    parser.add_argument("--target-host", required=True)
    parser.add_argument("--target-port", required=True, type=int)
    parser.add_argument("--device-port", required=True, type=int)
    parser.add_argument("--mode", required=True)
    parser.add_argument("--container", required=True)
    parser.add_argument("--audit", required=True, type=Path)
    parser.add_argument("--cert", required=True, type=Path)
    parser.add_argument("--key", required=True, type=Path)
    args = parser.parse_args()
    LoopbackServer(
        (args.listen_host, args.listen_port),
        {"host": args.target_host, "port": args.target_port, "mode": args.mode, "container": args.container},
        args.audit, args.cert, args.key, args.device_port,
    ).serve_forever()


if __name__ == "__main__":
    main()
