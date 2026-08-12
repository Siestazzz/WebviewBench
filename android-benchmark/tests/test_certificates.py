import pytest

from webviewbench.certificates import normalize_domain


def test_normalize_domain() -> None:
    assert normalize_domain("Example.COM.") == "example.com"
    assert normalize_domain("xn--bcher-kva.example") == "xn--bcher-kva.example"


@pytest.mark.parametrize(
    "value",
    ["127.0.0.1", "*.example.com", "localhost", "service.local", "adb-gateway"],
)
def test_reject_unsafe_domains(value: str) -> None:
    with pytest.raises(ValueError):
        normalize_domain(value)
