import json
import socket
import socketserver
import threading
from contextlib import contextmanager
from pathlib import Path

import pytest

from webviewbench.service_proxy import (
    ProxyServer,
    TargetDenied,
    read_headers,
    sanitize_request_headers,
    validate_public_target,
)


class EchoHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        self.request.sendall(self.request.recv(1024))


class HttpHandler(socketserver.BaseRequestHandler):
    request_line = b""

    def handle(self) -> None:
        type(self).request_line = read_headers(self.request).split(b"\r\n", 1)[0]
        self.request.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")


class UpstreamConnectHandler(socketserver.BaseRequestHandler):
    request_line = b""

    def handle(self) -> None:
        headers = read_headers(self.request)
        type(self).request_line = headers.split(b"\r\n", 1)[0]
        self.request.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        self.request.sendall(self.request.recv(1024))


@contextmanager
def running(server):
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def proxy(tmp_path: Path, route: dict) -> ProxyServer:
    route_path = tmp_path / "route.json"
    route_path.write_text(json.dumps(route), encoding="utf-8")
    return ProxyServer(
        ("127.0.0.1", 0), route_path, tmp_path / "audit.jsonl",
        target_policy=lambda domain, port: domain,
    )


def upstream_proxy(tmp_path: Path, route: dict, address: tuple[str, int]) -> ProxyServer:
    route_path = tmp_path / "route.json"
    route_path.write_text(json.dumps(route), encoding="utf-8")
    return ProxyServer(
        ("127.0.0.1", 0),
        route_path,
        tmp_path / "audit.jsonl",
        f"http://127.0.0.1:{address[1]}",
        target_policy=lambda domain, port: domain,
    )


def test_unregistered_connect_is_transparently_passed_through(tmp_path: Path) -> None:
    upstream = socketserver.ThreadingTCPServer(("127.0.0.1", 0), EchoHandler)
    with running(upstream) as upstream_address, running(
        proxy(tmp_path, {"domains": {}, "backend": None})
    ) as proxy_address:
        with socket.create_connection(proxy_address) as client:
            client.sendall(
                f"CONNECT 127.0.0.1:{upstream_address[1]} HTTP/1.1\r\n\r\n".encode()
            )
            assert read_headers(client).startswith(b"HTTP/1.1 200")
            client.sendall(b"hello")
            assert client.recv(5) == b"hello"

    audit = json.loads((tmp_path / "audit.jsonl").read_text().splitlines()[0])
    assert audit["kind"] == "passthrough"
    assert audit["domain"] == "127.0.0.1"


def test_registered_domain_without_backend_is_not_leaked_upstream(tmp_path: Path) -> None:
    with running(
        proxy(tmp_path, {"domains": {"registered.example": {}}, "backend": None})
    ) as proxy_address:
        with socket.create_connection(proxy_address) as client:
            client.sendall(b"CONNECT registered.example:443 HTTP/1.1\r\n\r\n")
            assert read_headers(client).startswith(b"HTTP/1.1 403")

    audit = json.loads((tmp_path / "audit.jsonl").read_text().splitlines()[0])
    assert audit["kind"] == "denied"


def test_unregistered_plain_http_is_passed_through(tmp_path: Path) -> None:
    upstream = socketserver.ThreadingTCPServer(("127.0.0.1", 0), HttpHandler)
    with running(upstream) as upstream_address, running(
        proxy(tmp_path, {"domains": {}, "backend": None})
    ) as proxy_address:
        with socket.create_connection(proxy_address) as client:
            client.sendall(
                f"GET http://127.0.0.1:{upstream_address[1]}/health?q=1 HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{upstream_address[1]}\r\nConnection: close\r\n\r\n".encode()
            )
            response = bytearray()
            while chunk := client.recv(1024):
                response.extend(chunk)
    assert bytes(response).startswith(b"HTTP/1.1 200")
    assert HttpHandler.request_line == b"GET /health?q=1 HTTP/1.1"


def test_unregistered_connect_uses_configured_upstream_proxy(tmp_path: Path) -> None:
    upstream = socketserver.ThreadingTCPServer(("127.0.0.1", 0), UpstreamConnectHandler)
    with running(upstream) as upstream_address, running(
        upstream_proxy(tmp_path, {"domains": {}, "backend": None}, upstream_address)
    ) as proxy_address:
        with socket.create_connection(proxy_address) as client:
            client.sendall(b"CONNECT public.example:443 HTTP/1.1\r\n\r\n")
            assert read_headers(client).startswith(b"HTTP/1.1 200")
            client.sendall(b"hello")
            assert client.recv(5) == b"hello"

    assert UpstreamConnectHandler.request_line == b"CONNECT public.example:443 HTTP/1.1"
    audit = json.loads((tmp_path / "audit.jsonl").read_text().splitlines()[0])
    assert audit["via_upstream_proxy"] is True


def test_unregistered_http_uses_absolute_form_with_upstream_proxy(tmp_path: Path) -> None:
    upstream = socketserver.ThreadingTCPServer(("127.0.0.1", 0), HttpHandler)
    with running(upstream) as upstream_address, running(
        upstream_proxy(tmp_path, {"domains": {}, "backend": None}, upstream_address)
    ) as proxy_address:
        with socket.create_connection(proxy_address) as client:
            client.sendall(
                b"GET /health?q=1 HTTP/1.1\r\n"
                b"Host: public.example:8080\r\nConnection: close\r\n\r\n"
            )
            assert read_headers(client).startswith(b"HTTP/1.1 200")

    assert HttpHandler.request_line == b"GET http://public.example:8080/health?q=1 HTTP/1.1"


def test_private_and_unapproved_port_targets_are_denied() -> None:
    for target in ("127.0.0.1", "10.0.2.2", "169.254.169.254", "192.168.1.1"):
        with pytest.raises(TargetDenied):
            validate_public_target(target, 443, (80, 443))
    with pytest.raises(TargetDenied, match="port 22"):
        validate_public_target("8.8.8.8", 22, (80, 443))


def test_mixed_dns_answers_select_a_public_address(monkeypatch) -> None:
    monkeypatch.setattr(
        "webviewbench.service_proxy.socket.getaddrinfo",
        lambda *args, **kwargs: [
            (2, 1, 6, "", ("192.168.1.1", 443)),
            (2, 1, 6, "", ("8.8.8.8", 443)),
        ],
    )
    assert validate_public_target("mixed.example", 443, (443,)) == "8.8.8.8"


def test_proxy_headers_are_removed_and_connection_is_closed() -> None:
    request = (
        b"GET http://public.example/path HTTP/1.1\r\n"
        b"Host: public.example\r\n"
        b"Proxy-Authorization: Basic secret\r\n"
        b"Proxy-Connection: keep-alive\r\n"
        b"Connection: keep-alive, X-Hop\r\n"
        b"X-Hop: secret\r\n\r\n"
    )
    clean = sanitize_request_headers(request, "/path")
    assert clean.startswith(b"GET /path HTTP/1.1\r\n")
    assert b"Proxy-Authorization" not in clean
    assert b"Proxy-Connection" not in clean
    assert b"X-Hop" not in clean
    assert clean.count(b"Connection: close") == 1
