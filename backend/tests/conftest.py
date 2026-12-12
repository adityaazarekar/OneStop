"""Suite-wide guards. Unit tests never touch the network: robots.txt lookups are switched off here
and tested directly against an injected fetcher in test_fetch_resilience.py."""
import pytest

from app.config import settings


@pytest.fixture(autouse=True)
def _no_live_robots_lookup(monkeypatch):
    monkeypatch.setattr(settings, "respect_robots_txt", False)
