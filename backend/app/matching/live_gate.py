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

import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from app.matching.comparator import decide
from app.matching.consumables import read_consumable
from app.matching.contracts import Attr, AttrDiff, AttrKind, Evidence, Source, VariantSpec, Verdict
from app.matching.model_codes import colour_is_only_a_name
from app.matching.normalize import normalize_gtin
from app.matching.spec_builder import _build_typed_attr, build_variant_spec
from app.matching.variant_comparison import _INCHES_RE, BIG_SCREEN_INCHES, QUANTITY_SIZE_RE, _screen, same_colour, title_names_colour

# Store-local identifiers: another store never shows Amazon's ASIN, so "not stated" is not doubt.
_STORE_LOCAL_ATTRS = frozenset({"asin", "fsn"})

# Established retailers label every non-new item in its title or link, so a listing there that says
# nothing is new. Any other shop must state the condition itself.
_STATES_NON_NEW_DOMAINS = (
    "amazon.in", "flipkart.com", "croma.com", "reliancedigital.in", "vijaysales.com",
    "tatacliq.com", "jiomart.com", "myntra.com", "ajio.com", "nykaa.com", "nykaafashion.com", "firstcry.com",
    "poorvika.com", "sangeethamobiles.com", "paiinternational.in", "myg.in",
)
# These sellers deal in used and refurbished devices, and their titles often leave it out
USED_GOODS_SELLERS = ("cashify", "budli", "sahivalue", "2gud", "xtracover", "yaantra", "fonezone")
_NON_NEW_RE = re.compile(
    r"\b(?:refurb\w*|renewed|reconditioned|pre[\s\-_]?owned|second[\s\-_]?hand|used|open[\s\-_]?box|unboxed)\b", re.I
)

# A listing that differs only in these is still the same model in another finish.
_FINISH_ATTRS = frozenset({"color"})
# Extra detail that may be missing on the user's page without making the listing a different product.
_EXTRA_DETAIL_ATTRS = frozenset({"ram", "color"})
# Legacy badges that are not the name of a finish ("Pro Tier", "Outlier Price").
_NOT_A_FINISH_RE = re.compile(
    r"\d|\b(?:tier|model|price|standard|pack|set|combo|refurb\w*|renewed|used|box|edition|wi-?fi|cellular|lte|gps)\b", re.I
)

_BUCKET_RANK = {"rejected": 3, "variant_mismatch": 2, "unverified": 1, "lesser_known_store": 0, "exact_match": 0}

_ATTR_LABELS = {
    "storage": "Storage",
    "ram": "RAM",
    "color": "Colour",
    "size": "Size",
    "unit_size": "Quantity",
    "pack_qty": "Pack",
    "pack_config": "Pack",
    "flavour": "Flavour",
    "contents": "Combo contents",
    "condition": "Condition",
    "screen_size": "Screen",
    "mpn": "Model no.",
    "connectivity": "Connectivity",
    "edition": "Edition",
    "region": "Region",
    "bundle": "In the box",
    "lens": "Lens",
}


def shopper_specs(specs: dict[str, Any] | None, title: str | None) -> dict[str, Any]:
    """The saved details without two that nobody chose: a colour word out of the product's name ("Ice Cream Sandwich
    Tee"), and for clothes the empty size picker. No size was picked, so no shop can have the wrong one."""
    from app.services.product_matcher import _guess_category

    out = dict(specs or {})
    food = read_consumable(title, out)
    if food:
        out["consumable"] = {
            "flavour": food.flavour if "flavour" not in food.unresolved else "",
            "pack": food.pack if not {"unit_size", "pack_qty", "contents"}.intersection(food.unresolved) else "",
            "contents": food.contents if not re.search(r"\d", food.contents) else "",
            "count": food.count,
            "unresolved": list(food.unresolved),
        }
    chosen = dict(out.get("selected_attrs") or {})
    if not (chosen.get("color") or {}).get("value") and colour_is_only_a_name(title or "", str(out.get("color") or "")):
        out.pop("color")
    if "size" in chosen and not (chosen["size"] or {}).get("value") and not out.get("size") and _guess_category(title or "") == "fashion":
        chosen.pop("size")
        out["selected_attrs"] = chosen
    return out


