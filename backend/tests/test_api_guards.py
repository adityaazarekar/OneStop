"""Store verdicts need the admin token, and a page that is not a product is the link's fault, not ours."""
from __future__ import annotations

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.api.v1.routes import _raise_if_not_a_product_page
from app.config import settings
from app.main import app


def test_store_verdict_needs_admin_token(monkeypatch):
    body = {"domain": "shop.example", "status": "deny"}
    client = TestClient(app)
    monkeypatch.setattr(settings, "admin_token", "")
    assert client.post("/api/v1/domains/review", json=body).status_code == 401
    monkeypatch.setattr(settings, "admin_token", "t0ken")
    assert client.post("/api/v1/domains/review", json=body, headers={"X-Admin-Token": "wrong"}).status_code == 401


def test_page_without_a_product_is_422_but_a_block_is_not():
    with pytest.raises(HTTPException) as err:
        _raise_if_not_a_product_page("extraction_failed")
    assert err.value.status_code == 422
    _raise_if_not_a_product_page("blocked:captcha")
