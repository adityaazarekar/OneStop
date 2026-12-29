"""Task 3: NormalizedListing schema, attribute-by-attribute variant comparison,
exact difference chips, title-vs-spec conflict detection, and grey-market import risk detection.
"""
from __future__ import annotations

import re
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, Field

from app.matching.model_codes import colour_is_only_a_name, relation, same_line_and_number, size_first_codes, without_named_colours
from app.matching.contracts import Verdict
from app.matching.consumables import base_name, read_consumable
from app.matching.spec_builder import build_variant_spec, is_memory_text
from app.schemas.extraction import ClientPayload, CompetitorQuote
from app.services.product_identity import extract_model_codes, model_codes_match, sibling_model_tier
from app.services.product_matcher import extract_clean_brand, extract_variant_specs_from_title

SellerType = Literal["official", "authorised", "marketplace_third_party", "grey_import"]
ComparisonVerdict = Literal["EXACT", "CLOSE"]

_GREY_IMPORT_PHRASES_RE = re.compile(
    r"\b(?:international\s+(?:model|version|variant|unit|edition)|global\s+(?:version|rom|variant|model)|"
    r"factory\s+unlocked|grey\s+import|imported\s+unit|us\s+variant|uae\s+variant|dubai\s+variant|"
    r"japan\s+variant|hk\s+variant|hong\s+kong\s+variant|no\s+india\s+warranty|seller\s+warranty\s+only|"
    r"parallel\s+import)\b",
    re.I,
)
_CROSS_BORDER_DOMAINS = (
    "swiftronicsinc.com",
    "desertcart.in",
    "ubuy.co.in",
)
_OFFICIAL_BRAND_DOMAINS = (
    "oneplus.in",
    "apple.com",
    "samsung.com",
    "lg.com",
    "sony.co.in",
    "shopatsc.com",
    "mi.com",
    "realme.com",
    "boat-lifestyle.com",
    "dyson.in",
    "lenovo.com",
    "hp.com",
    "dell.com",
    "nike.com",
    "adidas.co.in",
)
_AUTHORISED_RETAIL_DOMAINS = (
    "croma.com",
    "reliancedigital.in",
    "vijaysales.com",
    "tatacliq.com",
    "jiomart.com",
    "poorvika.com",
    "sangeetha.com",
    "sangeethamobiles.com",
    "paiinternational.in",
    "myntra.com",
    "ajio.com",
    "nykaa.com",
)
_AUTHORISED_MARKETPLACE_SELLERS = (
    "darshita etel",
    "appario",
    "clicktech",
    "cocoblu",
    "retailnet",
    "supercomnet",
    "vision star",
    "truecom",
    "omnitech",
    "indiflashmart",
)
_COLOR_TOKEN_RE = re.compile(
    r"\b((?:black|white|green|blue|pink|red|silver|gold|grey|gray|purple|violet|titanium|"
    r"midnight|starlight|yellow|orange|brown|beige|cream|mint|coral|teal|cyan|navy|graphite|"
    r"obsidian|hazel|porcelain|peony|ultramarine|desert|natural|arctic|nebula|emerald)"
    r"(?:\s+(?:silk|velvet|satin|eclipse|dawn|ocean|mist|frost|shadow|titanium|black|grey|gray|blue|green|gold))?)\b",
    re.I,
)


class NormalizedListing(BaseModel):
    brand: str
    model: str
    series: str | None = None
    ram: str | None = None
    storage: str | None = None
    colour: str | None = None
    size: str | None = None
    condition: str = "new"
    seller: str | None = None
    seller_type: SellerType = "marketplace_third_party"
    warranty: str | None = None
    price: float | None = None
    mrp: float | None = None
    stock_status: Literal["in_stock", "out_of_stock"] = "in_stock"
    delivery_estimate: str = "Delivery date not confirmed"
    pincode_confirmed: bool = False
    url: str
    is_grey_import: bool = False
    grey_import_reason: str | None = None
    title_spec_conflict: bool = False
    conflict_detail: str | None = None


class VariantComparisonResult(BaseModel):
    verdict: ComparisonVerdict
    diff_chips: list[str] = Field(default_factory=list)
    closeness_penalty: int = 0
    normalized: NormalizedListing


def _fmt_gb(gb: int | float | None) -> str | None:
    if gb is None:
        return None
    val = int(round(float(gb)))
    if val <= 0:
        return None
    if val >= 1024 and val % 1024 == 0:
        return f"{val // 1024}TB"
    return f"{val}GB"