@dataclass
class GateResult:
    bucket: str
    badges: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    # Set when the listing is the same model in another finish, or only states extra detail.
    # It is shown next to the confirmed prices with this text, and never wins.
    variant_note: str | None = None


def _label(name: str) -> str:
    return _ATTR_LABELS.get(name, name.replace("_", " ").title())


def _badge(d: AttrDiff) -> str:
    if d.name == "condition" and not d.cand_value:
        return "The store does not say if it is new"
    if d.name == "condition" and d.cand_value and d.cand_value != "new":
        return {"used": "Pre-owned, not new", "refurbished": "Refurbished, not new"}.get(d.cand_value, "Opened or display unit, not new")
    if d.verdict == Verdict.MISMATCH:
        if d.cand_value and d.source_value:
            return f"{_label(d.name)}: {d.cand_value} (you picked {d.source_value})"
        return f"{_label(d.name)} differs"
    if d.cand_value and not d.source_value:
        return f"{_label(d.name)}: {d.cand_value} (not stated on your page)"
    if d.source_value and not d.cand_value:
        return f"{_label(d.name)} not confirmed (you picked {d.source_value})"
    if not d.cand_value:
        return f"{_label(d.name)} not confirmed"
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


def _assume_new_at_established_retailer(src: VariantSpec, cand: VariantSpec, payload: Any) -> VariantSpec:
    """Fill a missing condition with "new" for established retailers whose title and link name no other."""
    wanted = src.attrs.get("condition")
    if wanted is None or wanted.norm != "new" or "condition" in cand.attrs:
        return cand
    url = getattr(payload, "url", "") or ""
    host = (urlparse(url).hostname or "").lower()
    # The maker's own store ("lg.com", "store.sony.com") names refurbished units as such too
    brand = re.sub(r"[^a-z0-9]", "", (getattr(payload, "brand", "") or "").lower())
    own_store = len(brand) >= 2 and brand in host.split(".")[:-1]
    if not own_store and not any(host == d or host.endswith("." + d) for d in _STATES_NON_NEW_DOMAINS):
        return cand
    text = f"{getattr(payload, 'title', '') or ''} {re.sub(r'[/_-]+', ' ', urlparse(url).path)}"
    if _NON_NEW_RE.search(text):
        return cand
    condition = Attr(
        name="condition", kind=AttrKind.ENUM, raw="new", norm="new",
        evidence=Evidence(source=Source.TITLE_PARSE, span="", confidence=0.8),
    )
    return cand.model_copy(update={"attrs": {**cand.attrs, "condition": condition}})


def _read_colour_named_like_source(src: VariantSpec, cand: VariantSpec, payload: Any) -> VariantSpec:
    """Read a marketing colour the parser does not know ("Frost") when the listing's title names the same one.

    It must be a whole part of the title, so "Black" is not found in "Black Titanium"."""
    wanted = src.attrs.get("color")
    if wanted is None or not wanted.raw:
        return cand
    # A colour read from the title may be cut short ("Black" out of "Black Grey"); one the page selected stands.
    if "color" in cand.attrs and cand.attrs["color"].evidence.source != Source.TITLE_PARSE:
        return cand
    parts = re.split(r"\s*[,;/|()\[\]]\s*|\s+[-–—]\s+", (getattr(payload, "title", "") or ""))
    name = " ".join(wanted.raw.casefold().split())
    hit = next((p for p in parts if " ".join(p.casefold().split()) == name), None)
    if hit is None and title_names_colour(getattr(payload, "title", "") or "", wanted.raw):
        hit = wanted.raw
    if hit is None:
        return cand
    colour = wanted.model_copy(
        update={"raw": hit, "evidence": Evidence(source=Source.TITLE_PARSE, span=hit, confidence=0.9)}
    )
    return cand.model_copy(update={"attrs": {**cand.attrs, "color": colour}})


