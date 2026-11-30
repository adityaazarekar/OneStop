"""Phase 6 & Step 9 Ranking, Consensus Enforcement, Honest UI States & SSE Engine (`backend/app/ranking/engine.py`).

Invariants enforced:
1. 0 unverified values reach the UI: any `VerifiedField(verified=False)` renders `"not verified"`.
2. Step 3 Consensus Integration: when `consensus_observations` are attached to a listing:
   - `VERIFIED` (>=2 distinct source families agree, 0 conflicts): `verification_state="Verified"`, eligible to win.
   - `SINGLE_SOURCE` (1 source family only): `verification_state="Unconfirmed"`, NEVER eligible to win (`0` single-source winners).
   - `CONFLICT` (families disagree beyond max(Rs 10, 0.5%)): `verification_state="Needs review"` with conflicting values shown, NEVER wins.
   - Stale observations older than `max_obs_age_seconds` are excluded (`NO_FRESH_DATA`).
3. Step 1 Support Gate: any store with `store_support_status == "limited_support"` (<85% live-truth accuracy)
   is marked `"limited_support"` in the UI and excluded from winner selection.
4. Winner Guardrail: ONLY `EXACT` + `in_stock` + `Verified` + `price_truth.can_win` + `supported` + non-experimental wins.
"""
from __future__ import annotations

import hashlib
import json
import time
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.fetch.contracts import VerifiedField
from app.matching.contracts import Bucket
from app.pricing.consensus import ResolutionStatus, resolve
from app.pricing.context import PriceContext, PriceObservation, format_as_of
from app.pricing.offers import PaymentBreakdown, q2
from app.pricing.truth import PricePoint, assess_cluster
from app.seller.risk import RiskAssessment


class DeliveryTerms(BaseModel):
    pincode: str
    serviceable: bool = True
    estimated_days: int | None = None
    delivery_fee_inr: Decimal = Decimal("0.00")
    verified: bool = True


class ReturnPolicyTerms(BaseModel):
    kind: Literal["refund", "replacement_only", "service_center_only", "no_return", "unknown"] = "unknown"
    window_days: int = 0
    verified: bool = False


class RankableStoreListing(BaseModel):
    store: str
    url: str
    bucket: Bucket
    title_field: VerifiedField
    price_field: VerifiedField
    in_stock_field: VerifiedField
    seller_field: VerifiedField
    gstin_field: VerifiedField
    consensus_observations: list[PriceObservation] | None = None
    target_context: PriceContext | None = None
    max_obs_age_seconds: int = 3600
    now: datetime | None = None
    store_support_status: Literal["supported", "below_target", "limited_support"] = "supported"
    payment: PaymentBreakdown | None = None
    risk: RiskAssessment | None = None
    delivery: DeliveryTerms | None = None
    return_policy: ReturnPolicyTerms | None = None
    tier_confirmed: bool = False
    needs_review: bool = False
    experimental: bool = False  # True for quick-commerce pincode sessions


class RankedStoreView(BaseModel):
    """UI-safe representation: Honest UI states + zero unverified values."""

    store: str
    url: str
    bucket: str
    title: str
    displayed_price: str  # formatted INR, "not verified", or "Needs review (...)"
    verification_state: Literal["Verified", "Unconfirmed", "Needs review"] = "Needs review"
    agreeing_sources: list[str] = Field(default_factory=list)
    conflicting_values: list[str] = Field(default_factory=list)
    as_of_display: str = "timestamp not verified"
    store_support_status: str = "supported"
    in_stock: str  # "in_stock" | "out_of_stock" | "not verified"
    seller_name: str
    gstin_display: str
    payable_now_inr: Decimal | None
    post_purchase_value_inr: Decimal
    risk_score_0_to_100: int | str
    total_ranking_cost_inr: Decimal | None
    visible_breakdown: dict[str, str]
    eligible_to_win: bool
    is_recommended_winner: bool = False
    abstain_Or_disqualify_reason: str | None = None
    experimental: bool = False


def compute_risk_penalty_inr(payable_now: Decimal, risk: RiskAssessment | None) -> Decimal:
    if risk is None or risk.status == "insufficient_data" or risk.score_0_to_100 is None:
        return q2(payable_now * Decimal("0.025"))
    s = risk.score_0_to_100
    if s >= 85:
        return Decimal("0.00")
    gap = Decimal(str(85 - s)) / Decimal("85")
    return q2(payable_now * gap * Decimal("0.12"))


