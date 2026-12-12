from __future__ import annotations

from contextlib import asynccontextmanager
import logging
import time
from typing import Any

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1.routes import router as api_v1_router
from app.config import settings
from app.scrapers.base_scraper import close_scraper_sessions
from app.services.llm_parser import get_llm_parser, get_llm_status

logger = logging.getLogger(__name__)

_app_logger = logging.getLogger("app")
_app_logger.setLevel(logging.INFO)
if not _app_logger.handlers:
    _handler = logging.StreamHandler()
    _handler.setLevel(logging.INFO)
    _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    _app_logger.addHandler(_handler)
_app_logger.propagate = False


@asynccontextmanager
async def lifespan(app: FastAPI):  # noqa: ARG001
    """Startup / shutdown hooks."""
    if settings.env == "production" and settings.app_secret_key == "change-me-in-production":
        raise RuntimeError(
            "APP_SECRET_KEY must be changed from 'change-me-in-production' when ENV=production"
        )
    # Preload OpenAI client & LLMParser singleton so first request pays 0ms import overhead
    try:
        import openai  # noqa: F401
        await get_llm_parser()
    except Exception as exc:
        logger.warning("LLMParser startup preload skipped: %s", exc)
    yield
    await close_scraper_sessions()


app = FastAPI(
    title="OneStop - Price Intelligence Platform",
    version="0.1.0",
    lifespan=lifespan,
)


@app.middleware("http")
async def timing_middleware(request: Request, call_next):
    t0 = time.perf_counter()
    response = await call_next(request)
    dur_ms = (time.perf_counter() - t0) * 1000
    response.headers["X-Process-Time-Ms"] = f"{dur_ms:.1f}"
    logger.info("HTTP %s %s -> %d (%.1fms)", request.method, request.url.path, response.status_code, dur_ms)
    return response

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_origin_regex=r"^chrome-extension://.*$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_v1_router)


@app.get("/health")
async def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "scraper_mode": settings.scraper_mode,
        "llm": get_llm_status(),
    }


@app.get("/health/metrics")
async def health_metrics() -> dict[str, Any]:
    """Step 4 & 5 live metrics: per-store extension-oracle agreement rate, live-truth support tier, and domain routing."""
    from sqlalchemy import select

    from app.db.session import async_session_factory
    from app.fetch.oracle import summarize_oracle_checks
    from app.fetch.routing import serialize_routing_table
    from app.models.matching import OracleCheck
    from app.ops.metrics import _live_truth_status

    oracle_rows: list[dict[str, Any]] = []
    try:
        async with async_session_factory() as session:
            rows = (await session.execute(select(OracleCheck).order_by(OracleCheck.checked_at.desc()).limit(2000))).scalars().all()
            oracle_rows = [
                {
                    "store": r.store,
                    "agree": r.agree,
                    "ext_price": float(r.ext_price),
                    "server_price": float(r.server_price) if r.server_price is not None else None,
                    "tier_used": r.tier_used,
                    "checked_at": r.checked_at.isoformat(),
                }
                for r in rows
            ]
    except Exception as exc:
        logger.debug("oracle_checks query skipped: %s", exc)

    return {
        "status": "ok",
        "oracle_per_store": summarize_oracle_checks(oracle_rows),
        "oracle_recent_count": len(oracle_rows),
        "live_truth_benchmark": _live_truth_status(),
        "domain_routing": serialize_routing_table(),
    }


