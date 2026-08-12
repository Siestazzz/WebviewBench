from webviewbench.adb_proxy import _filter_request


def test_adb_gateway_pins_transport_to_assigned_serial() -> None:
    serial = "emulator-5580"
    assert _filter_request("host:transport-any", serial) == f"host:transport:{serial}"
    assert _filter_request(f"host:transport:{serial}", serial) == f"host:transport:{serial}"
    assert _filter_request("host:transport:emulator-5582", serial) is None


def test_adb_gateway_blocks_device_discovery_and_connection_bypasses() -> None:
    serial = "emulator-5580"
    assert _filter_request("host:connect:127.0.0.1:5555", serial) is None
    assert _filter_request("host:kill", serial) is None
    assert _filter_request("host-serial:emulator-5582:shell:id", serial) is None
