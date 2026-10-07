import socket
import socketserver
import threading
from types import SimpleNamespace
from urllib.parse import urlsplit

from webviewbench.agent import AgentRunner


def test_independent_model_runs_with_same_slot_have_separate_live_relays(tmp_path, monkeypatch):
    class Echo(socketserver.BaseRequestHandler):
        def handle(self):
            self.request.sendall(self.request.recv(32))

    with socketserver.ThreadingTCPServer(('127.0.0.1', 0), Echo) as target:
        thread = threading.Thread(target=target.serve_forever, daemon=True)
        thread.start()
        monkeypatch.setenv('HTTPS_PROXY', f'http://127.0.0.1:{target.server_address[1]}')
        bridge = SimpleNamespace(reload=lambda: None, attrs={'IPAM': {'Config': [{'Gateway': '127.0.0.1'}]}})
        runner = AgentRunner.__new__(AgentRunner)
        runner.docker = SimpleNamespace(networks=SimpleNamespace(get=lambda name: bridge))
        processes = []
        try:
            ports = []
            for name in ('avd', 'phone'):
                logs = tmp_path / name
                logs.mkdir()
                env, process = runner._proxy_environment(0, logs)
                processes.append(process)
                ports.append(urlsplit(env['HTTPS_PROXY']).port)
            assert ports[0] != ports[1]
            for port in ports:
                with socket.create_connection(('127.0.0.1', port), timeout=2) as client:
                    client.sendall(b'hello world')
                    assert client.recv(32) == b'hello world'
        finally:
            for process in processes:
                process.terminate()
                process.wait(timeout=5)
            target.shutdown()
            thread.join(timeout=2)
