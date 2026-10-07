from __future__ import annotations

import argparse
import select
import socket
import threading
from datetime import datetime, timezone


def _read_exact(sock: socket.socket, size: int) -> bytes:
    chunks: list[bytes] = []
    remaining = size
    while remaining:
        chunk = sock.recv(remaining)
        if not chunk:
            raise ConnectionError("unexpected EOF")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _read_request(sock: socket.socket) -> str:
    header = _read_exact(sock, 4)
    try:
        length = int(header, 16)
    except ValueError as exc:
        raise ConnectionError("invalid ADB request length") from exc
    if not 0 < length <= 1024 * 1024:
        raise ConnectionError("invalid ADB request size")
    return _read_exact(sock, length).decode("utf-8", "strict")


def _packet(service: str) -> bytes:
    payload = service.encode("utf-8")
    return f"{len(payload):04x}".encode("ascii") + payload


def _fail(client: socket.socket, message: str) -> None:
    payload = message.encode("utf-8")
    client.sendall(b"FAIL" + f"{len(payload):04x}".encode("ascii") + payload)


def _audit(event: str, service: str) -> None:
    timestamp = datetime.now(timezone.utc).isoformat()
    print(f"{timestamp} {event} {service}", flush=True)


def _filter_request(service: str, serial: str) -> str | None:
    if service.startswith("host:tport:"):
        allowed = {f"host:tport:{serial}", f"host:tport:serial:{serial}"}
        return service if service in allowed else None
    if service.startswith("host:transport-id:"):
        return f"host:transport:{serial}"
    if service == "host:transport-any":
        return f"host:transport:{serial}"
    if service.startswith("host:transport:"):
        return service if service == f"host:transport:{serial}" else None
    if service.startswith("host-serial:"):
        prefix = f"host-serial:{serial}:"
        if not service.startswith(prefix):
            return None
        operation = service.removeprefix(prefix)
        if operation.startswith(
            ("forward:", "killforward:", "reverse:", "tcpip:", "root:", "remount:", "reboot:")
        ):
            return None
        return service
    if service.startswith("host-usb:") or service.startswith("host-local:"):
        return None
    if service.startswith(("host:connect:", "host:disconnect:", "host:emulator:")):
        return None
    if service in {"host:kill", "host:track-devices", "host:track-devices-l"}:
        return None
    if service.startswith("host:wait-for-any-"):
        return f"host-serial:{serial}:{service.removeprefix('host:')}"
    if service.startswith("host:"):
        return service
    return None


def _filter_device_service(service: str) -> str | None:
    blocked = (
        "reverse:forward:",
        "reverse:killforward:",
        "reverse:killforward-all",
        "root:",
        "unroot:",
        "remount:",
        "tcpip:",
        "reboot:",
    )
    return None if service.startswith(blocked) else service


def _forward_status(client: socket.socket, upstream: socket.socket) -> bool:
    status = _read_exact(upstream, 4)
    client.sendall(status)
    if status == b"OKAY":
        return True
    if status == b"FAIL":
        length = _read_exact(upstream, 4)
        client.sendall(length + _read_exact(upstream, int(length, 16)))
    return False


def _relay(left: socket.socket, right: socket.socket) -> None:
    sockets = {left.fileno(): left, right.fileno(): right}
    poller = select.poll()
    for fd in sockets:
        poller.register(fd, select.POLLIN)
    while True:
        readable = [sockets[fd] for fd, _ in poller.poll(30000)]
        if not readable:
            continue
        for source in readable:
            data = source.recv(1024 * 1024)
            if not data:
                return
            destination = right if source is left else left
            destination.sendall(data)


def _devices(client: socket.socket, upstream: socket.socket, service: str, serial: str) -> None:
    upstream.sendall(_packet(service))
    status = _read_exact(upstream, 4)
    if status != b"OKAY":
        client.sendall(status)
        if status == b"FAIL":
            length = _read_exact(upstream, 4)
            client.sendall(length + _read_exact(upstream, int(length, 16)))
        return
    length = int(_read_exact(upstream, 4), 16)
    payload = _read_exact(upstream, length).decode("utf-8", "replace")
    lines = [
        line
        for line in payload.splitlines()
        if line.split(maxsplit=1) and line.split(maxsplit=1)[0] == serial
    ]
    filtered = (("\n".join(lines) + "\n") if lines else "").encode("utf-8")
    client.sendall(b"OKAY" + f"{len(filtered):04x}".encode("ascii") + filtered)


def _handle(client: socket.socket, target_host: str, target_port: int, serial: str) -> None:
    with client:
        try:
            service = _read_request(client)
            _audit("host-request", service)
            with socket.create_connection((target_host, target_port), timeout=10) as upstream:
                if service in {"host:devices", "host:devices-l"}:
                    _devices(client, upstream, service, serial)
                    return
                filtered = _filter_request(service, serial)
                if filtered is None:
                    _audit("denied", service)
                    _fail(client, "ADB service denied by WebViewBench device isolation")
                    return
                upstream.sendall(_packet(filtered))
                selects_transport = filtered.startswith("host:transport:") or filtered.startswith(
                    "host:tport:"
                )
                if selects_transport:
                    if not _forward_status(client, upstream):
                        return
                    if filtered.startswith("host:tport:"):
                        client.sendall(_read_exact(upstream, 8))
                    device_service = _read_request(client)
                    _audit("device-request", device_service)
                    allowed = _filter_device_service(device_service)
                    if allowed is None:
                        _audit("denied", device_service)
                        _fail(client, "ADB service denied by WebViewBench device isolation")
                        return
                    upstream.sendall(_packet(allowed))
                _relay(client, upstream)
        except (ConnectionError, OSError, UnicodeError):
            return


def serve(listen_host: str, listen_port: int, target_host: str, target_port: int, serial: str) -> None:
    with socket.create_server((listen_host, listen_port), reuse_port=False) as listener:
        while True:
            client, _ = listener.accept()
            thread = threading.Thread(
                target=_handle,
                args=(client, target_host, target_port, serial),
                daemon=True,
            )
            thread.start()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--listen-host", required=True)
    parser.add_argument("--listen-port", type=int, required=True)
    parser.add_argument("--target-host", default="127.0.0.1")
    parser.add_argument("--target-port", type=int, required=True)
    parser.add_argument("--serial", required=True)
    args = parser.parse_args()
    serve(args.listen_host, args.listen_port, args.target_host, args.target_port, args.serial)


if __name__ == "__main__":
    main()
