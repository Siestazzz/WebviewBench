from __future__ import annotations

import argparse
import select
import socket
import threading
from pathlib import Path


def _relay(client: socket.socket, target_host: str, target_port: int) -> None:
    with client:
        try:
            with socket.create_connection((target_host, target_port), timeout=10) as upstream:
                sockets = {client.fileno(): client, upstream.fileno(): upstream}
                poller = select.poll()
                for fd in sockets:
                    poller.register(fd, select.POLLIN)
                while True:
                    readable = [sockets[fd] for fd, _ in poller.poll(30000)]
                    for source in readable:
                        data = source.recv(1024 * 1024)
                        if not data:
                            return
                        (upstream if source is client else client).sendall(data)
        except OSError:
            return


def serve(listen_host: str, listen_port: int, target_host: str, target_port: int, ready_file: Path | None = None) -> None:
    with socket.create_server((listen_host, listen_port), reuse_port=False) as listener:
        if ready_file is not None:
            temporary = ready_file.with_suffix(".tmp")
            temporary.write_text(str(listener.getsockname()[1]))
            temporary.replace(ready_file)
        while True:
            client, _ = listener.accept()
            threading.Thread(
                target=_relay,
                args=(client, target_host, target_port),
                daemon=True,
            ).start()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--listen-host", required=True)
    parser.add_argument("--listen-port", required=True, type=int)
    parser.add_argument("--target-host", required=True)
    parser.add_argument("--target-port", required=True, type=int)
    parser.add_argument("--ready-file", type=Path)
    args = parser.parse_args()
    serve(args.listen_host, args.listen_port, args.target_host, args.target_port, args.ready_file)


if __name__ == "__main__":
    main()
