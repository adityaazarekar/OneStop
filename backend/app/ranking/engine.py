"""Phase 6 Ranking, UI Verification Gate & SSE Delivery Engine (`backend/app/ranking/engine.py`).

Invariants enforced:
1. 0 unverified values reach the UI: `sanitize_listing_for_ui` replaces any `VerifiedField(verified=False)`
   with `"not verified"` and strips unverified numbers before display or math.
2. Composite score (lower is better, in INR-equivalent `Decimal`):
     `total_ranking_cost = payable_now + risk_penalty_inr + delivery_penalty_inr + return_policy_penalty_inr`
   with a visible breakdown.
3. Winner Guardrail: ONLY `bucket == Bucket.EXACT`, `in_stock == True`, `price_verified == True`,
   `needs_review == False`, `price_truth_can_win == True`, and `experimental == False` can win.
4. Short-TTL cache keyed by `(canonical_url, pincode)` + SSE event generator (fast verdict first,
   other stores as verified, quick-commerce by pincode last with `experimental=True`).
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
    payment: PaymentBreakdown | None = None
    risk: RiskAssessment | None = None
    delivery: DeliveryTerms | None = None
    return_policy: ReturnPolicyTerms | None = None
    tier_confirmed: bool = False
    needs_review: bool = False
    experimental: bool = False  # True for quick-commerce pincode sessions


class RankedStoreView(BaseModel):
    """UI-safe representation: zero unverified values ever appear here."""

    store: str
    url: str
    bucket: str
    title: str
    displayed_price: str  # formatted INR or "not verified"
    in_stock: str  # "in_stock" | "out_of_stock" | "not verified"
    seller_name: str
    gstin_display: str
    payable_now_inr: Decimal | None
    post_purchase_value_inr: Decimal
    risk_score_0_to_100: int | str  # int or "insufficient_data"
    total_ranking_cost_inr: Decimal | None
    visible_breakdown: dict[str, str]
    eligible_to_win: bool
    is_recommended_winner: bool = False
    abstain_Or_disqualify_reason: str | None = None
    experimental: bool = False


def compute_risk_penalty_inr(payable_now: Decimal, risk: RiskAssessment | None) -> Decimal:
    """Deterministic risk penalty in INR: 0 for score >= 85; scales up to 12% of price for low trust scores.
    Insufficient data carries a modest 2.5% uncertainty penalty."""
    if risk is None or risk.status == "insufficient_data" or risk.score_0_to_100 is None:
        return q2(payable_now * Decimal("0.025"))
    s = risk.score_0_to_100
    if s >= 85:
        return Decimal("0.00")
    gap = Decimal(str(85 - s)) / Decimal("85")
    return q2(payable_now * gap * Decimal("0.12"))


def compute_delivery_penalty_inr(delivery: DeliveryTerms | None) -> Decimal:
    """Penalty for slow or unverified pincode delivery (Rs 40 per day beyond 2 days; Rs 150 if unverified)."""
    if delivery is None or not delivery.verified:
        return Decimal("150.00")
    if not delivery.serviceable:
        return Decimal("999999.00")
    days = max(0, (delivery.estimated_days or 3) - 2)
    return q2(Decimal(days) * Decimal("40.00") + delivery.delivery_fee_inr)


def compute_return_policy_penalty_inr(payable_now: Decimal, policy: ReturnPolicyTerms | None) -> Decimal:
    """Penalty for restrictive or unverified return policy."""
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
    """Enforce zero unverified values in UI, run Phase 2 MAD price truth across the exact-match cluster,
    compute composite scores with visible breakdowns, and select a winner (or abstain with explanation)."""
    # 1. Run Phase 2 MAD price truth across verified exact-match prices
    cluster_points: list[PricePoint] = []
    for item in listings:
        if (
            item.bucket == Bucket.EXACT
            and item.price_field.verified
            and item.price_field.value is not None
            and Decimal(str(item.price_field.value)) > 0
        ):
            cluster_points.append(
                PricePoint(
                    key=item.url,
                    price=Decimal(str(item.price_field.value)),
                    confirmed=item.tier_confirmed,
                )
            )
    truth_by_url = {v.key: v for v in assess_cluster(cluster_points)}

    views: list[RankedStoreView] = []
    for item in listings:
        title_ui = str(item.title_field.value) if item.title_field.verified and item.title_field.value else "not verified"
        stock_ui = str(item.in_stock_field.value) if item.in_stock_field.verified and item.in_stock_field.value else "not verified"
        seller_ui = str(item.seller_field.value) if item.seller_field.verified and item.seller_field.value else "not verified"

        if item.risk is not None:
            gstin_ui = item.risk.gstin_display
            risk_ui: int | str = item.risk.score_0_to_100 if item.risk.status == "scored" and item.risk.score_0_to_100 is not None else "insufficient_data"
        elif item.gstin_field.verified and item.gstin_field.value:
            gstin_ui = str(item.gstin_field.value)
            risk_ui = "insufficient_data"
        else:
            gstin_ui = "GSTIN not available"
            risk_ui = "insufficient_data"

        price_ok = item.price_field.verified and item.price_field.value is not None and Decimal(str(item.price_field.value)) > 0
        if not price_ok:
            views.append(
                RankedStoreView(
                    store=item.store,
                    url=item.url,
                    bucket=item.bucket.value,
                    title=title_ui,
                    displayed_price="not verified",
                    in_stock=stock_ui,
                    seller_name=seller_ui,
                    gstin_display=gstin_ui,
                    payable_now_inr=None,
                    post_purchase_value_inr=Decimal("0.00"),
                    risk_score_0_to_100=risk_ui,
                    total_ranking_cost_inr=None,
                    visible_breakdown={"status": "price not verified — excluded from math and ranking"},
                    eligible_to_win=False,
                    abstain_Or_disqualify_reason="price_not_verified",
                    experimental=item.experimental,
                )
            )
            continue

        raw_price = q2(Decimal(str(item.price_field.value)))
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

    # Sort: eligible exact winners first by total_ranking_cost_inr, then non-experimental, then experimental quick-commerce last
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
            else "Abstained from recommending a winner: no store listing met all verification, exact-variant, in-stock, and price-truth gates."
        ),
        "recommended_winner": winner.model_dump(mode="json") if winner else None,
        "ranked_stores": [v.model_dump(mode="json") for v in views],
    }


class UrlPincodeRankingCache:
    """Short-TTL cache keyed by `(url, pincode)`."""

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
    """SSE event stream:
    1. `event: fast_verdict` with primary source listing status (<2s warm).
    2. `event: store_verified` for each standard retail listing as verified.
    3. `event: quick_commerce_experimental` for experimental quick-commerce listings last.
    4. `event: final_ranking` with the complete `sanitize_and_rank_listings` result."""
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

