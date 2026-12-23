import pytest
import requests


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """No test sends a request."""
    def send(*args, **kwargs):
        pytest.fail("a test sent a request")  # not an Exception: it ends a retry loop

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