def compute_delivery_penalty_inr(delivery: DeliveryTerms | None) -> Decimal:
    if delivery is None or not delivery.verified:
        return Decimal("150.00")
    if not delivery.serviceable:
        return Decimal("999999.00")
    days = max(0, (delivery.estimated_days or 3) - 2)
    return q2(Decimal(days) * Decimal("40.00") + delivery.delivery_fee_inr)


def compute_return_policy_penalty_inr(payable_now: Decimal, policy: ReturnPolicyTerms | None) -> Decimal:
    if policy is None or not policy.verified or policy.kind == "unknown":
        return q2(payable_now * Decimal("0.02"))
    if policy.kind == "refund" and policy.window_days >= 7:
        return Decimal("0.00")
    if policy.kind == "replacement_only" and policy.window_days >= 7:
        return q2(payable_now * Decimal("0.015"))
    if policy.kind == "service_center_only":
        return q2(payable_now * Decimal("0.04"))
    return q2(payable_now * Decimal("0.08"))


def sanitize_and_rank_listings(listings: list[RankableStoreListing]) -> dict[str, Any]:
    """Enforce zero unverified values in UI, Step 3 multi-source consensus, Step 1 store support gates,
    and Phase 2 MAD price truth across the exact-match cluster."""
    resolutions_by_url = {}
    effective_raw_price_by_url: dict[str, Decimal] = {}

    for item in listings:
        if item.consensus_observations is not None:
            res = resolve(
                item.consensus_observations,
                target_context=item.target_context,
                now=item.now,
                max_age_seconds=item.max_obs_age_seconds,
            )
            resolutions_by_url[item.url] = res
            if res.value is not None and res.value > 0:
                effective_raw_price_by_url[item.url] = res.value
        elif item.price_field.verified and item.price_field.value is not None and Decimal(str(item.price_field.value)) > 0:
            effective_raw_price_by_url[item.url] = q2(Decimal(str(item.price_field.value)))

    cluster_points: list[PricePoint] = []
    for item in listings:
        p_val = effective_raw_price_by_url.get(item.url)
        res = resolutions_by_url.get(item.url)
        if item.bucket == Bucket.EXACT and p_val is not None and (res is None or res.status == ResolutionStatus.VERIFIED):
            cluster_points.append(PricePoint(key=item.url, price=p_val, confirmed=item.tier_confirmed or (res is not None)))
    truth_by_url = {v.key: v for v in assess_cluster(cluster_points)}

    views: list[RankedStoreView] = []
    for item in listings:
        title_ui = str(item.title_field.value) if item.title_field.verified and item.title_field.value else "not verified"
        stock_ui = str(item.in_stock_field.value) if item.in_stock_field.verified and item.in_stock_field.value else "not verified"
        seller_ui = str(item.seller_field.value) if item.seller_field.verified and item.seller_field.value else "not verified"

        if item.risk is not None:
            gstin_ui = item.risk.gstin_display
            risk_ui: int | str = (
                item.risk.score_0_to_100
                if item.risk.status == "scored" and item.risk.score_0_to_100 is not None
                else "insufficient_data"
            )
        elif item.gstin_field.verified and item.gstin_field.value:
            gstin_ui = str(item.gstin_field.value)
            risk_ui = "insufficient_data"
        else:
            gstin_ui = "GSTIN not available"
            risk_ui = "insufficient_data"

        res = resolutions_by_url.get(item.url)

        # Case A: Step 3 Consensus CONFLICT -> Needs review with conflicting values shown
        if res is not None and res.status == ResolutionStatus.CONFLICT:
            c_strs = [f"{v:.2f}" for v in res.conflicting_values]
            views.append(
                RankedStoreView(
                    store=item.store,
                    url=item.url,
                    bucket=item.bucket.value,
                    title=title_ui,
                    displayed_price=f"Needs review ({' vs '.join(c_strs)})",
                    verification_state="Needs review",
                    agreeing_sources=[],
                    conflicting_values=c_strs,
                    as_of_display=res.as_of_display,
                    store_support_status=item.store_support_status,
                    in_stock=stock_ui,
                    seller_name=seller_ui,
                    gstin_display=gstin_ui,
                    payable_now_inr=None,
                    post_purchase_value_inr=Decimal("0.00"),
                    risk_score_0_to_100=risk_ui,
                    total_ranking_cost_inr=None,
                    visible_breakdown={"status": "conflicting prices across sources — needs review"},
                    eligible_to_win=False,
                    abstain_Or_disqualify_reason="consensus_conflict",
                    experimental=item.experimental,
                )
            )
            continue

        # Case B: Missing, unverified, or stale price
        raw_price = effective_raw_price_by_url.get(item.url)
        if raw_price is None:
            reason_code = "stale_or_missing_observations" if res is not None else "price_not_verified"
            views.append(
                RankedStoreView(
                    store=item.store,
                    url=item.url,
                    bucket=item.bucket.value,
                    title=title_ui,
                    displayed_price="not verified",
                    verification_state="Needs review",
                    agreeing_sources=[],
                    as_of_display=res.as_of_display if res is not None else "timestamp not verified",
                    store_support_status=item.store_support_status,
                    in_stock=stock_ui,
                    seller_name=seller_ui,
                    gstin_display=gstin_ui,
                    payable_now_inr=None,
                    post_purchase_value_inr=Decimal("0.00"),
                    risk_score_0_to_100=risk_ui,
                    total_ranking_cost_inr=None,
                    visible_breakdown={"status": "price not verified or expired — excluded from math and ranking"},
                    eligible_to_win=False,
                    abstain_Or_disqualify_reason=reason_code,
                    experimental=item.experimental,
                )
            )
            continue

        # Determine Honest UI state & agreeing sources
        if res is not None:
            v_state: Literal["Verified", "Unconfirmed", "Needs review"] = (
                "Verified" if res.status == ResolutionStatus.VERIFIED else "Unconfirmed"
            )
            sources_list = [f.value for f in res.agreeing_families]
            as_of_str = res.as_of_display
            consensus_can_win = res.can_win
        else:
            age_s = (
                ((item.now or datetime.now(timezone.utc)) - item.price_field.fetched_at).total_seconds()
                if item.price_field.fetched_at.tzinfo
                else 0.0
            )
            is_stale_direct = age_s > float(item.max_obs_age_seconds)
            v_state = "Needs review" if (item.needs_review or is_stale_direct) else "Verified"
            sources_list = [item.price_field.method] if v_state == "Verified" else []
            as_of_str = format_as_of(item.price_field.fetched_at, now=item.now)
            consensus_can_win = not is_stale_direct and not item.needs_review

        payable = item.payment.payable_now if item.payment is not None else raw_price
        post_val = item.payment.post_purchase_value if item.payment is not None else Decimal("0.00")
        inst_disc = item.payment.instant_discount if item.payment is not None else Decimal("0.00")
        mand_fees = item.payment.mandatory_fees if item.payment is not None else Decimal("0.00")

        risk_pen = compute_risk_penalty_inr(payable, item.risk)
        deliv_pen = compute_delivery_penalty_inr(item.delivery)
        ret_pen = compute_return_policy_penalty_inr(payable, item.return_policy)
        total_cost = q2(payable + risk_pen + deliv_pen + ret_pen)

        truth = truth_by_url.get(item.url)
        truth_can_win = truth.can_win if truth is not None else True
        serviceable = item.delivery.serviceable if item.delivery is not None else True

        disqualify: str | None = None
        if item.experimental:
            disqualify = "experimental_quick_commerce"
        elif item.store_support_status == "limited_support":
            disqualify = "store_limited_support"
        elif not consensus_can_win:
            disqualify = "single_source_unconfirmed" if v_state == "Unconfirmed" else "stale_or_needs_review"
        elif item.bucket != Bucket.EXACT:
            disqualify = f"bucket_{item.bucket.value}"
        elif stock_ui != "in_stock":
            disqualify = f"stock_{stock_ui}"
        elif item.needs_review:
            disqualify = "needs_review_tier_disagreement"
        elif not truth_can_win:
            disqualify = "price_truth_mad_outlier_unconfirmed"
        elif not serviceable:
            disqualify = "pincode_not_serviceable"

        eligible = disqualify is None
        breakdown = {
            "verification_state": v_state,
            "agreeing_sources": ", ".join(sources_list) if sources_list else "none",
            "as_of": as_of_str,
            "listed_price_inr": f"{raw_price:.2f}",
            "instant_discount_inr": f"-{inst_disc:.2f}",
            "mandatory_fees_inr": f"+{mand_fees:.2f}",
            "payable_now_inr": f"{payable:.2f}",
            "post_purchase_cashback_or_points_inr": f"{post_val:.2f} (shown separately, not subtracted)",
            "risk_penalty_inr": f"+{risk_pen:.2f}",
            "delivery_penalty_inr": f"+{deliv_pen:.2f}",
            "return_policy_penalty_inr": f"+{ret_pen:.2f}",
            "total_ranking_cost_inr": f"{total_cost:.2f}",
            "price_truth_status": truth.status if truth else "not_applicable",
        }
        views.append(
            RankedStoreView(
                store=item.store,
                url=item.url,
                bucket=item.bucket.value,
                title=title_ui,
                displayed_price=f"{raw_price:.2f}",
                verification_state=v_state,
                agreeing_sources=sources_list,
                as_of_display=as_of_str,
                store_support_status=item.store_support_status,
                in_stock=stock_ui,
                seller_name=seller_ui,
                gstin_display=gstin_ui,
                payable_now_inr=payable,
                post_purchase_value_inr=post_val,
                risk_score_0_to_100=risk_ui,
                total_ranking_cost_inr=total_cost,
                visible_breakdown=breakdown,
                eligible_to_win=eligible,
                abstain_Or_disqualify_reason=disqualify,
                experimental=item.experimental,
            )
        )

    views.sort(
        key=lambda v: (
            0 if v.eligible_to_win else (2 if v.experimental else 1),
            v.total_ranking_cost_inr if v.total_ranking_cost_inr is not None else Decimal("999999999.00"),
        )
    )

    winner: RankedStoreView | None = None
    for v in views:
        if v.eligible_to_win:
            v.is_recommended_winner = True
            winner = v
            break

    return {
        "abstained": winner is None,
        "abstain_explanation": (
            None
            if winner is not None
            else "Abstained from recommending a winner: no store listing met all verification, multi-source consensus, exact-variant, in-stock, and price-truth gates."
        ),
        "recommended_winner": winner.model_dump(mode="json") if winner else None,
        "ranked_stores": [v.model_dump(mode="json") for v in views],
    }


