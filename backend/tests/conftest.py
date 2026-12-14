"""Suite-wide guards. Unit tests never touch the network: robots.txt lookups are switched off here
and tested directly against an injected fetcher in test_fetch_resilience.py."""
import pytest

from app.config import settings
from app.fetch import guards


@pytest.fixture(autouse=True)
def _no_live_robots_lookup(monkeypatch):
    monkeypatch.setattr(settings, "respect_robots_txt", False)


@pytest.fixture(autouse=True)
def _no_live_dns(monkeypatch):
    monkeypatch.setattr(guards, "_resolve_ips", lambda host: ["93.184.216.34"])
