"""Exact-variant gate for the live discovery/compare path.

The legacy matcher (`product_identity.compare_product_identities`) decides product identity
(brand, model codes, product type) and is tuned for real store titles, which differ in marketing
words. It treats a variant attribute that only one side states as a match, so a "1 TB" source could
be paired with a listing that never says its storage. The M1 comparator (`comparator.decide`)
checks every variant attribute (storage, RAM, colour, size, pack, unit size, condition) and returns
UNKNOWN when one side does not state it.

This gate runs both and keeps the more conservative verdict:
  rejected > variant_mismatch > unverified > legacy accepted bucket.
Identity stays with the legacy matcher (comparator core-model tokens are compared title-verbatim,
which rejects the same phone sold as "AI Smartphone"), so the comparator is called with identity
neutralised and only its attribute verdicts are used.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.matching.comparator import decide
from app.matching.contracts import AttrDiff, Verdict
from app.matching.spec_builder import build_variant_spec

# Store-local identifiers: another store never shows Amazon's ASIN, so "not stated" is not doubt.
_STORE_LOCAL_ATTRS = frozenset({"asin", "fsn"})

_BUCKET_RANK = {"rejected": 3, "variant_mismatch": 2, "unverified": 1, "lesser_known_store": 0, "exact_match": 0}

_ATTR_LABELS = {
    "storage": "Storage",
    "ram": "RAM",
    "color": "Colour",
    "size": "Size",
    "unit_size": "Quantity",
    "pack_qty": "Pack",
    "pack_config": "Pack",
    "condition": "Condition",
    "screen_size": "Screen",
    "mpn": "Model no.",
    "connectivity": "Connectivity",
    "edition": "Edition",
    "region": "Region",
    "bundle": "In the box",
}


@dataclass
class GateResult:
    bucket: str
    badges: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)


def _label(name: str) -> str:
    return _ATTR_LABELS.get(name, name.replace("_", " ").title())


def _badge(d: AttrDiff) -> str:
    if d.verdict == Verdict.MISMATCH:
        if d.cand_value and d.source_value:
            return f"{_label(d.name)}: {d.cand_value} (you picked {d.source_value})"
        return f"{_label(d.name)} differs"
    if d.cand_value and not d.source_value:
        return f"{_label(d.name)}: {d.cand_value} (not stated on your page)"
    if d.source_value and not d.cand_value:
        return f"{_label(d.name)} not confirmed (you picked {d.source_value})"
    return f"{_label(d.name)} not confirmed: {d.cand_value} vs {d.source_value}"


def _as_payload(obj: Any) -> Any:
    """CompetitorQuote and DB rows carry no variant_specs; read them as a title-only payload."""
    if hasattr(obj, "variant_specs"):
        return obj
    from app.schemas.extraction import ClientPayload

    return ClientPayload(
        retailer=getattr(obj, "retailer", "") or "",
        url=getattr(obj, "url", "") or "",
        title=getattr(obj, "title", "") or "",
        listed_price=getattr(obj, "listed_price", None),
    )


def gate_live_candidate(
    source_payload: Any,
    cand_payload: Any,
    *,
    legacy_bucket: str,
    legacy_badges: list[str] | None = None,
) -> GateResult:
    """Return the final bucket for one store listing. Never upgrades the legacy verdict."""
    legacy_badges = list(legacy_badges or [])
    if legacy_bucket == "rejected":
        return GateResult("rejected", legacy_badges, ["legacy_rejected"])

    src = build_variant_spec(_as_payload(source_payload))
    cand = build_variant_spec(_as_payload(cand_payload))
    # Identity is the legacy matcher's job; compare attributes only.
    neutral = {"brand": None, "product_type": None, "core_model": "x"}
    src = src.model_copy(update=neutral)
    cand = cand.model_copy(update=neutral)
    dec = decide(src, cand)

    if dec.bucket.value == "rejected":
        # Only a GTIN difference can reject here (identity fields are neutralised).
        return GateResult("rejected", legacy_badges, list(dec.reasons))

    mismatches = [d for d in dec.diffs if d.verdict == Verdict.MISMATCH]
    unknowns = [d for d in dec.diffs if d.verdict == Verdict.UNKNOWN and d.name not in _STORE_LOCAL_ATTRS]
    gtin_conflict = "gtin_collision_suspect" in dec.reasons

    if gtin_conflict:
        bucket = "unverified"
    elif mismatches or "pack_config_differs" in dec.reasons:
        bucket = "variant_mismatch"
    elif unknowns:
        bucket = "unverified"
    else:
        bucket = legacy_bucket

    if _BUCKET_RANK.get(legacy_bucket, 0) > _BUCKET_RANK.get(bucket, 0):
        bucket = legacy_bucket

    badges = list(legacy_badges)
    for d in mismatches + unknowns:
        b = _badge(d)
        if b not in badges:
            badges.append(b)
    if gtin_conflict and "Barcode conflicts with listed specs" not in badges:
        badges.append("Barcode conflicts with listed specs")
    return GateResult(bucket, badges, list(dec.reasons))


def title_variant_alignment(source_payload: Any, url: str, title: str) -> int:
    """Rank search hits before fetching: -1 when the hit title names a different variant,
    else how many of the source's variant attributes the title confirms. Never decides a match."""
    if not title:
        return 0
    from app.schemas.extraction import ClientPayload

    neutral = {"brand": None, "product_type": None, "core_model": "x", "gtin": None}
    src = build_variant_spec(source_payload).model_copy(update=neutral)
    if not src.attrs:
        return 0
    cand = build_variant_spec(ClientPayload(retailer="", url=url, title=title)).model_copy(update=neutral)
    dec = decide(src, cand)
    if "pack_config_differs" in dec.reasons or any(d.verdict == Verdict.MISMATCH for d in dec.diffs):
        return -1
    unknown = {d.name for d in dec.diffs if d.verdict == Verdict.UNKNOWN}
    return sum(1 for name in src.attrs if name not in unknown)
