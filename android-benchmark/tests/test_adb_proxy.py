from webviewbench.adb_proxy import _filter_device_service, _filter_request


def test_adb_gateway_pins_transport_to_assigned_serial() -> None:
    serial = "emulator-5580"
    assert _filter_request("host:transport-any", serial) == f"host:transport:{serial}"
    assert _filter_request(f"host:transport:{serial}", serial) == f"host:transport:{serial}"
    assert _filter_request("host:transport:emulator-5582", serial) is None
    assert _filter_request(f"host:tport:{serial}", serial) == f"host:tport:{serial}"
    assert _filter_request(f"host:tport:serial:{serial}", serial) == (
        f"host:tport:serial:{serial}"
    )
    assert _filter_request("host:tport:emulator-5582", serial) is None
    assert _filter_request("host:tport:serial:emulator-5582", serial) is None
    assert _filter_request("host:tport:any", serial) is None
    assert _filter_request("host:transport-id:42", serial) == f"host:transport:{serial}"


def test_adb_gateway_blocks_device_discovery_and_connection_bypasses() -> None:
    serial = "emulator-5580"
    assert _filter_request("host:connect:127.0.0.1:5555", serial) is None
    assert _filter_request("host:kill", serial) is None
    assert _filter_request("host-serial:emulator-5582:shell:id", serial) is None


def test_adb_gateway_blocks_forwarding_and_privileged_services() -> None:
    serial = "emulator-5580"
    assert _filter_request(
        f"host-serial:{serial}:forward:tcp:1234;tcp:5678", serial
    ) is None
    assert _filter_request(
        f"host-serial:{serial}:reverse:forward:tcp:20081;tcp:1", serial
    ) is None
    for service in (
        "reverse:forward:tcp:20081;tcp:1",
        "reverse:killforward:tcp:20081",
        "root:",
        "remount:",
        "tcpip:5555",
        "reboot:",
    ):
        assert _filter_device_service(service) is None
    assert _filter_device_service("shell:pm path com.example") is not None
    assert _filter_device_service("reverse:list-forward") is not None
