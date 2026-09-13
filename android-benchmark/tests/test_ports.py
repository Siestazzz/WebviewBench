import multiprocessing
import socket
import threading
from dataclasses import replace

import pytest

from webviewbench.config import Settings
from webviewbench.ports import PORT_FIELDS, ensure_ports_free, reserve_port_ranges, runtime_ports


def settings(tmp_path):
    requested = Settings(project_root=tmp_path, state_root=tmp_path / "state", android_sdk_root=tmp_path,
                         system_image_root=tmp_path, predecompiled_root=tmp_path, jadx_path=None,
                         max_concurrency=2, emulator_port_base=40000, adb_server_port_base=41000,
                         service_proxy_port_base=42000, loopback_relay_port_base=43000)
    with reserve_port_ranges(requested, lock_root=tmp_path / "initial-locks") as available:
        return available


def ranges(value):
    return {field: set(range(getattr(value, field), getattr(value, field) + value.max_concurrency *
                             (2 if field == "emulator_port_base" else 1))) for field in PORT_FIELDS}


def test_free_ranges_keep_original_mapping_and_release_locks(tmp_path):
    requested = settings(tmp_path)
    for _ in range(2):
        with reserve_port_ranges(requested, lock_root=tmp_path / "locks") as selected:
            assert runtime_ports(selected) == runtime_ports(requested)
            assert selected.state_root == requested.state_root
            assert selected.device_loopback_port_min == requested.device_loopback_port_min


@pytest.mark.parametrize("field", PORT_FIELDS)
def test_occupied_port_in_any_slot_is_skipped_without_changing_other_ranges(tmp_path, field):
    requested = settings(tmp_path)
    occupied = getattr(requested, field) + 1
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", occupied))
        listener.listen()
        with reserve_port_ranges(requested, lock_root=tmp_path / "locks") as selected:
            assert occupied not in ranges(selected)[field]
            assert selected.emulator_port_base % 2 == 0
            assert all(getattr(selected, other) == getattr(requested, other)
                       for other in PORT_FIELDS if other != field)
            # Allocation never connects to or replaces the existing listener.
            def echo():
                conn, _ = listener.accept()
                with conn:
                    conn.sendall(conn.recv(128))
            thread = threading.Thread(target=echo)
            thread.start()
            with socket.create_connection(("127.0.0.1", occupied), timeout=5) as client:
                client.sendall(b"existing-service-unchanged")
                assert client.recv(128) == b"existing-service-unchanged"
            thread.join(timeout=5)
            assert not thread.is_alive()


def test_ipv6_listener_is_also_skipped(tmp_path):
    requested = settings(tmp_path)
    try:
        listener = socket.socket(socket.AF_INET6)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        listener.bind(("::1", requested.service_proxy_port_base))
    except OSError:
        pytest.skip("IPv6 is unavailable")
    with listener:
        listener.listen()
        with reserve_port_ranges(requested, lock_root=tmp_path / "locks") as selected:
            assert selected.service_proxy_port_base > requested.service_proxy_port_base


def _child_lease(requested, root, queue, release):
    with reserve_port_ranges(requested, lock_root=root) as selected:
        queue.put(selected)
        release.wait(10)


def test_other_process_cannot_claim_leased_ranges_before_services_start(tmp_path):
    requested = settings(tmp_path)
    context = multiprocessing.get_context("spawn")
    queue, release = context.Queue(), context.Event()
    child = context.Process(target=_child_lease, args=(requested, tmp_path / "locks", queue, release))
    child.start()
    try:
        first = queue.get(timeout=10)
        with reserve_port_ranges(requested, lock_root=tmp_path / "locks") as second:
            assert not set.union(*ranges(first).values()) & set.union(*ranges(second).values())
    finally:
        release.set()
        child.join(timeout=10)
        if child.is_alive():
            child.terminate()
            child.join()
    assert child.exitcode == 0
    with reserve_port_ranges(requested, lock_root=tmp_path / "locks") as again:
        assert runtime_ports(again) == runtime_ports(requested)


def test_exhausted_range_releases_earlier_leases(tmp_path):
    requested = settings(tmp_path)
    invalid = replace(requested, loopback_relay_port_base=65535)
    with pytest.raises(ValueError, match="loopback_relay_port_base"):
        with reserve_port_ranges(invalid, lock_root=tmp_path / "locks"):
            pass
    with reserve_port_ranges(requested, lock_root=tmp_path / "locks") as again:
        assert runtime_ports(again) == runtime_ports(requested)


def test_overlapping_configured_ranges_are_made_disjoint(tmp_path):
    requested = settings(tmp_path)
    requested = replace(requested, adb_server_port_base=requested.emulator_port_base,
                        service_proxy_port_base=requested.emulator_port_base,
                        loopback_relay_port_base=requested.emulator_port_base)
    with reserve_port_ranges(requested, lock_root=tmp_path / "locks") as selected:
        assigned = list(ranges(selected).values())
        assert sum(map(len, assigned)) == len(set.union(*assigned))


def test_late_external_listener_is_rejected_before_adb_start(tmp_path):
    requested = settings(tmp_path)
    with reserve_port_ranges(requested, lock_root=tmp_path / "locks") as selected:
        with socket.socket() as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("127.0.0.1", selected.adb_server_port_base))
            listener.listen()
            with pytest.raises(RuntimeError, match="claimed before device startup"):
                ensure_ports_free([selected.emulator_port_base, selected.adb_server_port_base])
        ensure_ports_free([selected.emulator_port_base, selected.adb_server_port_base])


def test_both_batch_stages_use_the_leased_settings(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from webviewbench import run
    requested = settings(tmp_path)
    config = SimpleNamespace(settings=lambda **kwargs: requested)
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", requested.emulator_port_base))
        listener.listen()
        def test_stage(selected_config, selected, **kwargs):
            assert selected_config is config
            assert selected.emulator_port_base > requested.emulator_port_base
            assert kwargs == {"smoke": False, "network_smoke": False}
            return "test-result"
        def judge_stage(selected_config, batch, selected):
            assert selected_config is config and batch == "batch"
            assert selected.emulator_port_base > requested.emulator_port_base
            return "judge-result"
        monkeypatch.setattr(run, "_run_test_batch", test_stage)
        monkeypatch.setattr(run, "_run_judge_batch", judge_stage)
        assert run.run_test_batch(config) == "test-result"
        assert run.run_judge_batch(config, "batch") == "judge-result"


def test_closed_connection_time_wait_does_not_block_slot_reuse(tmp_path):
    requested = settings(tmp_path)
    port = requested.emulator_port_base
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", port))
        listener.listen()
        with socket.create_connection(("127.0.0.1", port), timeout=5) as client:
            connection, _ = listener.accept()
            connection.close()  # The server port becomes the TIME_WAIT endpoint.
            assert client.recv(1) == b""
    ensure_ports_free([port])
    with reserve_port_ranges(requested, lock_root=tmp_path / "locks") as selected:
        assert selected.emulator_port_base == port
