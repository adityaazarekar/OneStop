from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings

_ROOT_DIR = Path(__file__).resolve().parent.parent.parent
_BACKEND_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    database_url: str = "postgresql+asyncpg://onestop:onestop_dev@localhost:5433/onestop"
    database_url_sync: str = "postgresql+psycopg2://onestop:onestop_dev@localhost:5433/onestop"
    redis_url: str = "redis://127.0.0.1:6379/0"
    env: Literal["development", "production", "test"] = "development"
    scraper_mode: Literal["live", "mock"] = "live"
    # Re-opens each page the shopper visits to compare readings. Off: it doubles the traffic from their connection.
    oracle_enabled: bool = False
    scraper_proxy_url: str = ""
    # {"datacenter": ["http://user:pass@host:port"], "isp": [...], "residential": [...]}; empty means direct only
    proxy_pools_json: str = ""
    browser_pool_size: int = 2  # long-lived Chromium pages open at once
    fetch_cache_ttl_s: int = 120  # a confirmed page is reused this long; 0 turns the cache off
    gemini_api_key: str = ""
    openrouter_api_key: str = ""
    openrouter_model: str = "nvidia/nemotron-3.5-lightning"
    llm_model: str = "google/gemini-3.5-flash-lite"
    searxng_url: str = "http://localhost:8080"
    serper_api_key: str = ""
    serp_mode: Literal["live", "replay"] = "live"
    max_serper_credits_per_product: int = 3  # searches; Google Shopping adds 2 credits
    serper_daily_cap: int = 400  # credits a day
    max_llm_usd_per_run: float = 0.50
    price_obs_max_age_seconds: int = 3600
    domain_routing_overrides_json: str = ""
    flipkart_affiliate_id: str = ""
    flipkart_affiliate_token: str = ""
    flipkart_affiliate_enabled: bool = False
    flipkart_affiliate_daily_cap: int = 500
    shadow_mode: bool = False
    respect_robots_txt: bool = True
    llm_api_key: str = ""
    alterlab_api_key: str = ""
    alterlab_enabled: bool = False
    alterlab_daily_cap_credits: int = 200000  # microcents (1,000,000 = $1.00)
    alterlab_per_request_max_credits: int = 4000  # microcents; 4000 = $0.004 (browser tier)
    alterlab_base_url: str = "https://api.alterlab.io/api/v1"
    gstin_api_key: str = ""
    gstin_enabled: bool = False
    gstin_quota_hard_stop: int = 70
    gstin_base_url: str = "https://www.gstinapi.in/v1/gstin"
    quickcommerce_api_key: str = ""
    scrapingdog_api_key: str = ""
    app_secret_key: str = "change-me-in-production"
    admin_token: str = ""  # needed to import or approve offer rules; empty means nobody can
    offer_drafting_enabled: bool = False  # a model drafts offer rules from terms pages (paid, OpenRouter)
    offer_drafts_daily_cap: int = 50
    # "gemini-…" goes straight to Google with GEMINI_API_KEY; anything else goes through OpenRouter.
    offer_draft_model: str = "gemini-3.1-flash-lite"
    cors_origins: list[str] = Field(default=["http://localhost:3000", "http://127.0.0.1:3000"])
    # Host header allow-list (stops DNS rebinding). "test"/"testserver" are the in-process test clients.
    allowed_hosts: list[str] = Field(default=["localhost", "127.0.0.1", "test", "testserver"])
    # Chrome extension ids allowed to call the API. Empty means any installed extension.
    extension_ids: list[str] = Field(default=[])

    @field_validator("redis_url", "database_url", "database_url_sync", "searxng_url")
    @classmethod
    def _local_ipv4(cls, v: str) -> str:
        # On Windows "localhost" tries IPv6 first; Docker never answers there, so every new connection
        # waited 2 s (and Redis, with its 1.5 s connect timeout, failed).
        return re.sub(r"(//|@)localhost(?=[:/]|$)", r"\g<1>127.0.0.1", v, count=1)

    model_config = {
        "env_file": [
            str(_BACKEND_DIR / ".env"),
            str(_ROOT_DIR / ".env"),
            ".env",
            "../.env",
        ],
        "env_file_encoding": "utf-8",
        "extra": "ignore",
    }


settings = Settings()