def title_names_colour(title: str, colour: str) -> bool:
    """A colour of two or more words ("Astral Trail") counts anywhere in a title. One word must stand alone
    between separators, because "Black" is also part of "Black Titanium"."""
    words = colour.split()
    return len(words) > 1 and re.search(r"\b" + r"\s+".join(map(re.escape, words)) + r"\b", title, re.I) is not None


def same_colour(mine: str | None, theirs: str | None, my_title: str = "", their_title: str = "") -> bool:
    """"Moody Grey" is "Moody Gray-Slate Sky-Black-Silver" said shorter: makers name the main colour first.
    "Jet Black" is "Black" when the shopper's own title says Jet Black."""
    def words(t: str) -> list[str]:
        return re.findall(r"[a-z]+", (t or "").lower().replace("grey", "gray"))
    def main(t: str) -> list[str]:
        return words(re.split(r"[-/,&+]|\band\b", t or "")[0])
    a, b = main(mine or ""), main(theirs or "")
    if not a or not b:
        return False
    def named(colour: list[str], title: str) -> bool:
        return f" {' '.join(colour)} " in f" {' '.join(words(title))} "
    return a == b or (set(a) < set(b) and named(b, my_title)) or (len(a) > 1 and named(a, their_title))


def _extract_marketing_colour(title: str, specs: dict[str, Any] | None = None) -> str | None:
    s = specs or {}
    sel = s.get("selected_attrs") or {}
    if isinstance(sel.get("color"), dict) and sel["color"].get("value"):
        return str(sel["color"]["value"]).strip().title()
    if s.get("color") and not colour_is_only_a_name(title, str(s["color"])):
        return str(s["color"]).strip().title()
    title = without_named_colours(title)

    # Check structured comma/pipe/parenthesis segments first (e.g. "Green Silk", "Black Velvet", "Pink Satin")
    segments = [seg.strip() for seg in re.split(r"[,|()\[\]]|\s+[-–—]\s+", title or "") if seg.strip()]
    for seg in reversed(segments):
        words = seg.split()
        if 1 <= len(words) <= 3 and not re.search(r"\d", seg):
            m = _COLOR_TOKEN_RE.search(seg)
            if m and len(seg) <= 26:
                return seg.strip().title()

    m2 = _COLOR_TOKEN_RE.search(title or "")
    return m2.group(1).strip().title() if m2 else None


def _extract_core_model_and_series(title: str, brand: str) -> tuple[str, str | None]:
    if read_consumable(title):
        title = base_name(title)
    head = re.split(r"\s*[|(\[,]\s*|\s+[-–—]\s+", (title or "").strip())[0].strip()
    if brand:
        head_no_brand = re.sub(rf"^\s*{re.escape(brand)}\s*", "", head, flags=re.I).strip()
    else:
        head_no_brand = head
    # Strip trailing 5G / RAM / storage / mobile phone tokens
    head_no_brand = re.sub(r"\b(?:\d+\s*(?:GB|TB)(?:\s*(?:RAM|ROM|Storage|SSD))?|5G|4G|Mobile\s+Phone|Smartphone|Online)\b.*$", "", head_no_brand, flags=re.I).strip()
    clean_head = re.sub(r"^Buy\s+", "", head_no_brand, flags=re.I).strip()
    model = f"{brand} {clean_head}".strip() if (brand and clean_head) else (head[:60] or (title or "")[:60])
    series_m = re.search(r"\b([A-Za-z]+\s*\d+|\d+)", clean_head)
    series = f"{brand} {series_m.group(1).strip()}".strip() if (brand and series_m) else None
    return model, series


def classify_seller_type(url: str, seller_name: str | None, brand: str, is_grey_import: bool) -> SellerType:
    if is_grey_import:
        return "grey_import"
    host = (urlparse(url or "").hostname or "").lower().removeprefix("www.")
    b_slug = re.sub(r"[^a-z0-9]", "", (brand or "").lower())
    if any(host == d or host.endswith("." + d) for d in _OFFICIAL_BRAND_DOMAINS) or (
        b_slug and len(b_slug) >= 3 and (host.startswith(f"{b_slug}.") or f".{b_slug}." in host)
    ):
        return "official"
    if any(host == d or host.endswith("." + d) for d in _AUTHORISED_RETAIL_DOMAINS):
        return "authorised"
    s_low = (seller_name or "").strip().lower()
    if s_low and any(auth in s_low for auth in _AUTHORISED_MARKETPLACE_SELLERS):
        return "authorised"
    return "marketplace_third_party"


