from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import re
import logging
import time
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse

from app.fetch.guards import ServerFetchRefused
from app.api.v1.routes import router as api_v1_router
from app.api.v1.savings import router as savings_router
from app.config import settings
from app.api.v1.savings import require_admin
from app.fetch.orchestrator import close_orchestrator, get_orchestrator
from app.scrapers.base_scraper import close_scraper_sessions
from app.services.llm_parser import get_llm_parser, get_llm_status
from app.services.universal_scraper import start_parse_pool, stop_parse_pool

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
    start_parse_pool()
    yield
    stop_parse_pool()
    await close_scraper_sessions()
    await close_orchestrator()  # browser pool, pinned sessions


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

@app.exception_handler(ServerFetchRefused)
async def _refused_fetch(_request, exc: ServerFetchRefused) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": str(exc)})


EXTENSION_ORIGIN_RE = (
    r"^chrome-extension://(" + "|".join(map(re.escape, settings.extension_ids)) + r")$"
    if settings.extension_ids else r"^chrome-extension://.*$"
)


@app.middleware("http")
async def _refuse_foreign_origins(request, call_next):
    """CORS only hides responses; a no-preflight POST from any website would still run. Refuse it."""
    origin = request.headers.get("origin")
    if origin and origin not in settings.cors_origins and not re.match(EXTENSION_ORIGIN_RE, origin):
        return JSONResponse(status_code=403, content={"detail": "origin not allowed"})
    return await call_next(request)


app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_origin_regex=EXTENSION_ORIGIN_RE,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_v1_router)
app.include_router(savings_router)


@app.get("/health")
async def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "scraper_mode": settings.scraper_mode,
        "llm": get_llm_status(),
    }


@app.get("/internal/scraper/stats", dependencies=[Depends(require_admin)])
async def scraper_stats() -> dict[str, Any]:
    """Per store and tier: requests, outcomes, escalations, parser drift, p50/p95 latency, bytes; proxy health."""
    return await get_orchestrator().stats()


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