class UrlPincodeRankingCache:
    def __init__(self, ttl_s: float = 180.0) -> None:
        self._ttl = ttl_s
        self._store: dict[str, tuple[float, dict[str, Any]]] = {}

    @staticmethod
    def _key(url: str, pincode: str) -> str:
        raw = f"{url.strip()}|{pincode.strip()}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def get(self, url: str, pincode: str) -> dict[str, Any] | None:
        hit = self._store.get(self._key(url, pincode))
        if hit is None:
            return None
        ts, payload = hit
        if time.monotonic() - ts > self._ttl:
            del self._store[self._key(url, pincode)]
            return None
        return payload

    def put(self, url: str, pincode: str, payload: dict[str, Any]) -> None:
        self._store[self._key(url, pincode)] = (time.monotonic(), payload)


async def stream_ranked_verdicts(listings: list[RankableStoreListing]) -> AsyncIterator[str]:
    ranked = sanitize_and_rank_listings(listings)
    stores = ranked["ranked_stores"]
    standard = [s for s in stores if not s["experimental"]]
    quick_comm = [s for s in stores if s["experimental"]]

    fast_payload = {
        "recommended_winner": ranked["recommended_winner"],
        "abstained": ranked["abstained"],
        "abstain_explanation": ranked["abstain_explanation"],
    }
    yield f"event: fast_verdict\ndata: {json.dumps(fast_payload)}\n\n"
    for s in standard:
        yield f"event: store_verified\ndata: {json.dumps(s)}\n\n"
    for qc in quick_comm:
        yield f"event: quick_commerce_experimental\ndata: {json.dumps(qc)}\n\n"
    yield f"event: final_ranking\ndata: {json.dumps(ranked)}\n\n"