def detect_grey_import(title: str, url: str, warranty: str | None = None) -> tuple[bool, str | None]:
    host = (urlparse(url or "").hostname or "").lower().removeprefix("www.")
    haystack = f"{title or ''} {warranty or ''}"
    is_phone = bool(re.search(r"\b(?:5g|phone|mobile|smartphone|dual\s+sim|ram|gb|tb|cph\d+|iphone|galaxy|oneplus|pixel)\b", haystack, re.I))
    tail = "check India warranty & 5G bands" if is_phone else "check India warranty & import duties"
    m = _GREY_IMPORT_PHRASES_RE.search(haystack)
    if m:
        phrase = m.group(0).strip()
        return True, f"Imported version ({phrase}): {tail}"
    if any(host == d or host.endswith("." + d) for d in _CROSS_BORDER_DOMAINS):
        return True, f"Sold from abroad: {tail}"
    return False, None


def detect_title_spec_conflict(title: str, url: str, specs: dict[str, Any] | None = None) -> tuple[bool, str | None]:
    """Detect contradictions between page title and URL slug / extracted structured spec (e.g. Digihaat 16GB/512GB title vs 12gb-256gb slug)."""
    t_specs = extract_variant_specs_from_title(title or "")
    slug_text = re.sub(r"[/_.\-]+", " ", urlparse(url or "").path)
    u_specs = extract_variant_specs_from_title(slug_text)
    p_specs = specs or {}

    conflicts: list[str] = []
    # Check title vs URL slug
    if t_specs.get("storage_gb") and u_specs.get("storage_gb") and t_specs["storage_gb"] != u_specs["storage_gb"]:
        conflicts.append(f"title says {_fmt_gb(t_specs['storage_gb'])} vs URL {_fmt_gb(u_specs['storage_gb'])}")
    if t_specs.get("ram_gb") and u_specs.get("ram_gb") and t_specs["ram_gb"] != u_specs["ram_gb"]:
        conflicts.append(f"title says {t_specs['ram_gb']}GB RAM vs URL {u_specs['ram_gb']}GB RAM")

    # Check title vs structured DOM/JSON spec (only when structured spec came from explicit selection, not title_parse)
    sel = p_specs.get("selected_attrs") or {}
    if isinstance(sel.get("storage"), dict) and sel["storage"].get("source") in ("dom_selected", "hydration", "jsonld"):
        s_dom = extract_variant_specs_from_title(str(sel["storage"].get("value") or "")).get("storage_gb")
        if t_specs.get("storage_gb") and s_dom and t_specs["storage_gb"] != s_dom:
            conflicts.append(f"title says {_fmt_gb(t_specs['storage_gb'])} vs selected spec {_fmt_gb(s_dom)}")

    if conflicts:
        return True, f"Conflicting details, check on the store ({'; '.join(conflicts)})"
    return False, None