def _variant_note(diffs: list[AttrDiff], legacy_badges: list[str], src: VariantSpec) -> str | None:
    """Label for a listing whose only differences are its finish or detail the user's page leaves out.

    Returns None when anything else differs or is unconfirmed, including a colour nobody states."""
    notes: list[str] = []
    finish_stated = False
    for d in diffs:
        if d.name in _FINISH_ATTRS and d.source_value:
            if d.cand_value:
                finish_stated = True
                notes.append(f"{_label(d.name)}: {d.cand_value.title()} (you picked {d.source_value.title()})")
        elif d.name in _EXTRA_DETAIL_ATTRS and d.cand_value and not d.source_value:
            notes.append(_badge(d))
        else:
            return None
    if any(_NOT_A_FINISH_RE.search(b) for b in legacy_badges):
        return None
    finish_open = any(d.name in _FINISH_ATTRS and d.source_value for d in diffs)
    if finish_open and not finish_stated:
        # The title names an option the colour parser does not know ("Pistachio")
        if len(legacy_badges) != 1:
            return None
        picked = src.attrs["color"].raw if "color" in src.attrs else ""
        notes.insert(0, f"{legacy_badges[0]} (you picked {picked.title()})")
    elif legacy_badges and not finish_stated:
        return None
    return " · ".join(notes) or None


_VERSION_RE = re.compile(r"\b(20[12]\d|\d{1,2}(?:st|nd|rd|th)\s+gen)", re.I)
_TRANSFER_SPEED_RE = re.compile(r"\b(\d{2,5})\s*MB(?:/s|ps)\b", re.I)


def _title_doubts(source_payload: Any, cand_payload: Any) -> tuple[str | None, str | None]:
    """(difference, doubt) that only the two titles together show.

    Difference: both state a transfer speed and none agree (a 100MB/s and a 140MB/s card are different products).
    Doubt: one names a model year or generation the other does not, and the prices are over 25% apart."""
    a, b = (getattr(p, "title", "") or "" for p in (source_payload, cand_payload))
    mine, theirs = set(_TRANSFER_SPEED_RE.findall(a)), set(_TRANSFER_SPEED_RE.findall(b))
    if mine and theirs and not mine & theirs:
        return f"Speed: {max(theirs, key=int)}MB/s (you picked {max(mine, key=int)}MB/s)", None
    mine, theirs = ({v.lower() for v in _VERSION_RE.findall(t)} for t in (a, b))
    p, q = (float(getattr(x, "listed_price", None) or 0) for x in (source_payload, cand_payload))
    if mine != theirs and not mine & theirs and p > 0 and q > 0 and max(p, q) / min(p, q) > 1.25:
        return None, f"Version not confirmed: {', '.join(sorted(theirs or mine))} is named on one page only"
    return None, None


def _barcodes(src: VariantSpec, cand: VariantSpec, source_payload: Any, cand_payload: Any) -> tuple[bool, bool]:
    """(same, different). "Different" needs a barcode in both pages' structured product data."""
    def scanned(payload: Any) -> str | None:
        return normalize_gtin((getattr(payload, "variant_specs", None) or {}).get("page_barcode"))

    a, b = src.gtin or scanned(source_payload), cand.gtin or scanned(cand_payload)
    return bool(a and a == b), bool(src.gtin and cand.gtin and src.gtin != cand.gtin)


def _confirmed_line(a, b, same_code: bool) -> bool:
    """A brand may omit its line name in the heading of its own product page."""
    from app.matching.consumables import read_consumable

    left, right = (str(getattr(p, "title", "") or "").lower() for p in (a, b))
    if re.search(r"\b(?:standard|basic|lite|mini|max|ultra|plus|regular)\b", left + " " + right):
        return False
    first = read_consumable(left, getattr(a, "variant_specs", None))
    second = read_consumable(right, getattr(b, "variant_specs", None))
    if not first or first != second or first.unresolved or not first.total or not first.flavour:
        return False
    if same_code:
        return True
    for full, short, listing in ((left, right, b), (right, left, a)):
        host = (urlparse(str(getattr(listing, "url", ""))).hostname or "").removeprefix("www.")
        if host == "superyou.in" and re.search(r"\bsuperyou\s+pro\b", full):
            # Require the complete recipe name and selected flavour on both pages.
            pattern = r"\bfermented yeast protein\b"
            if (re.search(pattern, full) and
                    re.fullmatch(r"(?:superyou )?" + re.escape(first.flavour) + r" fermented yeast protein(?: powder)?(?: jar)?",
                                 " ".join(re.findall(r"[a-z]+", re.sub(r"\d[\d,.]*\s*(?:kgs?|kilograms?|gms?|grams?|g)\b", "", short))))):
                return True
    return False


