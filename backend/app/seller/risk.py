"""Phase 5 Explainable Review & Seller Risk Engine (`backend/app/seller/risk.py`).

Features:
- Reviews: verified-purchase ratio, rating-distribution shape (polarization / hollow-middle),
  review bursts (48h window concentration), MinHash/shingle near-duplicates, reviewer diversity,
  recent-negative defect/authenticity keywords.
- Seller: marketplace rating, tenure (months), brand authorization, and GSTIN verification
  (offline format+checksum + final-winner-only API lookup via `GstinService`).
- Returns `"insufficient_data"` when review sample < `MIN_REVIEW_SAMPLE` and seller signals are absent.
- Never infers a missing GSTIN: displays `"GSTIN not available"`.
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.seller.gstin import GstinResult

MIN_REVIEW_SAMPLE = 5
_NEGATIVE_RISK_KEYWORDS = re.compile(
    r"\b(fake|counterfeit|refurbished|used\s+product|second\s+hand|defective|broken|wrong\s+item|clone|duplicate|scam|not\s+original)\b",
    re.I,
)
_WORD_RE = re.compile(r"[a-z0-9]+")


class ReviewSample(BaseModel):
    reviewer_id: str
    rating: int  # 1..5
    text: str
    verified_purchase: bool = False
    posted_at: datetime | None = None


class SellerProfileInput(BaseModel):
    seller_name: str | None = None
    marketplace_rating: float | None = None  # 0..5
    rating_count: int = 0
    seller_age_months: int | None = None
    brand_authorized: bool | None = None
    raw_gstin: str | None = None


class RiskAssessment(BaseModel):
    status: Literal["scored", "insufficient_data"]
    score_0_to_100: int | None
    gstin_display: str
    gstin_result: GstinResult | None = None
    feature_breakdown: dict[str, float | str | bool | None] = Field(default_factory=dict)
    flags: list[str] = Field(default_factory=list)


def _shingles(text: str, k: int = 3) -> set[str]:
    toks = _WORD_RE.findall(text.casefold())
    if len(toks) < k:
        return {" ".join(toks)} if toks else set()
    return {" ".join(toks[i : i + k]) for i in range(len(toks) - k + 1)}


def _minhash_signature(shingles: set[str], num_perm: int = 16) -> tuple[int, ...]:
    if not shingles:
        return tuple([0] * num_perm)
    sig: list[int] = []
    for seed in range(num_perm):
        prefix = f"{seed}:".encode("utf-8")
        sig.append(min(int.from_bytes(hashlib.md5(prefix + s.encode("utf-8")).digest()[:4], "little") for s in shingles))
    return tuple(sig)


def compute_near_duplicate_ratio(reviews: list[ReviewSample], threshold: float = 0.75) -> float:
    """Fraction of reviews whose 16-permutation MinHash signature matches a prior review >= threshold."""
    if len(reviews) < 2:
        return 0.0
    sigs = [_minhash_signature(_shingles(r.text)) for r in reviews]
    dup_count = 0
    for i in range(1, len(reviews)):
        if not reviews[i].text.strip():
            continue
        si = sigs[i]
        is_dup = any(
            sum(1 for a, b in zip(si, sigs[j]) if a == b) / len(si) >= threshold
            for j in range(i)
            if reviews[j].text.strip()
        )
        if is_dup:
            dup_count += 1
    return round(dup_count / len(reviews), 4)


def compute_burst_ratio(reviews: list[ReviewSample], window_hours: float = 48.0) -> float:
    """Maximum share of dated reviews falling inside any `window_hours` interval."""
    dated = sorted(r.posted_at.timestamp() for r in reviews if r.posted_at is not None)
    if len(dated) < 3:
        return 0.0
    win_s = window_hours * 3600.0
    best = 1
    left = 0
    for right, ts in enumerate(dated):
        while ts - dated[left] > win_s:
            left += 1
        best = max(best, right - left + 1)
    return round(best / len(dated), 4)


def compute_rating_shape_anomaly(reviews: list[ReviewSample], rating_hist: dict[int, int] | None = None) -> float:
    """Measures unnatural polarization / J-curve manipulation (high 5* + 1* with hollow 2*-4*). Returns 0..1."""
    counts = Counter(r.rating for r in reviews) if not rating_hist else Counter(rating_hist)
    total = sum(counts.values())
    if total < MIN_REVIEW_SAMPLE:
        return 0.0
    c1 = counts.get(1, 0) / total
    c5 = counts.get(5, 0) / total
    mid = (counts.get(2, 0) + counts.get(3, 0) + counts.get(4, 0)) / total
    if c5 >= 0.65 and c1 >= 0.20 and mid <= 0.15:
        return round(min(1.0, (c5 + c1) - mid), 4)
    return 0.0


def evaluate_review_and_seller_risk(
    reviews: list[ReviewSample],
    seller: SellerProfileInput,
    *,
    gstin_result: GstinResult | None = None,
    rating_hist: dict[int, int] | None = None,
) -> RiskAssessment:
    """Compute explainable 0-100 trust score + feature breakdown, or 'insufficient_data'."""
    if not seller.raw_gstin or not seller.raw_gstin.strip():
        gstin_display = "GSTIN not available"
    elif gstin_result is not None and gstin_result.status == "verified" and gstin_result.record is not None:
        gstin_display = f"{gstin_result.record.gstin} ({gstin_result.record.legal_name or 'verified'}, name_match={gstin_result.name_match})"
    elif gstin_result is not None:
        gstin_display = f"{seller.raw_gstin.strip().upper()} ({gstin_result.status})"
    else:
        gstin_display = f"{seller.raw_gstin.strip().upper()} (not queried)"

    has_seller_signal = seller.marketplace_rating is not None or seller.seller_age_months is not None or seller.brand_authorized is not None
    if len(reviews) < MIN_REVIEW_SAMPLE and not has_seller_signal:
        return RiskAssessment(
            status="insufficient_data",
            score_0_to_100=None,
            gstin_display=gstin_display,
            gstin_result=gstin_result,
            feature_breakdown={"review_count": len(reviews), "reason": f"sample_below_{MIN_REVIEW_SAMPLE}"},
        )

    n = len(reviews)
    vp_ratio = round(sum(1 for r in reviews if r.verified_purchase) / n, 4) if n else None
    dup_ratio = compute_near_duplicate_ratio(reviews) if n else 0.0
    burst_ratio = compute_burst_ratio(reviews) if n else 0.0
    shape_anomaly = compute_rating_shape_anomaly(reviews, rating_hist)
    diversity = round(len({r.reviewer_id for r in reviews if r.reviewer_id}) / n, 4) if n else None
    recent_slice = reviews[: min(20, n)]
    neg_kw_ratio = (
        round(sum(1 for r in recent_slice if _NEGATIVE_RISK_KEYWORDS.search(r.text)) / len(recent_slice), 4)
        if recent_slice
        else 0.0
    )

    score = 75.0
    flags: list[str] = []

    if vp_ratio is not None:
        score += (vp_ratio - 0.60) * 20.0
        if vp_ratio < 0.40:
            flags.append("low_verified_purchase_ratio")

    if dup_ratio > 0.15:
        score -= dup_ratio * 35.0
        flags.append("high_near_duplicate_reviews")

    if burst_ratio > 0.50:
        score -= (burst_ratio - 0.40) * 30.0
        flags.append("review_burst_detected")

    if shape_anomaly > 0.50:
        score -= shape_anomaly * 20.0
        flags.append("polarized_rating_distribution")

    if diversity is not None and diversity < 0.80:
        score -= (0.85 - diversity) * 25.0
        flags.append("low_reviewer_diversity")

    if neg_kw_ratio > 0.15:
        score -= neg_kw_ratio * 40.0
        flags.append("recent_authenticity_or_defect_complaints")

    if seller.marketplace_rating is not None:
        score += (seller.marketplace_rating - 3.8) * 12.0
        if seller.marketplace_rating < 3.5:
            flags.append("low_seller_rating")

    if seller.seller_age_months is not None:
        if seller.seller_age_months >= 24:
            score += 5.0
        elif seller.seller_age_months < 3:
            score -= 8.0
            flags.append("new_seller_account")

    if seller.brand_authorized is True:
        score += 8.0
    elif seller.brand_authorized is False:
        score -= 10.0
        flags.append("unauthorized_reseller")

    if gstin_result is not None:
        if gstin_result.status == "invalid_format" or gstin_result.status == "not_found":
            score -= 25.0
            flags.append(f"gstin_{gstin_result.status}")
        elif gstin_result.status == "verified":
            if gstin_result.name_match == "match":
                score += 6.0
            elif gstin_result.name_match == "mismatch":
                score -= 18.0
                flags.append("gstin_legal_name_mismatch")

    clamped = max(0, min(100, int(round(score))))
    return RiskAssessment(
        status="scored",
        score_0_to_100=clamped,
        gstin_display=gstin_display,
        gstin_result=gstin_result,
        feature_breakdown={
            "review_count": n,
            "verified_purchase_ratio": vp_ratio,
            "minhash_near_duplicate_ratio": dup_ratio,
            "review_burst_ratio": burst_ratio,
            "rating_shape_anomaly": shape_anomaly,
            "reviewer_diversity": diversity,
            "recent_negative_keyword_ratio": neg_kw_ratio,
            "seller_marketplace_rating": seller.marketplace_rating,
            "seller_age_months": seller.seller_age_months,
            "brand_authorized": seller.brand_authorized,
            "gstin_status": gstin_result.status if gstin_result else "not_queried",
            "gstin_name_match": gstin_result.name_match if gstin_result else "unknown",
        },
        flags=flags,
    )