def normalize_listing(payload: ClientPayload) -> NormalizedListing:
    specs = dict(payload.variant_specs or {})
    t_specs = extract_variant_specs_from_title(payload.title or "")
    for k, v in t_specs.items():
        specs.setdefault(k, v)

    brand = extract_clean_brand(payload.brand, payload.title or "", domain=payload.url)
    model, series = _extract_core_model_and_series(payload.title or "", brand)
    vspec = build_variant_spec(payload)

    ram = _fmt_gb(specs.get("ram_gb"))
    if not ram and "ram" in vspec.attrs and vspec.attrs["ram"].num:
        ram = _fmt_gb(float(vspec.attrs["ram"].num))

    storage = _fmt_gb(specs.get("storage_gb"))
    if not storage and "storage" in vspec.attrs and vspec.attrs["storage"].num:
        storage = _fmt_gb(float(vspec.attrs["storage"].num))

    colour = _extract_marketing_colour(payload.title or "", specs)
    size = str(specs.get("size")).strip() if specs.get("size") and not is_memory_text(specs["size"]) else (
        vspec.attrs["size"].raw if "size" in vspec.attrs and vspec.attrs["size"].raw else None
    )
    cond = (
        vspec.attrs["condition"].norm
        if ("condition" in vspec.attrs and vspec.attrs["condition"].norm)
        else str(specs.get("condition") or "new").lower()
    )
    warranty = str(specs.get("warranty") or "").strip() or None
    if not warranty and payload.sellers and payload.sellers[0].warranty_notes:
        warranty = payload.sellers[0].warranty_notes

    is_grey, grey_reason = detect_grey_import(payload.title or "", payload.url, warranty)
    has_conflict, conflict_detail = detect_title_spec_conflict(payload.title or "", payload.url, specs)
    seller_type = classify_seller_type(payload.url, payload.seller_name, brand, is_grey)

    deliv = (payload.delivery_estimate or "").strip()
    if not payload.in_stock:
        deliv_out = "Out of stock"
        pin_ok = False
    elif deliv:
        deliv_out = deliv
        pin_ok = bool(payload.pincode)
    elif payload.pincode:
        deliv_out = f"Delivery date not confirmed for {payload.pincode}"
        pin_ok = False
    else:
        deliv_out = "Delivery not stated"
        pin_ok = False

    return NormalizedListing(
        brand=brand,
        model=model,
        series=series,
        ram=ram,
        storage=storage,
        colour=colour,
        size=size,
        condition=cond,
        seller=payload.seller_name,
        seller_type=seller_type,
        warranty=warranty,
        price=payload.listed_price,
        mrp=payload.mrp,
        stock_status="in_stock" if payload.in_stock else "out_of_stock",
        delivery_estimate=deliv_out,
        pincode_confirmed=pin_ok,
        url=payload.url,
        is_grey_import=is_grey,
        grey_import_reason=grey_reason,
        title_spec_conflict=has_conflict,
        conflict_detail=conflict_detail,
    )


def _same_factory_code(a: str | None, b: str | None) -> bool:
    """Both titles carry the same long manufacturer code ("US-Q19FWZE"), whatever words stand around it."""
    codes = [{c for c in extract_model_codes(re.sub(r"[/_.\-()\[\]]", " ", t or "")) if len(c) >= 6} for t in (a, b)]
    return bool(codes[0] and codes[1]) and model_codes_match(*codes)


BIG_SCREEN_INCHES = 24
QUANTITY_SIZE_RE = re.compile(r"\s*\d+(?:\.\d+)?\s*(?:kg|g|gm|gms|grams?|ml|l|ltr|litres?)\b.*", re.I)
_INCHES_RE = re.compile(r"\s*(\d+(?:\.\d+)?)\s*(?:inch(?:es)?|\"|”)\s*", re.I)


def _screen(payload: ClientPayload) -> float | None:
    specs = payload.variant_specs or {}
    value = specs.get("screen_size_inches") or extract_variant_specs_from_title(payload.title or "").get("screen_size_inches")
    if not value and (m := _INCHES_RE.fullmatch(str(specs.get("size") or ""))):
        value = m.group(1)
    if not value:  # "139 cm (55) ... 55NU870BPLA": the number starts with the size
        sizes = {int(re.match(r"\d+", c).group()) for c in size_first_codes(payload.title or "")}
        value = next((s for s in sizes if BIG_SCREEN_INCHES <= s <= 116), None)
    return float(value) if value else None


def _stated_codes(payload: ClientPayload) -> set[str]:
    """Model numbers in the title, or else in the page's specification table."""
    title = re.sub(r"[/_.()\[\]]", " ", payload.title or "")
    return extract_model_codes(title) or extract_model_codes(re.sub(r"[/_.()]", " ", str((payload.variant_specs or {}).get("page_model") or "")))