def gate_live_candidate(
    source_payload: Any,
    cand_payload: Any,
    *,
    legacy_bucket: str,
    legacy_badges: list[str] | None = None,
) -> GateResult:
    """Return the final bucket for one store listing.

    Only an equal barcode can raise the legacy verdict, and only from "unverified": it confirms what a page leaves
    out, never a stated difference. A different barcode cannot win, but is not proof of another product
    (regional packs and revisions get their own), so it does not reject."""
    legacy_badges = list(legacy_badges or [])
    if legacy_bucket == "rejected":
        return GateResult("rejected", legacy_badges, ["legacy_rejected"])

    src = build_variant_spec(_as_payload(source_payload))
    cand = build_variant_spec(_as_payload(cand_payload))
    # Identity is the legacy matcher's job; compare attributes only.
    neutral = {"brand": None, "product_type": None, "core_model": "x"}
    same_barcode, other_barcode = _barcodes(src, cand, source_payload, cand_payload)
    mpns = [re.sub(r"[\s-]", "", str(s.mpn or "")).upper() for s in (src, cand)]
    brands = [re.sub(r"\W", "", str(getattr(p, "brand", "") or "")).lower() for p in (source_payload, cand_payload)]
    shared_maker = brands[0] == brands[1] and brands[0] not in ("", "unknown", "generic")
    comparable = shared_maker and all(re.fullmatch(r"(?=.*[A-Z])(?=.*\d)[A-Z0-9]{6,40}", m) for m in mpns)
    if comparable and mpns[0] != mpns[1]:
        return GateResult("variant_mismatch", ["Manufacturer product codes differ"], ["mpn_differs"])
    if comparable:
        legacy_badges = [badge for badge in legacy_badges if badge.casefold() != f"{cand.mpn} mpn".casefold()]
        if legacy_bucket == "variant_mismatch" and not legacy_badges and same_barcode:
            legacy_bucket = "exact_match"
        for spec in (src, cand):
            if "mpn" in spec.attrs:
                spec.attrs["mpn"] = spec.attrs["mpn"].model_copy(update={"norm": mpns[0]})
    line_verified = False
    if legacy_bucket == "variant_mismatch" and legacy_badges == ["Standard (Not Pro)"] and not other_barcode:
        if _confirmed_line(source_payload, cand_payload, same_barcode or comparable):
            line_verified = True
            legacy_bucket = "lesser_known_store" if urlparse(str(getattr(cand_payload, "url", ""))).hostname in ("superyou.in", "www.superyou.in") else "exact_match"
            legacy_badges = []
        else:
            legacy_bucket = "unverified"
            legacy_badges = ["Pro version unconfirmed"]
    if other_barcode:
        neutral["gtin"] = None
    src = src.model_copy(update=neutral)
    cand = cand.model_copy(update=neutral)
    cand = _assume_new_at_established_retailer(src, cand, cand_payload)
    if "condition" not in cand.attrs and any(m in (urlparse(getattr(cand_payload, "url", "") or "").hostname or "") for m in USED_GOODS_SELLERS):
        cand = cand.model_copy(update={"attrs": {**cand.attrs, "condition": Attr(
            name="condition", kind=AttrKind.ENUM, raw="used", norm="used",
            evidence=Evidence(source=Source.TITLE_PARSE, span="", confidence=0.9),
        )}})
    cand = _read_colour_named_like_source(src, cand, cand_payload)
    mine, theirs = src.attrs.get("color"), cand.attrs.get("color")
    if mine and theirs and same_colour(
            mine.raw, theirs.raw, _as_payload(source_payload).title or "", getattr(cand_payload, "title", "") or ""):
        cand = cand.model_copy(update={"attrs": {**cand.attrs, "color": mine.model_copy(update={"evidence": theirs.evidence})}})
    src, cand = _by_screen(src, _screen(_as_payload(source_payload)), cand, _screen(_as_payload(cand_payload)))
    src, cand = _by_shelf(src, cand, _as_payload(source_payload), cand_payload)
    dec = decide(src, cand)

    if dec.bucket.value == "rejected":
        return GateResult("rejected", legacy_badges, list(dec.reasons))

    mismatches = [d for d in dec.diffs if d.verdict == Verdict.MISMATCH]
    unknowns = [d for d in dec.diffs if d.verdict == Verdict.UNKNOWN and d.name not in _STORE_LOCAL_ATTRS]
    gtin_conflict = "gtin_collision_suspect" in dec.reasons
    reasons = list(dec.reasons)
    if same_barcode and not mismatches and not gtin_conflict and "pack_config_differs" not in dec.reasons:
        # A refurbished unit keeps the barcode of the new one, so condition still has to be stated
        unknowns = [d for d in unknowns if d.name in ("condition", "flavour", "contents", "unit_size", "pack_qty")]
        reasons.append("same_barcode")
        if legacy_bucket == "unverified" and not legacy_badges and not unknowns:
            legacy_bucket = "exact_match"

    if gtin_conflict:
        bucket = "unverified"
    elif mismatches or "pack_config_differs" in dec.reasons:
        bucket = "variant_mismatch"
    elif unknowns:
        bucket = "unverified"
    elif other_barcode:
        bucket = "unverified"
        reasons.append("gtin_differs")
    else:
        bucket = legacy_bucket

    if _BUCKET_RANK.get(legacy_bucket, 0) > _BUCKET_RANK.get(bucket, 0):
        bucket = legacy_bucket

    if line_verified and bucket in ("exact_match", "lesser_known_store"):
        reasons.append("confirmed_product_line")
    badges = list(legacy_badges)
    for d in mismatches + unknowns:
        b = _badge(d)
        if b not in badges:
            badges.append(b)
    if gtin_conflict and "Barcode conflicts with listed specs" not in badges:
        badges.append("Barcode conflicts with listed specs")
    if other_barcode and bucket == "unverified":
        badges.append("Barcode differs from your page")
    note = None
    difference, doubt = _title_doubts(source_payload, cand_payload)
    if difference:
        bucket = "variant_mismatch"
        badges.append(difference)
    elif doubt and not same_barcode and bucket in ("exact_match", "lesser_known_store"):
        bucket = "unverified"
        badges.append(doubt)
    if bucket in ("variant_mismatch", "unverified") and not (gtin_conflict or difference or doubt or other_barcode) and "pack_config_differs" not in dec.reasons:
        note = _variant_note(mismatches + unknowns, legacy_badges, src)
    return GateResult(bucket, badges, reasons, note)


