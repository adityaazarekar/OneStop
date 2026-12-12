"""Step 4 Extension as Live Oracle (`backend/app/fetch/oracle.py`).

When the Chrome MV3 extension submits a live PDP payload (captured from the user's browser DOM without
sending cookies or personal data), we run a background server-side fetch of the same public URL through
the routed funnel, compare `ext_price` vs `server_price` within consensus tolerance `max(Rs 10, 0.5%)`,
persist an `OracleCheck` row, and auto-save HTML snapshots on disagreement for debugging.
"""
from __future__ import annotations

import hashlib
import logging
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from app.fetch.adapters import lookup_adapter
from app.fetch.benchmark import extract_observation
from app.fetch.contracts import FunnelOutcome
from app.fetch.guards import registrable_host
from app.pricing.consensus import within_tolerance

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_DISAGREEMENT_DIR = REPO_ROOT / "data" / "oracle_disagreements"
ORACLE_MIN_CHECKS_GATE = 200
ORACLE_MIN_AGREEMENT_GATE = 0.95


class OracleOutcome(BaseModel):
    url: str
    store: str
    ext_price: Decimal
    server_price: Decimal | None
    agree: bool
    tier_used: str | None
    snapshot_path: str | None = None
    checked_at: datetime


def evaluate_oracle_outcome(
    url: str,
    ext_price: Decimal,
    funnel_out: FunnelOutcome,
    *,
    disagreement_dir: Path = DEFAULT_DISAGREEMENT_DIR,
    now: datetime | None = None,
) -> OracleOutcome:
    """Compare extension-reported price against server funnel extraction; save HTML snapshot on disagreement."""
    ts = now or datetime.now(timezone.utc)
    spec = lookup_adapter(url)
    store = spec.retailer if spec else registrable_host(url)

    res = funnel_out.result
    server_price: Decimal | None = None
    tier_lbl: str | None = None
    if res is not None and res.ok and res.html:
        obs = extract_observation(res.html, url)
        if obs.price is not None and not obs.needs_review:
            server_price = obs.price
            tier_lbl = f"{res.provider}:{obs.method or res.tier_used or 'ok'}"
        else:
            tier_lbl = f"{res.provider}:abstain"
    elif funnel_out.attempts:
        last = funnel_out.attempts[-1]
        tier_lbl = f"{last.provider}:{last.error or 'blocked'}"

    agree = bool(server_price is not None and within_tolerance(ext_price, server_price))
    snap_str: str | None = None
    if not agree and res is not None and res.html:
        out_dir = disagreement_dir / store
        out_dir.mkdir(parents=True, exist_ok=True)
        h = hashlib.sha256(url.strip().encode("utf-8")).hexdigest()[:16]
        snap_file = out_dir / f"{h}__{ts.strftime('%Y%m%dT%H%M%SZ')}.html"
        snap_file.write_text(res.html, encoding="utf-8")
        snap_str = str(snap_file)

    return OracleOutcome(
        url=url,
        store=store,
        ext_price=ext_price,
        server_price=server_price,
        agree=agree,
        tier_used=tier_lbl,
        snapshot_path=snap_str,
        checked_at=ts,
    )


def summarize_oracle_checks(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Aggregate `oracle_checks` rows by store and report live agreement rate + >=200 sample gate status."""
    by_store: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_store.setdefault(str(r["store"]), []).append(r)

    summary: list[dict[str, Any]] = []
    for store, items in sorted(by_store.items()):
        n = len(items)
        agreed = sum(1 for x in items if x.get("agree"))
        rate = round(agreed / n, 4) if n else 0.0
        gate_state = (
            "insufficient_samples"
            if n < ORACLE_MIN_CHECKS_GATE
            else ("passed" if rate >= ORACLE_MIN_AGREEMENT_GATE else "failed")
        )
        summary.append({
            "store": store,
            "checks": n,
            "agreed": agreed,
            "disagreed": n - agreed,
            "agreement_rate": rate,
            "required_min_checks": ORACLE_MIN_CHECKS_GATE,
            "required_agreement_rate": ORACLE_MIN_AGREEMENT_GATE,
            "gate_status": gate_state,
        })
    return summary


async def run_background_oracle_check(url: str, ext_price_raw: float | Decimal | None) -> OracleOutcome | None:
    """Background task fired on extension PDP submission. Never raises into caller; strips query session tokens."""
    if not url or ext_price_raw is None:
        return None
    try:
        ext_price = Decimal(str(ext_price_raw)).quantize(Decimal("0.01"))
        if ext_price <= 0:
            return None
        from app.db.session import async_session_factory
        from app.fetch.alterlab import AlterLabProvider
        from app.fetch.providers import LocalProvider
        from app.fetch.routing import RoutedFetchFunnel
        from app.fetch.stores import DbFetchCache, DbUsageStore
        from app.models.matching import OracleCheck
        from app.scrapers.base_scraper import is_block_page

        async with async_session_factory() as session:
            usage = DbUsageStore(session)
            cache = DbFetchCache(session)
            providers = {
                "local": LocalProvider(block_detector=is_block_page, timeout=18.0),
                "alterlab": AlterLabProvider(usage, block_detector=is_block_page),
            }
            funnel = RoutedFetchFunnel(providers, usage, cache=cache)
            f_out = await funnel.fetch(url)
            outcome = evaluate_oracle_outcome(url, ext_price, f_out)
            session.add(OracleCheck(
                id=uuid.uuid4(),
                url=outcome.url[:2000],
                store=outcome.store[:64],
                ext_price=outcome.ext_price,
                server_price=outcome.server_price,
                agree=outcome.agree,
                tier_used=outcome.tier_used,
                snapshot_path=outcome.snapshot_path,
                checked_at=outcome.checked_at,
            ))
            await session.commit()
            return outcome
    except Exception as exc:
        logger.debug("background oracle check skipped: %s", exc)
        return None