def compare_normalized_listings(source_payload: ClientPayload, cand_payload: ClientPayload) -> VariantComparisonResult:
    """Compare candidate against user's exact selection attribute by attribute with crisp human difference chips."""
    src = normalize_listing(source_payload)
    cand = normalize_listing(cand_payload)

    chips: list[str] = []
    penalty = 0
    by_code = relation(_stated_codes(source_payload), _stated_codes(cand_payload))
    if by_code == "different" and same_line_and_number(source_payload.title, cand_payload.title):
        by_code = None

    s_screen, c_screen = _screen(source_payload), _screen(cand_payload)
    if s_screen and s_screen >= BIG_SCREEN_INCHES and by_code in ("same", "twin"):
        src.ram, src.storage = (src.ram if cand.ram else None), (src.storage if cand.storage else None)  # part of the model

    # 1. Model / sub-model check (e.g. "OnePlus 13" vs "OnePlus 13s")
    s_mod_norm = re.sub(r"[^a-z0-9]+", " ", src.model.lower()).strip()
    c_mod_norm = re.sub(r"[^a-z0-9]+", " ", cand.model.lower()).strip()
    # Model numbers settle it when both sides state one, in the title or in the specification table
    if by_code == "different":
        chips.append(f"Different model: {(cand_payload.variant_specs or {}).get('page_model') or cand.model}")
        penalty += 40
    elif by_code is None and s_mod_norm and c_mod_norm and s_mod_norm != c_mod_norm:
        # Ignore screen-size / core-count tokens so "MacBook Air M4 13.6 inch" vs "13-inch MacBook Air M4 10-core" aren't flagged as different models
        def _model_id_toks(s: str) -> set[str]:
            stripped = re.sub(r"\b\d+(?:\.\d+)?\s*(?:inch(?:es)?|in|core|cms?|ton|star|hz|w|watts?|kg|g|ml|l)\b", " ", s, flags=re.I)
            return {t for t in re.sub(r"[^a-z0-9]+", " ", stripped.lower()).split() if any(ch.isdigit() for ch in t) and t not in ("5g", "4g", "4k", "8k")}

        s_toks = _model_id_toks(src.model)
        c_toks = _model_id_toks(cand.model)
        if s_toks and c_toks and s_toks != c_toks and not _same_factory_code(source_payload.title, cand_payload.title):
            chips.append(f"Different model: {cand.model}")
            penalty += 40

    tier = sibling_model_tier(source_payload.title or "", cand_payload.title or "")
    if tier and not chips:
        chips.append(f"Different model: {cand.model or tier}")
        penalty += 40

    # 2. Conflict check (title vs URL/spec disagreement)
    if cand.title_spec_conflict and cand.conflict_detail:
        chips.append(cand.conflict_detail)
        penalty += 30

    # 3. Attribute-by-attribute diffs + grouped unconfirmed attributes
    unconfirmed_attrs: list[str] = []

    if src.ram:
        if cand.ram and cand.ram.upper() != src.ram.upper():
            chips.append(f"{cand.ram} RAM instead of {src.ram}")
            penalty += 15
        elif not cand.ram:
            unconfirmed_attrs.append("RAM")
            penalty += 8

    if src.storage:
        if cand.storage and cand.storage.upper() != src.storage.upper():
            chips.append(f"{cand.storage} storage instead of {src.storage}")
            penalty += 18
        elif not cand.storage:
            unconfirmed_attrs.append("storage")
            penalty += 10

    shelf = (source_payload.variant_specs or {}).get("shelf")
    if shelf == "grocery":
        src.colour = None  # "Tata Tea Gold" and "Black Tea" name no colour
    if src.size and QUANTITY_SIZE_RE.fullmatch(src.size):
        src.size = None  # compared as a quantity in the live gate
    if src.colour and not cand.colour and s_screen and s_screen >= BIG_SCREEN_INCHES:
        src.colour = None  # a television comes in one finish, so few stores name it
    if src.colour and not cand.colour and title_names_colour(cand_payload.title or "", src.colour):
        cand.colour = src.colour
    if src.colour:
        if cand.colour:
            s_c = re.split(r"[-/,&+]", src.colour.lower())[0].strip()  # the main colour of "Moody Gray-Slate Sky-Black"
            c_c = re.split(r"[-/,&+]", cand.colour.lower())[0].strip()
            if not (s_c in c_c or c_c in s_c or same_colour(src.colour, cand.colour, source_payload.title or "", cand_payload.title or "")):
                chips.append(f"{cand.colour} instead of {src.colour}")
                penalty += 8
        else:
            unconfirmed_attrs.append("colour")
            penalty += 6

    if s_screen and (not src.size or _INCHES_RE.fullmatch(src.size)):
        if c_screen and abs(c_screen - s_screen) > 1:
            chips.append(f"{c_screen:g} inch instead of {s_screen:g} inch")
            penalty += 40
        elif not c_screen and s_screen >= BIG_SCREEN_INCHES:
            unconfirmed_attrs.append("size")
            penalty += 8
    elif src.size and not (shelf in ("grocery", "beauty")
                           and re.search(rf"\b{re.escape(src.size)}\b", cand_payload.title or "", re.I)):
        if cand.size and cand.size.lower() != src.size.lower():
            chips.append(f"Size {cand.size} instead of {src.size}")
            penalty += 15
        elif not cand.size:
            unconfirmed_attrs.append("size")
            penalty += 8

    if src.condition and cand.condition and src.condition != cand.condition:
        chips.append(f"{cand.condition.replace('_', ' ').title()} instead of {src.condition.replace('_', ' ').title()}")
        penalty += 35

    if unconfirmed_attrs:
        if len(unconfirmed_attrs) == 1:
            chips.append(f"{_sentence(unconfirmed_attrs[0])} not confirmed on this page")
        elif len(unconfirmed_attrs) == 2:
            chips.append(f"{_sentence(unconfirmed_attrs[0])} and {unconfirmed_attrs[1]} not confirmed on this page")
        else:
            joined = ", ".join(unconfirmed_attrs[:-1]) + f" and {unconfirmed_attrs[-1]}"
            chips.append(f"{_sentence(joined)} not confirmed on this page")

    # 4. Grey-market / international model risk flag
    if cand.is_grey_import and cand.grey_import_reason:
        chips.append(cand.grey_import_reason)
        penalty += 25

    verdict: ComparisonVerdict = "EXACT" if (not chips and not bool((cand_payload.variant_specs or {}).get("price_unconfirmed"))) else "CLOSE"
    return VariantComparisonResult(
        verdict=verdict,
        diff_chips=chips,
        closeness_penalty=penalty,
        normalized=cand,
    )