def _size_as_quantity(spec: VariantSpec) -> VariantSpec:
    """A page that lets you pick "30 ml" calls it a size; everywhere else it is the quantity."""
    size = spec.attrs.get("size")
    stated = re.match(r"\s*\d+(?:\.\d+)?\s*[a-z]+", size.raw or "", re.I) if size and QUANTITY_SIZE_RE.fullmatch(size.raw or "") else None
    quantity = _build_typed_attr("unit_size", stated.group(0), size.evidence.source) if stated else None
    if quantity is None or quantity.num is None:
        return spec
    attrs = {k: a for k, a in spec.attrs.items() if k != "size"}
    attrs.setdefault("unit_size", quantity)
    return spec.model_copy(update={"attrs": attrs})


def _by_shelf(src: VariantSpec, cand: VariantSpec, source_payload: Any, cand_payload: Any) -> tuple[VariantSpec, VariantSpec]:
    """Food and cosmetics: nobody sells them used, and "Large" describes the pieces, not a garment."""
    shelf = (source_payload.variant_specs or {}).get("shelf")
    src, cand = _size_as_quantity(src), _size_as_quantity(cand)
    if shelf not in ("grocery", "beauty"):
        return src, cand
    drop = {"condition"} - set(cand.attrs)
    if shelf == "beauty" and "color" not in src.attrs:
        cand = cand.model_copy(update={"attrs": {k: a for k, a in cand.attrs.items() if k != "color"}})
    if shelf == "grocery":  # "Tata Tea Gold" and "Black Tea" name no colour
        drop.add("color")
        cand = cand.model_copy(update={"attrs": {k: a for k, a in cand.attrs.items() if k != "color"}})
    title = (getattr(cand_payload, "title", "") or "").lower()
    if (s := src.attrs.get("size")) and re.search(rf"\b{re.escape((s.raw or '').lower())}\b", title):
        drop.add("size")
    src = src.model_copy(update={"attrs": {k: a for k, a in src.attrs.items() if k not in drop}})
    if "pack_qty" not in src.attrs and (p := cand.attrs.get("pack_qty")) and p.norm == "1":
        cand = cand.model_copy(update={"attrs": {k: a for k, a in cand.attrs.items() if k != "pack_qty"}})
    return src, cand


