import fcntl
import socket
import threading

import pytest
from webviewbench import adb_proxy, service_proxy


@pytest.mark.parametrize('relay', [adb_proxy._relay, service_proxy.relay])
def test_relay_accepts_file_descriptors_above_select_limit(relay):
    client, left = socket.socketpair()
    right, target = socket.socketpair()
    high = socket.socket(fileno=fcntl.fcntl(left.fileno(), fcntl.F_DUPFD_CLOEXEC, 1100))
    left.close()
    errors = []
    def run():
        try:
            relay(high, right)
        except Exception as exc:
            errors.append(exc)
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        target.settimeout(2)
        client.sendall(b'hello world')
        assert target.recv(32) == b'hello world'
        client.shutdown(socket.SHUT_WR)
        thread.join(timeout=2)
        assert not thread.is_alive()
        assert not errors
    finally:
        for sock in (client, high, right, target):
            sock.close()


def test_proxy_accept_queue_absorbs_a_browser_connection_burst(tmp_path):
    server = service_proxy.ProxyServer(('127.0.0.1', 0), tmp_path/'route.json', tmp_path/'audit.jsonl')
    clients = []
    try:
        # Even before accept() runs, a burst must not block adb's connect().
        for _ in range(64):
            clients.append(socket.create_connection(server.server_address, timeout=.5))
    finally:
        for client in clients:
            client.close()
        server.server_close()