def _sentence(attrs: str) -> str:
    text = re.sub(r"\bram\b", "RAM", attrs)
    return text[:1].upper() + text[1:]


def enrich_candidate_quote_comparison(
    source_payload: ClientPayload,
    cand_payload: ClientPayload,
    quote: CompetitorQuote,
) -> CompetitorQuote:
    """Apply Task 3 comparison rules, crisp human difference chips, conflict detection, and grey-import downgrades."""
    comp = compare_normalized_listings(source_payload, cand_payload)
    norm = comp.normalized

    bucket = quote.store_bucket
    # Never allow title-vs-spec conflicts or grey-market international models to stay `exact_match`
    if norm.title_spec_conflict or norm.is_grey_import:
        if bucket in ("exact_match", "lesser_known_store"):
            bucket = "variant_mismatch"

    # Prefer Task 3 crisp human-readable chips ("12GB RAM instead of 16GB"), keeping any unique comparator badges (e.g. pack/GTIN)
    merged_chips: list[str] = list(comp.diff_chips)
    differs = any(" instead of " in c or c.startswith("Different model") for c in merged_chips)
    for b in quote.variant_diff_badges:
        b_low = b.lower()
        if b_low.startswith("pack of ") and any(c.startswith("Pack:") for c in quote.variant_diff_badges):
            continue
        if b_low.endswith(" flavour") and any(c.startswith("Flavour:") for c in quote.variant_diff_badges):
            continue
        if b.startswith(("Flavour", "Combo contents", "Quantity:", "Pack:")):
            if b not in merged_chips:
                merged_chips.insert(0, b)
            continue
        if b_low.endswith(" dimension cm"):  # the screen comparison above already covers it
            continue
        if b_low.endswith(" model") and any(c.startswith("Different model") for c in merged_chips):
            continue
        # Once we know it is something else, extra detail and repeated condition notes are noise
        if differs and (b.endswith("(not stated on your page)") or re.fullmatch(r"\d+g", b_low) or (b.endswith("not new") and " instead of New" in " ".join(merged_chips))):
            continue
        if b.startswith("Model: "):  # a near twin: the two model numbers are the most useful thing to say
            merged_chips.insert(0, b)
            continue
        # Skip verbose legacy duplicate badges already covered by crisp Task 3 chips
        if any(k in b_low for k in ("you picked", "ram", "storage", "colour", "color", "size", "condition")) and comp.diff_chips:
            continue
        if not any(b_low in c.lower() for c in merged_chips) and b_low.removesuffix(" model") not in " ".join(merged_chips).lower().split():
            merged_chips.append(b)

    return quote.model_copy(
        update={
            "store_bucket": bucket,
            "variant_diff_badges": merged_chips,
            "seller_type": norm.seller_type,
            "is_grey_import": norm.is_grey_import,
            "grey_import_reason": norm.grey_import_reason,
            "title_spec_conflict": norm.title_spec_conflict,
            "delivery_estimate": norm.delivery_estimate,
            "eta_label": norm.delivery_estimate,
            "pincode_confirmed": norm.pincode_confirmed or bool(
                cand_payload.in_stock and (cand_payload.variant_specs or {}).get("pincode_checked")),
        }
    )