def _by_screen(src: VariantSpec, mine: float | None, cand: VariantSpec, theirs: float | None) -> tuple[VariantSpec, VariantSpec]:
    """A television's "size" is its screen, and its one finish is rarely named: compare screens, not those words."""
    if not mine or not isinstance(src, VariantSpec):
        return src, cand
    if mine < BIG_SCREEN_INCHES and theirs:
        # A laptop's display diagonal can be listed in mm on one page and inches on another.
        if abs(mine - theirs) <= 0.05:
            theirs = mine
        def diagonal(spec, value):
            attrs = dict(spec.attrs)
            if (size := attrs.get("size")) and re.fullmatch(r'\s*\d+(?:\.\d+)?\s*(?:mm|cm|inches|inch|")', size.raw or "", re.I):
                attrs.pop("size")
            attrs["screen_size"] = Attr(name="screen_size", kind=AttrKind.ENUM, raw=f"{value:g} inch",
                                        norm=f"{value:g} inch", evidence=Evidence(source=Source.TITLE_PARSE, span="", confidence=0.9))
            return spec.model_copy(update={"attrs": attrs})
        return diagonal(src, mine), diagonal(cand, theirs)
    drop = {"size"} if (s := src.attrs.get("size")) and _INCHES_RE.fullmatch(s.raw or "") else set()
    if mine >= BIG_SCREEN_INCHES:  # memory follows from a television's model number
        drop |= {"color", "ram", "storage"} - set(cand.attrs)
    out = []
    for spec, inches in ((src, mine), (cand, theirs)):
        attrs = {k: a for k, a in spec.attrs.items() if k not in drop and k != "screen_size"}
        if inches and mine >= BIG_SCREEN_INCHES:
            attrs["screen_size"] = Attr(name="screen_size", kind=AttrKind.ENUM, raw=f"{inches:g} inch", norm=f"{round(inches)} inch",
                                        evidence=Evidence(source=Source.TITLE_PARSE, span="", confidence=0.9))
        out.append(spec.model_copy(update={"attrs": attrs}))
    return out[0], out[1]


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
    hit = ClientPayload(retailer="", url=url, title=title)
    cand = build_variant_spec(hit).model_copy(update=neutral)
    src, cand = _by_screen(src, _screen(source_payload), cand, _screen(hit))
    src, cand = _by_shelf(src, cand, source_payload, hit)
    dec = decide(src, cand)
    if "pack_config_differs" in dec.reasons or any(d.verdict == Verdict.MISMATCH for d in dec.diffs):
        return -1
    unknown = {d.name for d in dec.diffs if d.verdict == Verdict.UNKNOWN}
    return sum(1 for name in src.attrs if name not in unknown)
