"""Phase 0c shadow mode: run the exact-variant comparator beside the legacy matcher on live traffic and log
the verdict to `decision_traces` (mode="shadow") WITHOUT affecting what the user sees. Disabled by default
(SHADOW_MODE=false). Never raises into the request path.
"""
from __future__ import annotations

import logging
import uuid
from typing import Any

from app.config import settings

logger = logging.getLogger(__name__)


async def log_shadow_decision(
    src_payload: Any,
    cand_payload: Any,
    *,
    legacy_bucket: str,
    legacy_accepted: bool,
    tier_info: str = "",
    credits_used: int = 0,
) -> None:
    if not settings.shadow_mode:
        return
    try:
        from app.db.session import async_session_factory
        from app.matching.comparator import decide
        from app.matching.spec_builder import build_variant_spec
        from app.models.matching import DecisionTrace

        src, cand = build_variant_spec(src_payload), build_variant_spec(cand_payload)
        dec = decide(src, cand)
        decision = dec.model_dump(mode="json")
        decision["legacy"] = {
            "bucket": legacy_bucket,
            "accepted": legacy_accepted,
            "disagrees": legacy_accepted != (dec.bucket.value == "exact_match"),
        }
        async with async_session_factory() as session:
            session.add(DecisionTrace(
                id=uuid.uuid4(),
                source_spec_json=src.model_dump(mode="json"),
                cand_spec_json=cand.model_dump(mode="json"),
                decision_json=decision,
                versions={"comparator": "v2.0", "normalizer": "v2.0", "mode": "shadow"},
                mode="shadow",
                cost_json={"tier_info": tier_info, "credits_used": credits_used},
            ))
            await session.commit()
    except Exception as exc:  # shadow must never break live results
        logger.debug("shadow log skipped: %s", exc)
