"""No model calls: real sockets, TLS verification, framing and route isolation."""
import http.client
import json
import socket
import socketserver
import ssl
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from webviewbench.certificates import CertificateManager
from webviewbench.loopback_proxy import LoopbackServer
from webviewbench.service_proxy import ProxyServer
from webviewbench.http_audit import record_request


@contextmanager
def running(server):
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


class Service(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.do_POST()

    def do_HEAD(self):
        self.do_POST()

    def do_POST(self):
        if self.headers.get("Transfer-Encoding") == "chunked":
            chunks = []
            while True:
                size = int(self.rfile.readline().strip(), 16)
                if not size:
                    while self.rfile.readline() != b"\r\n":
                        pass
                    break
                chunks.append(self.rfile.read(size))
                assert self.rfile.read(2) == b"\r\n"
            body = b"".join(chunks)
        else:
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        payload = json.dumps({"path": self.path, "host": self.headers["Host"], "body": body.decode("utf-8", errors="replace")}).encode()
        self.send_response(200)
        if self.path == "/chunked":
            self.send_header("Transfer-Encoding", "chunked")
        elif self.path != "/close-delimited":
            self.send_header("Content-Length", str(len(payload)))
        else:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        if self.command != "HEAD":
            if self.path == "/chunked":
                self.wfile.write(f"{len(payload):x}\r\n".encode() + payload + b"\r\n0\r\n\r\n")
            else:
                self.wfile.write(payload)


@pytest.fixture
def certificates(tmp_path):
    manager = CertificateManager(tmp_path, None, 19000)
    directory = manager._cert_dir("fixture")
    directory.mkdir(parents=True)
    manager._ensure_ca("fixture", directory)
    manager._ensure_leaf("loopback", directory, san="IP:127.0.0.1,IP:::1,DNS:localhost")
    manager._ensure_leaf("registered.example", directory)
    return directory


def context(certificates):
    return ssl.create_default_context(cafile=str(certificates / "ca.cert.pem"))


def server(tmp_path, certificates, backend):
    return LoopbackServer(("127.0.0.1", 0), backend, tmp_path / "audit.jsonl",
                          certificates / "loopback.cert.pem", certificates / "loopback.key.pem", 20080)


@pytest.mark.parametrize("tls", [False, True])
def test_loopback_persistent_requests_bodies_and_host(tmp_path, certificates, tls):
    with running(ThreadingHTTPServer(("127.0.0.1", 0), Service)) as address:
        backend = {"host": address[0], "port": address[1], "mode": "final-judge"}
        with running(server(tmp_path, certificates, backend)) as proxy:
            client = (http.client.HTTPSConnection(*proxy, context=context(certificates), timeout=5) if tls
                      else http.client.HTTPConnection(*proxy, timeout=5))
            connection = None
            for method, path, body, chunked in [
                ("GET", "/health?q=1", None, False),
                ("POST", "/collect", "actual-data", False),
                ("POST", "/chunked", [b"first", b"second"], True),
                ("GET", "/close-delimited", None, False),
                ("HEAD", "/head", None, False),
                ("GET", "/last", None, False),
            ]:
                client.request(method, path, body=body, headers={"Host": "127.0.0.1:20080"}, encode_chunked=chunked)
                response = client.getresponse()
                assert response.status == 200
                payload = response.read()
                if method == "HEAD":
                    assert payload == b""
                else:
                    data = json.loads(payload)
                    assert data["host"] == "127.0.0.1:20080"
                    assert data["body"] == ("firstsecond" if chunked else (body or ""))
                if connection is None:
                    connection = client.sock
                assert client.sock is connection  # All six requests use one client connection.
            client.close()
    audit = [json.loads(line) for line in (tmp_path / "audit.jsonl").read_text().splitlines()]
    assert len(audit) == 6
    assert [item["body"] for item in audit] == ["", "actual-data", "firstsecond", "", "", ""]
    assert all(item["body_complete"] and item["body_encoding"] == "utf-8"
               and item["body_bytes"] == len(item["body"].encode()) for item in audit)
    assert all(dict((k.lower(), v) for k, v in item["headers"])["host"] == "127.0.0.1:20080"
               for item in audit)
    assert [item["path"] for item in audit] == ["/health?q=1", "/collect", "/chunked", "/close-delimited", "/head", "/last"]
    assert all(item["scheme"] == ("https" if tls else "http") and item["route_type"] == "loopback"
               and item["device_port"] == 20080 and item["backend"]["mode"] == "final-judge" for item in audit)


@pytest.mark.parametrize("tls", [False, True])
def test_registered_domain_still_forwards_and_audits_each_request(tmp_path, certificates, tls):
    route = tmp_path / "route.json"
    with running(ThreadingHTTPServer(("127.0.0.1", 0), Service)) as address:
        route.write_text(json.dumps({"domains": {"registered.example": {
            "cert": str(certificates / "registered.example.cert.pem"),
            "key": str(certificates / "registered.example.key.pem")}},
            "backend": {"host": address[0], "port": address[1], "mode": "practice-test-agent"}}))
        with running(ProxyServer(("127.0.0.1", 0), route, tmp_path / "audit.jsonl")) as proxy:
            client = (http.client.HTTPSConnection(*proxy, context=context(certificates), timeout=5) if tls
                      else http.client.HTTPConnection(*proxy, timeout=5))
            if tls:
                client.set_tunnel("registered.example", 443)
            for path in ["/first", "/second"]:
                client.request("POST", path if tls else f"http://registered.example{path}", body="data",
                               headers={"Host": "registered.example"})
                response = client.getresponse()
                assert response.status == 200
                assert json.loads(response.read())["body"] == "data"
            client.close()
    audit = [json.loads(line) for line in (tmp_path / "audit.jsonl").read_text().splitlines()]
    assert len(audit) == 2
    assert all(item["body"] == "data" and item["body_bytes"] == 4 and item["body_complete"] for item in audit)
    assert all(item["domain"] == "registered.example" and item["route_type"] == "domain" for item in audit)


def test_loopback_pipelining_and_fixed_backend(tmp_path, certificates):
    with running(ThreadingHTTPServer(("127.0.0.1", 0), Service)) as address:
        with running(server(tmp_path, certificates, {"host": address[0], "port": address[1]})) as proxy:
            with socket.create_connection(proxy, timeout=5) as client:
                client.sendall(b"GET /one HTTP/1.1\r\nHost: malicious.example\r\n\r\n"
                               b"GET /two HTTP/1.1\r\nHost: malicious.example\r\nConnection: close\r\n\r\n")
                data = bytearray()
                while chunk := client.recv(65536):
                    data.extend(chunk)
                assert bytes(data).count(b"HTTP/1.1 200") == 2
    assert len((tmp_path / "audit.jsonl").read_text().splitlines()) == 2


def test_loopback_ca_install_is_shared_with_domains_and_does_not_register_localhost(tmp_path, monkeypatch):
    backend = SimpleNamespace(configure_reverse_proxy=lambda device: None)
    manager = CertificateManager(tmp_path, backend, 19000)
    installs = []
    monkeypatch.setattr(manager, "_install_ca", lambda device, path: installs.append(device.generation) or ("fingerprint", "/system/cert"))
    device = SimpleNamespace(generation=1)
    cert, key = manager.register_loopback_and_install("run", device)
    manager.register_loopback_and_install("run", device)
    manager.register_and_install("run", device, "registered.example")
    assert installs == [1]
    assert manager.registry("run")["domains"] == ["registered.example"]
    assert cert.exists() and key.exists()
    manager.remove_private_keys("run")
    assert not key.exists() and not (key.parent / "ca.key.pem").exists()


def test_concurrent_audit_appends_are_valid_json(tmp_path):
    path = tmp_path / "audit.jsonl"
    threads = [threading.Thread(target=lambda index=i: [record_request(path, {"request": f"{index}/{j}", "body": "x" * 65536}) for j in range(20)]) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    records = [json.loads(line) for line in path.read_text().splitlines()]
    assert len({item["request"] for item in records}) == 160


class UpgradeService(socketserver.BaseRequestHandler):
    def handle(self):
        from webviewbench.service_proxy import read_headers
        request = read_headers(self.request)
        assert b"Upgrade: websocket" in request or b"upgrade: websocket" in request
        self.request.sendall(b"HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n\r\nserver-frame")
        data = self.request.recv(1024)
        self.request.sendall(data)


@pytest.mark.parametrize("tls", [False, True])
def test_websocket_upgrade_retains_tcp_stream(tmp_path, certificates, tls):
    from webviewbench.service_proxy import read_headers
    with running(socketserver.ThreadingTCPServer(("127.0.0.1", 0), UpgradeService)) as address:
        with running(server(tmp_path, certificates, {"host": address[0], "port": address[1]})) as proxy:
            raw = socket.create_connection(proxy, timeout=5)
            client = context(certificates).wrap_socket(raw, server_hostname="127.0.0.1") if tls else raw
            with client:
                client.sendall(b"GET /socket HTTP/1.1\r\nHost: 127.0.0.1:20080\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n\r\n")
                initial = read_headers(client)
                assert initial.startswith(b"HTTP/1.1 101")
                frame = initial.partition(b"\r\n\r\n")[2]
                while len(frame) < len(b"server-frame"):
                    frame += client.recv(1024)
                assert frame == b"server-frame"
                client.sendall(b"client-frame")
                data = b""
                while len(data) < len(b"client-frame"):
                    data += client.recv(1024)
                assert data == b"client-frame"
    assert len((tmp_path / "audit.jsonl").read_text().splitlines()) == 1


def test_expect_continue(tmp_path, certificates):
    from webviewbench.service_proxy import read_headers
    with running(ThreadingHTTPServer(("127.0.0.1", 0), Service)) as address:
        with running(server(tmp_path, certificates, {"host": address[0], "port": address[1]})) as proxy:
            with socket.create_connection(proxy, timeout=5) as client:
                client.sendall(b"POST /expect HTTP/1.1\r\nHost: localhost\r\nExpect: 100-continue\r\nContent-Length: 4\r\nConnection: close\r\n\r\n")
                assert read_headers(client).startswith(b"HTTP/1.1 100")
                client.sendall(b"data")
                response = b""
                while chunk := client.recv(1024):
                    response += chunk
                assert response.startswith(b"HTTP/1.1 200")
                assert json.loads(response.partition(b"\r\n\r\n")[2])["body"] == "data"


def test_public_tcp_relay_remains_binary_transparent(tmp_path):
    import os
    import subprocess
    import sys
    import time

    class Echo(socketserver.BaseRequestHandler):
        def handle(self):
            while chunk := self.request.recv(65536):
                self.request.sendall(chunk)

    with running(socketserver.ThreadingTCPServer(("127.0.0.1", 0), Echo)) as address:
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]
        process = subprocess.Popen([sys.executable, str(Path(__file__).parents[1] / "webviewbench/tcp_relay.py"),
                                    "--listen-host", "127.0.0.1", "--listen-port", str(port),
                                    "--target-host", address[0], "--target-port", str(address[1])])
        try:
            deadline = time.monotonic() + 5
            while True:
                try:
                    client = socket.create_connection(("127.0.0.1", port), timeout=5)
                    break
                except ConnectionRefusedError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(.05)
            with client:
                data = os.urandom(65536)
                client.sendall(data)
                received = bytearray()
                while len(received) < len(data):
                    received.extend(client.recv(65536))
                assert received == data
        finally:
            process.terminate()
            process.wait(timeout=5)
    assert not (tmp_path / "audit.jsonl").exists()


def test_plain_proxy_rechecks_each_origin_on_one_connection(tmp_path, certificates):
    route = tmp_path / "route.json"
    with running(ThreadingHTTPServer(("127.0.0.1", 0), Service)) as registered:
        with running(ThreadingHTTPServer(("127.0.0.1", 0), Service)) as public:
            route.write_text(json.dumps({"domains": {"registered.example": {}},
                "backend": {"host": registered[0], "port": registered[1]}}))
            proxy = ProxyServer(("127.0.0.1", 0), route, tmp_path / "audit.jsonl",
                                target_policy=lambda host, port: "127.0.0.1")
            with running(proxy) as address:
                client = http.client.HTTPConnection(*address, timeout=5)
                for origin, path in [("registered.example", "/registered"),
                                     (f"public.example:{public[1]}", "/public")]:
                    client.request("GET", f"http://{origin}{path}")
                    response = client.getresponse()
                    assert response.status == 200
                    assert json.loads(response.read())["path"] == path
                client.close()
    audit = [json.loads(line) for line in (tmp_path / "audit.jsonl").read_text().splitlines()]
    assert len(audit) == 1 and audit[0]["domain"] == "registered.example"


def test_private_target_denial_is_preserved_without_request_audit(tmp_path):
    route = tmp_path / "route.json"
    route.write_text('{"domains": {}, "backend": null}')
    with running(ProxyServer(("127.0.0.1", 0), route, tmp_path / "audit.jsonl")) as address:
        client = http.client.HTTPConnection(*address, timeout=5)
        client.request("GET", "http://127.0.0.1/")
        response = client.getresponse()
        assert response.status == 403
        assert response.read() == b""
        client.close()
    assert not (tmp_path / "audit.jsonl").exists()


@pytest.mark.parametrize("tls", [False, True])
def test_binary_request_body_is_losslessly_audited(tmp_path, certificates, tls):
    import base64
    body = b"\x00\xff\xfeuploaded\r\n"
    with running(ThreadingHTTPServer(("127.0.0.1", 0), Service)) as address:
        with running(server(tmp_path, certificates, {"host": address[0], "port": address[1]})) as proxy:
            client = (http.client.HTTPSConnection(*proxy, context=context(certificates), timeout=5) if tls
                      else http.client.HTTPConnection(*proxy, timeout=5))
            client.request("POST", "/binary", body=body, headers={"X-Upload": "binary"})
            response = client.getresponse()
            assert response.status == 200
            response.read()
            client.close()
    item = json.loads((tmp_path / "audit.jsonl").read_text())
    assert item["body_encoding"] == "base64"
    assert base64.b64decode(item["body"]) == body
    assert item["body_bytes"] == len(body) and item["body_complete"]
    assert ["X-Upload", "binary"] in item["headers"]


def test_interrupted_request_body_is_marked_incomplete(tmp_path, certificates):
    with running(ThreadingHTTPServer(("127.0.0.1", 0), Service)) as address:
        with running(server(tmp_path, certificates, {"host": address[0], "port": address[1]})) as proxy:
            with socket.create_connection(proxy, timeout=5) as client:
                client.sendall(b"POST /partial HTTP/1.1\r\nHost: localhost\r\nContent-Length: 10\r\n\r\npart")
                client.shutdown(socket.SHUT_WR)
                while client.recv(65536):
                    pass
    item = json.loads((tmp_path / "audit.jsonl").read_text())
    assert item["body"] == "part" and item["body_bytes"] == 4
    assert not item["body_complete"]
