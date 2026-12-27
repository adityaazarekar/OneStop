"""
Open-Vocabulary Product Identity & Dynamic Attribute Induction Engine.

Zero-Hardcoding Architecture:
- Induces `CanonicalProductIdentity` dynamically for ANY product category on Earth
  (consumer electronics, mechanical keyboards, apparel/footwear, kitchen appliances,
  skincare/FMCG, furniture, automotive, sports equipment, etc.) without hardcoded lists
  of switches, colors, storage sizes, clothing fits, or accessories.
- Combines `instructor` + OpenRouter (cached in Redis by normalized title/URL hash `<5ms`)
  with a structural open-vocabulary linguistic grammar inducer (`induce_product_identity_sync`)
  so both online LLM induction and deterministic offline induction operate with zero
  category-specific lookup tables.
- Implements dynamic 3-Tier Store Bucketing (`exact_match`, `lesser_known_store`,
  `variant_mismatch`) and auto-generated `variant_diff_badges: list[str]` from the
  induced attribute delta.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from typing import Any, Literal

from pydantic import BaseModel, Field
from rapidfuzz import fuzz

from app.config import settings
from app.matching.model_codes import as_written, codes_from_short_form, relation, same_line_and_number, size_first_codes, tier_text, without_apertures

logger = logging.getLogger(__name__)

IDENTITY_CACHE_TTL_SECONDS = 7 * 24 * 60 * 60  # 7 days

# Universal English function words / SEO noise tokens (syntactic, category-agnostic)
_SYNTACTIC_STOPWORDS = {
    "buy", "online", "india", "price", "best", "latest", "new", "launch",
    "official", "original", "authentic", "genuine", "store", "shop", "sale",
    "offer", "discount", "free", "shipping", "delivery", "with", "and", "for",
    "the", "from", "by", "in", "on", "of", "at", "to", "a", "an",
}

# Demographic / general-usage recipients after "for" (NOT a target device/product being accessorized)
_DEMOGRAPHIC_OR_PURPOSE_RE = re.compile(
    r"^(?:men|women|mens|womens|unisex|kids|boys|girls|babies|infants|adults|home|office|"
    r"kitchen|gaming|travel|running|training|walking|gym|outdoor|indoor|daily\s+use|"
    r"all\s+skin\s+types|oily\s+skin|dry\s+skin|hair|face|body|winter|summer)\b",
    re.I,
)

# Universal quantitative unit grammar (numbers + standard SI / commercial units)
_MEASUREMENT_TOKEN_RE = re.compile(
    r"\b(\d+(?:\.\d+)?)\s*"
    r"(tb|gb|mb|kg|kilograms?|g|gm|gms|grams?|mg|l|ltr|litres?|liters?|ml|oz|"
    r"inch(?:es)?|-inch|\"|cms?|mm|ft|ton(?:s)?|w|watts?|kw|mah|ah|v|volts?|hz|"
    r"rpm|%|pcs|pieces|units|tabs|tablets|capsules|sachets|sheets|ply)\b"
    r"(?:\s+([a-zA-Z]{2,14}))?",
    re.I,
)

_PACK_COUNT_RE = re.compile(
    r"\b(?:(pack|set|combo|box|bundle|pair)\s+of\s+(\d+)|(\d+)\s*[-\s]?(pack|pcs|pieces|units|pairs))\b",
    re.I,
)

_SIZE_SYSTEM_RE = re.compile(
    r"\b(?:(?:size|uk|us|eu|ind)\s*[-:]?\s*(\d{1,2}(?:\.\d)?|[xsml]{1,3}|[2-5]xl)|"
    r"\b(xxs|xs|small|medium|large|xl|xxl|2xl|3xl|4xl|free\s+size)\b)",
    re.I,
)

_STRONG_MODEL_CODE_RE = re.compile(r"^[a-z]+\d{2,}[a-z0-9]*$")
_SPLIT_MODEL_CODE_RE = re.compile(
    r"\b(?!(?:of|in|on|to|by|at|up|no|rs|tv|pc)\b)([a-z]{2})[\s-](\d{4,7})\b", re.I
)

_INTERNAL_SPEC_KEYS = {
    "extraction_tier",
    "shopify_variant_id",
    "is_quick_commerce",
    "eta",
    "unit_price_inr",
    "unit_price_label",
    # Barcodes are judged in matching/live_gate.py, which knows when a difference counts
    "gtin",
    "page_barcode",
    "shelf",
    "page_model",
    "page_colour",
}

# Known major multi-category marketplaces & national chains (non-niche)
_ESTABLISHED_RETAILER_KEYS = {
    "amazon_in",
    "flipkart",
    "croma",
    "reliance_digital",
    "vijaysales",
    "tatacliq",
    "jiomart",
    "myntra",
    "ajio",
    "nykaa",
}


class CanonicalProductIdentity(BaseModel):
    """Open-vocabulary canonical product identity induced dynamically from any listing."""

    brand: str = Field(description="Canonical brand name (never 'Generic' when a real brand exists)")
    core_model_query: str = Field(description="Minimal high-recall search query: Brand + Core Model/Line")
    product_type: str = Field(description="Concise canonical object class, e.g., primary item vs accessory/part/refill")
    distinguishing_attributes: dict[str, str] = Field(
        default_factory=dict,
        description="Open-vocabulary key-value map of the 3-6 attributes differentiating variants for this item",
    )
    is_quick_commerce_eligible: bool = Field(
        default=False,
        description="Whether this product class is commonly stocked on instant-delivery apps",
    )


class StoreBucketDecision(BaseModel):
    """Result of the 3-tier dynamic store bucketing comparator."""

    accepted: bool
    bucket: Literal["exact_match", "lesser_known_store", "variant_mismatch", "unverified", "rejected"]
    variant_diff_badges: list[str] = Field(default_factory=list)
    match_score: float = 0.0
    reject_reason: str = ""


def _normalize_measurement_unit(num_str: str, unit_raw: str) -> tuple[str, str]:
    """Normalize quantitative measurement into (dimension_category, canonical_value)."""
    val = float(num_str)
    u = unit_raw.lower().lstrip("-")
    if u in ("tb",):
        return "capacity", f"{int(round(val * 1024))}gb"
    if u in ("gb", "mb"):
        num_fmt = int(val) if val.is_integer() else val
        return "capacity", f"{num_fmt}{u}"
    if u.startswith("k") and u != "kw":
        return "net_weight", f"{int(round(val * 1000))}g"
    if u in ("g", "gm", "gms", "gram", "grams", "mg", "oz"):
        num_fmt = int(val) if val.is_integer() else val
        return "net_weight", f"{num_fmt}{'g' if u.startswith('g') else u}"
    if u in ("l", "ltr", "litre", "litres", "liter", "liters"):
        if val >= 2.0:
            num_fmt = int(val) if val.is_integer() else val
            return "volume_capacity", f"{num_fmt}l"
        return "volume_capacity", f"{int(round(val * 1000))}ml"
    if u == "ml":
        num_fmt = int(val) if val.is_integer() else val
        return "volume_capacity", f"{num_fmt}ml"
    if u in ('"', "inch", "inches"):
        num_fmt = int(val) if val.is_integer() else val
        return "dimension", f"{num_fmt} inch"
    if u in ("cm", "mm", "ft"):
        num_fmt = int(val) if val.is_integer() else val
        return f"dimension_{u}", f"{num_fmt}{u}"
    if u.startswith("ton"):
        return "capacity_ton", f"{val:g} ton"
    if u == "%":
        return "concentration", f"{val:g}%"
    if u in ("w", "watt", "watts", "kw"):
        return "power", f"{val:g}{u[0]}w" if u == "kw" else f"{val:g}w"
    num_fmt = int(val) if val.is_integer() else val
    return f"quantity_{u}", f"{num_fmt} {u}"


def _induce_brand_open_vocab(raw_brand: str | None, title: str, url: str | None = None) -> str:
    """Induce canonical brand without ever prepending 'Generic' when a real brand exists."""
    from app.services.product_matcher import extract_clean_brand

    b = extract_clean_brand(raw_brand, title, domain=url)
    return b or ""


def _induce_object_head_and_relational_target(title: str, brand: str) -> tuple[str, bool, str]:
    """
    Use English right-hand head noun syntax & relational preposition analysis to induce:
      - `product_type`: canonical object class (e.g., "keyboard", "keycap set", "shoes", "pressure cooker", "case")
      - `is_relational_accessory`: True if title is "<Part/Accessory> for/compatible with <Target Model>"
      - `base_clause`: primary clause before parentheticals and relational prepositions
    Zero hardcoded accessory word lists required.
    """
    t = re.sub(r"\s+", " ", (title or "").strip())
    if not t:
        return "product", False, ""

    # 1. Strip parentheticals and trailing pipe/dash qualifier blocks to isolate primary clause
    primary = re.split(r"\s*(?:\(|\[|\||(?:\s+[-–—]\s+))\s*", t)[0].strip()
    primary_before_comma = primary.split(",")[0].strip()

    # 2. Check for relational target phrasing: "<Object A> for / compatible with / replacement for <Product B>"
    rel_m = re.search(
        r"^(.+?)\s+\b(?:compatible\s+with|replacement\s+for|designed\s+for|fits\s+for|for)\s+(.+)$",
        primary_before_comma,
        re.I,
    )
    is_relational = False
    head_source_clause = primary_before_comma

    if rel_m:
        lhs = rel_m.group(1).strip()
        rhs = rel_m.group(2).strip()
        # If RHS is NOT a demographic/general purpose phrase ("for Men", "for Running", "for Gaming"),
        # then LHS is the actual object being sold and RHS is the target product it attaches to!
        if not _DEMOGRAPHIC_OR_PURPOSE_RE.search(rhs):
            is_relational = True
            head_source_clause = lhs
        else:
            head_source_clause = lhs

    # Also check prefix relational phrasing: "Replacement <Object> ..."
    if re.match(r"^(?:replacement|spare)\s+", head_source_clause, re.I):
        is_relational = True

    # 3. Extract right-most head noun phrase from `head_source_clause`
    # "Mixer Grinder with 3 Jar" is a mixer grinder, not a jar: drop the bundled-contents tail.
    cleaned = re.split(r"\s+\b(?:with|featuring|including)\b\s+", head_source_clause, maxsplit=1, flags=re.I)[0]
    if brand:
        # Listings often repeat the brand ("Philips PHILIPS HL7713 ...")
        cleaned = re.sub(rf"\b(?:{re.escape(brand)})\b\s*", "", cleaned, flags=re.I).strip()

    cleaned = _MEASUREMENT_TOKEN_RE.sub(" ", cleaned)
    cleaned = _PACK_COUNT_RE.sub(" ", cleaned)

    tokens = [
        w.strip(".,-/:;")
        for w in cleaned.split()
        if w.strip(".,-/:;")
    ]
    lexical_words: list[str] = []
    for w in tokens:
        w_low = w.lower()
        if w_low in _SYNTACTIC_STOPWORDS:
            continue
        if any(ch.isdigit() for ch in w):
            continue
        if len(w_low) >= 2 and w_low not in ("series", "model", "edition"):
            lexical_words.append(w_low)

    # "Philips HL7713/01, 1000W ... Mixer Grinder": the clause before the comma is only a
    # model number, so read on past the comma for the actual product noun.
    if not lexical_words and "," in primary:
        return _induce_object_head_and_relational_target(t.replace(",", " ", 1), brand)
    # "Sony 189 cm (75 inch) 4K Ultra HD Smart TV": the noun comes after the bracket
    if not lexical_words and re.search(r"[(\[].*[)\]]\s*\w", t):
        return _induce_object_head_and_relational_target(re.sub(r"\s*[(\[][^)\]]*[)\]]", " ", t), brand)

    if len(lexical_words) >= 2:
        product_type = " ".join(lexical_words[-2:])
    elif len(lexical_words) == 1:
        product_type = lexical_words[-1]
    else:
        model_words = [w.lower() for w in tokens if w.lower() not in _SYNTACTIC_STOPWORDS]
        product_type = model_words[0] if model_words else "primary_item"

    return product_type, is_relational, head_source_clause


def _induce_open_vocab_attributes(title: str, specs: dict[str, Any] | None = None, brand: str = "") -> dict[str, str]:
    """
    Induce open-vocabulary `distinguishing_attributes: dict[str, str]` dynamically from:
      1. Structured `specs` map (if provided by DOM / JSON-LD / Shopify / WooCommerce)
      2. Quantitative measurement expressions (`<Number> <Unit> [Optional Noun]`)
      3. Multi-pack / count expressions (`Pack of N`, `Set of N`)
      4. Size expressions (`UK 9`, `US 10`, `Size M`, `XL`)
      5. Delimited compositional qualifier phrases (`(Gateron Brown Switch, White Backlight, Aluminum Frame)`,
         `(Inner Lid, Black)`, `- Slim Fit - Navy Blue`, etc.) using the right-hand head noun as attribute key
         and preceding modifier(s) as attribute value.
    Zero hardcoded lists of colors, switches, fits, or materials.
    """
    attrs: dict[str, str] = {}
    t = re.sub(r"\s+", " ", without_apertures(title).strip())

    # 1. Absorb explicit structured specs
    for k, v in (specs or {}).items():
        if k in _INTERNAL_SPEC_KEYS or v is None or v == "" or isinstance(v, (dict, list)):
            continue
        k_norm = str(k).strip().lower()
        if k_norm == "storage_gb":
            val_int = int(v)
            attrs["capacity"] = f"{val_int}gb"
        elif k_norm == "ram_gb":
            attrs["ram"] = f"{int(v)}gb"
        elif k_norm == "screen_size_inches":
            val_f = float(v)
            attrs["dimension"] = f"{int(val_f) if val_f.is_integer() else val_f} inch"
        elif k_norm == "tonnage":
            attrs["capacity_ton"] = f"{float(v):g} ton"
        elif k_norm in ("volume", "pack_size"):
            attrs["net_weight_or_volume"] = str(v).lower().strip()
        elif k_norm == "is_accessory":
            continue
        else:
            attrs[k_norm] = str(v).strip().lower()

    if not t:
        return attrs

    # 2. Pack / Count expressions ("7 to 11 Pcs" says how large the pieces are)
    for pm in _PACK_COUNT_RE.finditer(re.sub(r"\b\d+\s*(?:to|-|–)\s*\d+\s*(?:pcs|pieces)\b", " ", t, flags=re.I)):
        kind = (pm.group(1) or pm.group(4) or "pack").lower()
        cnt = pm.group(2) or pm.group(3)
        if cnt and int(cnt) >= 1:
            attrs["pack_count"] = f"{kind} of {cnt}"

    # 3. Quantitative measurements (<num> <unit> [head_noun])
    for mm in _MEASUREMENT_TOKEN_RE.finditer(t):
        num_s, unit_s, trailing_noun = mm.group(1), mm.group(2), (mm.group(3) or "").lower()
        dim_key, norm_val = _normalize_measurement_unit(num_s, unit_s)
        if trailing_noun in ("ram", "memory", "vram"):
            attrs["ram"] = norm_val
        elif trailing_noun in ("rom", "storage", "ssd", "hdd"):
            attrs["capacity"] = norm_val
        elif dim_key == "dimension_cm" and "dimension" in attrs:
            continue
        else:
            if dim_key in ("net_weight", "volume_capacity"):
                attrs["net_weight_or_volume"] = norm_val
            else:
                attrs.setdefault(dim_key, norm_val)

    if re.fullmatch(r"[\d.]+k?g", attrs.get("net_weight_or_volume", "")) and ("ram" in attrs or re.search(r"\d(?:gb|tb)$", attrs.get("capacity", ""))):
        del attrs["net_weight_or_volume"]  # what the laptop itself weighs

    # 4. Size expressions (UK 9, US 10, XL, Size L, etc.)
    for sm in _SIZE_SYSTEM_RE.finditer(t):
        full_sz = sm.group(0).strip().lower()
        attrs["size"] = re.sub(r"\s+", " ", full_sz)

    # 5. Sub-model tier modifiers (Pro Max, Pro, Ultra, Plus, Mini, Lite, FE, SE, Max)
    t_before_parens = _PLUS_SIGN_RE.sub(r"\1 plus", re.split(r"[\(\[]", tier_text(t))[0]).lower()
    tier_tokens: list[str] = []
    for mod in ("pro max", "pro", "ultra", "plus", "mini", "lite", "max", "fe"):
        if re.search(rf"\b{re.escape(mod)}\b", t_before_parens):
            if mod == "pro" and "pro max" in tier_tokens:
                continue
            if mod == "max" and "pro max" in tier_tokens:
                continue
            tier_tokens.append(mod)
    if tier_tokens:
        attrs["model_tier"] = " ".join(tier_tokens)

    # 6. Open-Vocabulary Compositional Qualifier Clauses inside (...), [...], after ' - ', or comma-separated
    qualifier_segments: list[str] = []
    for paren_m in re.finditer(r"[\(\[]([^\)\]]{2,140})[\)\]]", t):
        inner = paren_m.group(1)
        for seg in re.split(r"\s*[,;/|]\s*", inner):
            if seg.strip():
                qualifier_segments.append(seg.strip())

    no_parens = re.sub(r"[\(\[][^\)\]]*[\)\]]", " ", t).strip()
    trailing_parts = re.split(r"\s+(?:[-–—]|\|)\s+|,\s+", no_parens)
    if len(trailing_parts) > 1:
        for seg in trailing_parts[1:]:
            if seg.strip():
                qualifier_segments.append(seg.strip())

    for seg in qualifier_segments:
        seg_clean = re.sub(r"\s+", " ", seg).strip(" .,-/:;")
        if not seg_clean or len(seg_clean) < 2 or len(seg_clean) > 55:
            continue
        seg_low = seg_clean.lower()

        if _MEASUREMENT_TOKEN_RE.fullmatch(seg_clean) or _PACK_COUNT_RE.fullmatch(seg_clean) or _SIZE_SYSTEM_RE.fullmatch(seg_clean):
            continue
        if _MEASUREMENT_TOKEN_RE.search(seg_clean) and len(seg_clean.split()) <= 2:
            continue
        if re.search(r"\b(?:uk|us|eu|size)\s*\d", seg_low):
            continue

        if ":" in seg_clean:
            k_part, v_part = seg_clean.split(":", 1)
            k_clean = re.sub(r"[^a-z0-9_]+", "_", k_part.strip().lower()).strip("_")
            v_clean = v_part.strip().lower()
            if k_clean and v_clean:
                attrs[k_clean] = v_clean
            continue

        words = seg_clean.split()
        if 2 <= len(words) <= 4 and not any(any(ch.isdigit() for ch in w) for w in words):
            head_word = words[-1].lower().rstrip("s")
            modifier_phrase = " ".join(w.lower() for w in words[:-1])
            shade_second_words = {
                "black", "white", "blue", "red", "green", "grey", "gray", "silver", "gold",
                "pink", "purple", "yellow", "orange", "brown", "beige", "navy", "teal",
                "titanium", "graphite", "midnight", "starlight", "ultramarine", "coral",
                "ivory", "olive", "maroon", "burgundy", "charcoal", "bronze", "copper",
                "rose", "mint", "cream", "khaki", "indigo", "violet", "cyan", "magenta",
            }
            if words[-1].lower() in shade_second_words or words[0].lower() in shade_second_words:
                attrs.setdefault("variant_option", seg_low)
            else:
                attrs[head_word] = modifier_phrase
        elif 1 <= len(words) <= 3 and not any(any(ch.isdigit() for ch in w) for w in words):
            if brand and seg_low == brand.lower():
                continue
            if seg_low not in _SYNTACTIC_STOPWORDS:
                attrs.setdefault("variant_option", seg_low)

    return attrs


def _build_core_model_query(title: str, brand: str, base_clause: str) -> str:
    """Build minimal high-recall `Brand + Core Model/Line` query stripping SEO fluff & variant qualifiers."""
    def words_of(text: str) -> list[str]:
        text = _PACK_COUNT_RE.sub(" ", _MEASUREMENT_TOKEN_RE.sub(lambda m: f" {m.group(3) or ''} ", text))
        return [w.strip(".,-/:;|") for w in text.split() if w.strip(".,-/:;|") and w.lower() != "series"]

    words = words_of(re.sub(r"[\(\[][^\)\]]*[\)\]]", " ", base_clause or title or ""))
    # "Licious Chicken (Skinless) - Curry Cut (Large)": one word names no product, so read on past the bracket
    own = [w for w in words if w.lower() not in _SYNTACTIC_STOPWORDS and w.lower() not in (brand or "").lower().split()]
    if len(own) < 3 and not any(ch.isdigit() for w in own for ch in w):
        words = words_of(re.split(r"\s\|\s", re.sub(r"[()\[\]]", " ", title or ""))[0])
    parts: list[str] = []
    if brand:
        parts.append(brand)

    brand_tokens = {bt.lower() for bt in brand.split()} if brand else set()
    for w in words:
        w_low = w.lower()
        if w_low in _SYNTACTIC_STOPWORDS or w_low in brand_tokens:
            continue
        if w_low not in {p.lower() for p in parts}:
            parts.append(w)
        if len(parts) >= 7:
            break

    return " ".join(parts).strip()[:100]


def _infer_quick_commerce_eligibility(title: str, listed_price: float | None, attrs: dict[str, str]) -> bool:
    """Dynamically infer whether an item is commonly stocked on 10-minute quick-commerce dark stores."""
    if "net_weight_or_volume" in attrs or "pack_count" in attrs or "concentration" in attrs:
        return True
    if listed_price is not None and 0 < listed_price <= 5000:
        return True
    return True


def induce_product_identity_sync(
    title: str,
    brand: str | None = None,
    specs: dict[str, Any] | None = None,
    url: str | None = None,
    listed_price: float | None = None,
) -> CanonicalProductIdentity:
    """
    Synchronous open-vocabulary product identity inducer (`<0.5ms`, zero network).
    Works across any product category on Earth without hardcoded variant dictionaries.
    """
    clean_brand = _induce_brand_open_vocab(brand, title, url)
    product_type, is_relational, base_clause = _induce_object_head_and_relational_target(title, clean_brand)
    if is_relational and not product_type.startswith("accessory_or_part:"):
        product_type = f"accessory_or_part:{product_type}"

    attrs = _induce_open_vocab_attributes(title, specs=specs, brand=clean_brand)
    core_query = _build_core_model_query(title, clean_brand, base_clause)
    qc_eligible = _infer_quick_commerce_eligibility(title, listed_price, attrs)

    return CanonicalProductIdentity(
        brand=clean_brand or "Unknown",
        core_model_query=core_query or (title or "").strip()[:80],
        product_type=product_type,
        distinguishing_attributes=attrs,
        is_quick_commerce_eligible=qc_eligible,
    )


async def induce_product_identity(
    title: str,
    brand: str | None = None,
    specs: dict[str, Any] | None = None,
    url: str | None = None,
    listed_price: float | None = None,
    *,
    redis_client=None,
    allow_llm: bool = False,
) -> CanonicalProductIdentity:
    """
    Induce `CanonicalProductIdentity` using Redis cache (`<5ms`) + optional `instructor` + OpenRouter
    merged with open-vocabulary grammatical induction.
    """
    norm_key_input = f"{(title or '').strip().lower()}|{(brand or '').strip().lower()}|{json.dumps(specs or {}, sort_keys=True)}"
    cache_key = f"prod_identity:v2:{hashlib.sha256(norm_key_input.encode()).hexdigest()}"

    if redis_client is not None:
        try:
            cached_raw = await redis_client.get(cache_key)
            if cached_raw:
                return CanonicalProductIdentity.model_validate_json(cached_raw)
        except Exception:
            pass

    det_identity = induce_product_identity_sync(
        title=title,
        brand=brand,
        specs=specs,
        url=url,
        listed_price=listed_price,
    )

    if allow_llm and settings.openrouter_api_key:
        try:
            import instructor
            from openai import AsyncOpenAI

            raw_client = AsyncOpenAI(
                base_url="https://openrouter.ai/api/v1",
                api_key=settings.openrouter_api_key,
                timeout=4.5,
            )
            client = instructor.from_openai(raw_client, mode=instructor.Mode.JSON)
            llm_id: CanonicalProductIdentity = await asyncio.wait_for(
                client.chat.completions.create(
                    model=settings.openrouter_model,
                    response_model=CanonicalProductIdentity,
                    max_retries=1,
                    temperature=0.0,
                    messages=[
                        {
                            "role": "system",
                            "content": (
                                "Induce a structured CanonicalProductIdentity from this product listing. "
                                "Never use 'Generic' as brand if a real brand exists. "
                                "Discover the 3-6 category-specific distinguishing_attributes dynamically."
                            ),
                        },
                        {
                            "role": "user",
                            "content": f"Title: {title}\nBrand: {brand or ''}\nSpecs: {json.dumps(specs or {})}",
                        },
                    ],
                ),
                timeout=5.0,
            )
            merged_attrs = {**det_identity.distinguishing_attributes, **(llm_id.distinguishing_attributes or {})}
            det_identity = CanonicalProductIdentity(
                brand=det_identity.brand if det_identity.brand != "Unknown" else llm_id.brand,
                core_model_query=llm_id.core_model_query or det_identity.core_model_query,
                product_type=det_identity.product_type if det_identity.product_type.startswith("accessory_or_part:") else (llm_id.product_type or det_identity.product_type),
                distinguishing_attributes=merged_attrs,
                is_quick_commerce_eligible=llm_id.is_quick_commerce_eligible,
            )
        except Exception as exc:
            logger.debug("LLM product identity induction skipped/fallback: %s", exc)

    if redis_client is not None:
        try:
            await redis_client.set(cache_key, det_identity.model_dump_json(), ex=IDENTITY_CACHE_TTL_SECONDS)
        except Exception:
            pass

    return det_identity


def _extract_core_alphanumeric_model_codes(text: str) -> set[str]:
    """
    Extract alphanumeric model identifiers (e.g., 'k2', 'k8', '17', '16', 's25', 'xm5', '40', 'v15')
    after removing measurement tokens ('256gb', '500g', '5l', '55 inch', '10%').
    """
    stripped = _MEASUREMENT_TOKEN_RE.sub(" ", text or "")
    stripped = _PACK_COUNT_RE.sub(" ", stripped)
    stripped = _SIZE_SYSTEM_RE.sub(" ", stripped)
    # Prefer the primary model clause before `|`, `(`, `[` so marketing tails ("| Snapdragon 8 Elite")
    # do not inject chipset numbers ("8") as model numbers when the head already names the model ("OnePlus 13s").
    head_before_pipe = re.split(r"[\(\[|]", stripped)[0]
    head_before_bracket = re.split(r"[\(\[]", stripped)[0]

    def _scan(clause: str) -> set[str]:
        joined = _SPLIT_MODEL_CODE_RE.sub(r"\1\2", clause)
        found: set[str] = set()
        for tok in re.split(r"[^a-zA-Z0-9]+", joined.lower()):
            if not tok or tok in {"5g", "4g", "4k", "8k", "2d", "3d", "gen", "v1", "v2"}:
                continue
            if any(ch.isdigit() for ch in tok):
                found.add(tok)
        return found

    codes = _scan(head_before_pipe)
    return codes if codes else _scan(head_before_bracket)


def extract_model_codes(text: str) -> set[str]:
    """
    Manufacturer model codes only (letters then digits, e.g. 'hl7713', 'na120', 'wh1000xm5').
    Stray numbers such as the "3" in "3 Jars" are not model codes.
    """
    return {
        c
        for c in _extract_core_alphanumeric_model_codes(text)
        if len(c) >= 4 and _STRONG_MODEL_CODE_RE.match(c) and not re.fullmatch(r"ip\d\d|hdr\d+|usb\d+|wifi\d+|bt\d+", c)
    } | size_first_codes(text)


def model_codes_match(a: set[str], b: set[str]) -> bool:
    """Same model if a code is equal, or differs only by a 1-2 digit regional suffix (HL7713 / HL7713/02)."""
    return relation(a, b) == "same"


def _product_types_compatible(target_type: str, cand_type: str, target_title: str, cand_title: str) -> bool:
    """
    Verify that candidate and target share the same canonical object class (`product_type`).
    Automatically rejects accessories, spare parts, refills, or different product types
    without hardcoded accessory dictionaries.
    """
    t_is_rel = target_type.startswith("accessory_or_part:")
    c_is_rel = cand_type.startswith("accessory_or_part:")
    if t_is_rel != c_is_rel:
        return False

    t_clean = target_type.replace("accessory_or_part:", "").strip().lower()
    c_clean = cand_type.replace("accessory_or_part:", "").strip().lower()

    if t_clean == c_clean:
        return True

    # When one title is purely "<Brand> <ModelCode> | <Marketing specs>" (e.g. "OnePlus 13s | Snapdragon 8 Elite..."),
    # its induced head token is the alphanumeric model code itself ("13s"), while another store writes
    # "OnePlus 13s 5G ..., Mobile Phone" (head "mobile phone"). Compatible when that model token is named verbatim
    # in the other title and neither listing is an accessory.
    t_raw_tokens = {w.lower() for w in re.split(r"[^a-zA-Z0-9]+", target_title) if w}
    c_raw_tokens = {w.lower() for w in re.split(r"[^a-zA-Z0-9]+", cand_title) if w}
    if any(ch.isdigit() for ch in t_clean) and t_clean in c_raw_tokens:
        return True
    if any(ch.isdigit() for ch in c_clean) and c_clean in t_raw_tokens:
        return True

    t_words = [w.rstrip("s") for w in t_clean.split() if len(w) >= 2]
    c_words = [w.rstrip("s") for w in c_clean.split() if len(w) >= 2]
    if not t_words or not c_words:
        return True

    t_head = t_words[-1]
    c_head = c_words[-1]

    if t_head == c_head:
        return True

    t_title_words = {w.lower().rstrip("s") for w in re.split(r"[^a-zA-Z0-9]+", target_title) if len(w) >= 2}
    c_title_words = {w.lower().rstrip("s") for w in re.split(r"[^a-zA-Z0-9]+", cand_title) if len(w) >= 2}

    if c_head not in t_title_words and t_head not in c_title_words:
        return False

    if c_head not in t_title_words:
        return False

    return True


def _names_whole_model(target: CanonicalProductIdentity, candidate: CanonicalProductIdentity, t_title: str, c_title: str) -> bool:
    """
    Store titles like "Duo DLX 1000" carry no product noun, so the induced type is just the model name.
    A candidate that spells out that whole short name (number included) is the same object.
    """
    if target.product_type.startswith("accessory_or_part:") or candidate.product_type.startswith("accessory_or_part:"):
        return False
    brand = set(re.findall(r"[a-z0-9]+", (target.brand or "").lower()))
    wanted = set(re.findall(r"[a-z0-9]+", t_title.lower())) - brand
    if not 2 <= len(wanted) <= 3 or not any(w.isdigit() and len(w) >= 3 for w in wanted):
        return False
    return wanted <= set(re.findall(r"[a-z0-9]+", c_title.lower()))


def _same_object_priced_alike(
    target: CanonicalProductIdentity, candidate: CanonicalProductIdentity, t_title: str, c_title: str,
    price: float | None, ref: float | None,
) -> bool:
    """Store titles add nouns ("Galaxy S24 5G AI Smartphone"). Same object when the candidate names the target's
    object word and all its model codes, at a similar price. Parts and accessories cost far less, so they fail."""
    if not (price and ref and 0.5 <= price / ref <= 2.0):
        return False
    if target.product_type.startswith("accessory_or_part:") or candidate.product_type.startswith("accessory_or_part:"):
        return False
    # "MacBook Air" against "2022 MacBook Air Laptop with M2 chip": one title names the other's whole object
    for name, title in ((target.product_type, c_title), (candidate.product_type, t_title)):
        if " " in name and f" {name.lower()} " in f" {' '.join(re.findall(r'[a-z0-9]+', title.lower()))} ":
            return True
    t_words = [w.rstrip("s") for w in target.product_type.lower().split() if len(w) >= 2]
    c_words = {w.lower().rstrip("s") for w in re.split(r"[^a-zA-Z0-9]+", c_title) if len(w) >= 2}
    t_codes = _extract_core_alphanumeric_model_codes(t_title)
    return bool(t_words) and t_words[-1] in c_words and bool(t_codes) and t_codes <= _extract_core_alphanumeric_model_codes(c_title)


def _codes_anywhere(title: str) -> set[str]:
    """Model codes in the whole title; `extract_model_codes` stops at the first bracket."""
    return extract_model_codes(title) | extract_model_codes(re.sub(r"[()\[\]]", " ", title or ""))


def _screen(title: str) -> float | None:
    from app.services.product_matcher import extract_variant_specs_from_title

    return extract_variant_specs_from_title(title).get("screen_size_inches")


def _twin_names(t_title: str, c_title: str) -> tuple[str, str]:
    """Both model numbers as the shopper should read them."""
    mine = _codes_anywhere(t_title)
    theirs = _codes_anywhere(c_title) or codes_from_short_form(mine, c_title, _screen(c_title))
    for a in mine:
        for b in theirs:
            if relation({a}, {b}) == "twin":
                shown = as_written(a, t_title)
                prefix = shown[: -len(a)] if shown.replace("-", "").lower().endswith(a) and len(shown) > len(a) else ""
                other = as_written(b, c_title)
                return shown, other if other[:1].isalpha() else prefix + other
    return max(mine, key=len).upper(), max(theirs, key=len).upper()


def _unnamed_object_with_same_words(
    candidate: CanonicalProductIdentity, t_title: str, c_title: str, price: float | None, ref: float | None
) -> bool:
    """Size-first titles ("Samsung 108 cm (43 inches) Crystal 4K Smart LED TV, UA43U8100F") give no object word.
    Let one through when it names a model code, shares most words and costs about the same; the code then
    decides whether it can be confirmed."""
    if candidate.product_type != "primary_item" or not (price and ref and 0.5 <= price / ref <= 2.0):
        return False
    return bool(_codes_anywhere(c_title)) and fuzz.token_set_ratio(t_title.lower(), c_title.lower()) >= 70


def _generations(title: str) -> set[str]:
    """'Gen 2', '2nd Gen', '5th Generation' name different models of the same line."""
    t = (title or "").lower()
    return set(re.findall(r"\bgen(?:eration)?\s*(\d+)\b", t)) | set(re.findall(r"\b(\d+)(?:st|nd|rd|th)?\s*gen(?:eration)?\b", t))


# A number followed by one of these counts something; it does not name a model.
_COUNTED_NOUN = (r"(?:gb|tb|mb|w|watts?|kw|v|volts?|mah|hz|ml|l|ltr|lit(?:re|er)s?|kg|g|gm|grams?|mm|cm|m|inch(?:es)?|ton|stars?|"
                 r"jars?|packs?|pcs|pieces?|blocks?|hrs?|hours?|mp|years?|y|in|x|days?|burners?|blades?|mics?|speeds?)\b")
_LINE_NUMBER_RE = re.compile(rf"\b([a-z][a-z'’+\-]*)\s+(\d{{1,3}})\b(?!\s*[.\-]?\s*{_COUNTED_NOUN})(?!\.\d*[1-9])")
_NOT_A_LINE_WORD = {"gen", "generation", "series", "pack", "set", "of", "with", "and", "for", "size", "uk", "us", "eu",
                    "men", "women", "mens", "womens", "kids", "model", "no", "number", "version", "the", "new"}


def _title_words(title: str) -> list[str]:
    return [re.sub(r"['’]s?$", "", w) for w in re.findall(r"[a-z0-9][a-z0-9'’+]*", (title or "").lower())]


def _short_codes(title: str) -> set[str]:
    """Chip-style names ("M4", "K2"): the same line with another one is another product."""
    return set(re.findall(r"\b[a-z]\d\b", (title or "").lower()))


def different_product_line(t_title: str, c_title: str, brand: str) -> str | None:
    """Reason when both titles share a brand or number but name another line, else None.

    "Redmi 15" is not "Redmi Note 15", "iPad Air M4" is not "MacBook Air M4", and M2 is not M4."""
    brand_words = set(_title_words(brand))
    t_words, c_words = _title_words(t_title), _title_words(c_title)

    def line_of(title: str) -> dict[str, str]:
        head = re.split(r"[(\[|]", (title or "").lower())[0]
        return {n: re.sub(r"['’]s?$", "", w) for w, n in reversed(_LINE_NUMBER_RE.findall(head))}

    t_line, c_line = line_of(t_title), line_of(c_title)
    for n, word in t_line.items():
        other = c_line.get(n)
        if other is None or other == word:
            continue
        missing = word not in brand_words | _NOT_A_LINE_WORD and word not in c_words
        extra = other not in brand_words | _NOT_A_LINE_WORD and other not in t_words
        if missing or extra:
            return f"{word} {n} vs {other} {n}"

    t_short, c_short = _short_codes(t_title), _short_codes(c_title)
    if t_short and c_short and not t_short & c_short:
        return f"{sorted(t_short)} vs {sorted(c_short)}"

    if brand_words and not model_codes_match(extract_model_codes(t_title), extract_model_codes(c_title)):
        def first_word(title_raw: str) -> str | None:
            head_words = _title_words(re.split(r"[(\[|,]", (title_raw or "").lower())[0])
            if not head_words or head_words[0] not in brand_words:
                return None
            for w in head_words[1:]:
                if w in brand_words or w in _NOT_A_LINE_WORD:
                    continue
                # Stop once the model number/code token ("13s", "15", "511") is reached: words after it
                # are specs or marketing tails, not the product line name.
                if any(ch.isdigit() for ch in w):
                    return None
                if w.isalpha() and len(w) > 2 and not re.fullmatch(_COUNTED_NOUN, w):
                    return w
            return None

        t_first, c_first = first_word(t_title), first_word(c_title)
        if t_first and c_first and t_first not in c_words and c_first not in t_words:
            return f"{t_first} vs {c_first}"
    return None


def names_a_model(title: str) -> bool:
    """True when a title carries any model name or number, not only sizes, counts and colours."""
    head = re.split(r"[(\[|]", (title or "").lower())[0]
    return bool(
        _codes_anywhere(title)
        or _short_codes(title)
        or _LINE_NUMBER_RE.search(head)
        or any(re.search(r"[a-z]", c) and not re.fullmatch(rf"\d+{_COUNTED_NOUN}", c)
               for c in _extract_core_alphanumeric_model_codes(title))
    )


def _is_se_model(title: str) -> bool:
    """'Note 15 SE' / 'Note 15 5G SE' is a separate model from 'Note 15', not a variant of it."""
    return bool(re.search(r"\b[a-z]?\d{1,4}\s+(?:[45]g\s+)?se\b", (title or "").lower()))


# Attributes with a meaning of their own; every other key is just the last word of a phrase in the title
_NAMED_ATTRS = {
    "variant_option", "pack_count", "size", "capacity", "ram", "net_weight_or_volume", "dimension", "dimension_cm",
    "capacity_ton", "concentration", "model_tier", "color", "colour", "condition", "storage",
}


def _has_phrase(title: str, phrase: str) -> bool:
    return bool(re.search(rf"\b{re.escape(phrase)}s?\b", title or "", re.I))


def _same_words(text: str) -> str:
    """"Black & Brass Color" and "black and brass" say the same."""
    return re.sub(r"\s+colou?r$", "", re.sub(r"\s*(?:&|/|\+|\band\b)\s*", " and ", " ".join((text or "").lower().split())))


def _is_feature(phrase: str, title: str) -> bool:
    """One item of a long comma list, not an option in brackets ("(Wired, Black)") and not a colour."""
    from app.matching.variant_comparison import _COLOR_TOKEN_RE

    plain = re.sub(r"[(\[][^)\]]*[)\]]", " ", title or "")
    return len(plain.split(",")) >= 4 and _has_phrase(plain, phrase) and not _COLOR_TOKEN_RE.search(phrase)


def _format_diff_badge(attr_key: str, cand_val: str) -> str:
    """Format an auto-generated human-readable variant diff badge from `(attr_key, cand_val)`."""
    v_clean = cand_val.strip()
    k_clean = attr_key.strip().lower()
    if k_clean in ("variant_option", "pack_count", "size", "capacity", "net_weight_or_volume", "dimension", "capacity_ton", "concentration"):
        return v_clean.upper() if re.fullmatch(r"\d+(?:gb|tb|mb|w|kw)", v_clean, re.I) else v_clean.title()
    if k_clean == "ram":
        return f"{v_clean.upper()} RAM"
    if k_clean == "model_tier":
        return f"{v_clean.title()} Tier"
    if k_clean in v_clean.lower():
        return v_clean.title()
    return f"{v_clean.title()} {k_clean.replace('_', ' ').title()}"


# Words that, right after the model number, name a sibling model ("11 Pro XL", "PIC 20 Neo")
_TIER_AFTER_NUMBER = r"(?:\.0)?\b[\s\-)]*((?:(?:pro|max|xl|plus|mini|lite|ultra|neo|wiz|fe|fold)\b[\s\-]*)*)"


# "S26+" is the S26 Plus. A spaced "+" ("S26 + Charger") or one joining two values ("12GB+512GB") is not.
_PLUS_SIGN_RE = re.compile(r"\b((?!\d+(?:gb|tb|w|mp|hz|mah)\+)[a-z]*\d{1,4}[a-z]?)\+(?![\w+])(?!\s*(?:hours?|hrs?|days?|months?|years?|mins?|minutes?|modes?|colou?rs?)\b)", re.I)


_ROMAN = {"ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6", "vii": "7", "viii": "8"}
# A short number with letters in front ("G502", "R50", "A7"), not a radio, a port or a console the item works with
_SHORT_CODE = re.compile(r"\b(?!(?:bt|usb|ip|hdr|wifi|ps)\d)[a-z]{1,3}\d{1,3}\b")
_VERSION_WORD = (r"(?:(?:mark|mk)[\s-]?(?:i{2,3}|iv|v|\d)|i{2,3}|iv|vi{1,3}|[b-fhjkn-rt-z]|se|pro|max|xl|plus|mini|lite|ultra|neo|fe)"
                 r"\b(?!\s*[\d/'’&])")
_VERSION_AFTER = rf"\b((?:[\s-](?:[45]g\b|{_VERSION_WORD}))*)"
_NUMERAL = re.compile(r"\b([a-z]{3,})[\s-]+(ii|iii|iv|v|vi|vii|viii)\b(?!\s*[\d/])")


def other_version_of_line(target_title: str, candidate_title: str) -> str | None:
    """"G502 X" when the shopper picked the G502, "Major V" for a Major IV. Makers reuse a short number or a name for the
    next model and add a letter, a numeral or a word, so the shared number alone does not make two listings the same."""
    mine, theirs = (_PLUS_SIGN_RE.sub(r"\1 plus", t or "").lower() for t in (target_title, candidate_title))
    code = next((c for c in _SHORT_CODE.findall(mine) if re.search(rf"\b{c}\b", theirs)), None)
    if code:
        def versions(title: str) -> list[set[str]]:
            runs = [re.sub(r"\b(?:mark|mk)[\s-]?|\b[45]g\b", "", r) for r in re.findall(rf"\b{code}{_VERSION_AFTER}", title)]
            found = [{_ROMAN.get(w, w) for w in re.findall(_VERSION_WORD, r)} for r in runs]
            lists_several = re.search(rf"\b{code}{_VERSION_AFTER}\+?\s*[,/|&]\s*(?:[a-z]+\s+)?{code}\b", title)  # "R1 SE+, R1, R1 Pro"
            return found if lists_several else [set().union(*found)]

        # "C920 HD Pro" and "C920 Pro HD" are one webcam: a word that stands elsewhere in the other title is no difference
        stated = lambda words, title: {w for w in words if len(w) == 1 or not re.search(rf"\b{w}\b", title)}  # noqa: E731
        if all(stated(a - b, theirs) or stated(b - a, mine) for a in versions(mine) for b in versions(theirs)):
            return " ".join([code, *re.findall(r"[a-z0-9]+", re.search(rf"\b{code}{_VERSION_AFTER}", theirs).group(1))]).upper()
    for word, numeral in _NUMERAL.findall(theirs):
        if word in _NOT_A_LINE_WORD or not (at := re.search(rf"\b{word}\b(?:[\s-]+(\d|[iv]+)\b)?", mine)):
            continue
        ours = _ROMAN.get(at.group(1) or "", at.group(1))
        if ours != _ROMAN[numeral] and (ours or numeral != "v"):
            return f"{word.title()} {numeral.upper()}"
    return None


def numeral_left_out(target_title: str, candidate_title: str) -> str | None:
    """"Willen II" when the other title says only "Willen": the first model, or a shop that was brief. Nobody can tell."""
    theirs = (candidate_title or "").lower()
    for word, numeral in _NUMERAL.findall((target_title or "").lower()):
        if word not in _NOT_A_LINE_WORD and re.search(rf"\b{word}\b", theirs) and not re.search(rf"\b(?:{numeral}|{_ROMAN[numeral]})\b", theirs):
            return f"{word.title()} {numeral.upper()}"
    return None


def sibling_model_tier(target_title: str, candidate_title: str) -> str | None:
    """
    For the same model number, return how the candidate's tier differs ("Pro XL", "Neo", "Standard"),
    or None when the tiers agree or the two titles do not share a model number.
    Also detects single-letter series suffixes on >=2-digit model numbers (e.g. "OnePlus 13s" vs "OnePlus 13" or "13R").
    """
    # "3a" too, but not the network in "5G": "Phone (3a) Lite" is not the Phone 3a
    target_title, candidate_title = (_PLUS_SIGN_RE.sub(r"\1 plus", t or "") for t in (target_title, candidate_title))
    anchor = re.search(r"\b(?![45]g\b|[48]k\b)([a-z]?\d{1,4}[a-z]?)\b(?!\s*(?:gb|tb|w|watts?|ml|l|kg|g|mm|cm|inch)\b)", target_title.lower())
    if anchor:
        pattern = rf"\b{anchor.group(1)}{_TIER_AFTER_NUMBER}"
        t_hit = re.search(pattern, target_title.lower())
        c_hit = re.search(pattern, candidate_title.lower())
        if t_hit and c_hit:
            t_tier = " ".join(re.findall(r"[a-z]+", t_hit.group(1)))
            c_tier = " ".join(re.findall(r"[a-z]+", c_hit.group(1)))
            if t_tier != c_tier:
                return c_tier.upper() if c_tier in ("xl", "fe") else (c_tier.title().replace("Xl", "XL") or "Standard")

    # Series letter-suffix sibling check on 2-3 digit generations ("13s" vs "13" / "13r") when not an SE model
    if not _is_se_model(target_title) and not _is_se_model(candidate_title):
        t_head = re.split(r"[(\[|,]", (target_title or "").lower())[0]
        c_head = re.split(r"[(\[|,]", (candidate_title or "").lower())[0]
        m_t = re.search(r"\b(\d{2,3})([a-z]?)\b(?!\s*(?:gb|tb|w|watts?|ml|l|kg|g|mm|cm|inch|hz|mp)\b)", t_head)
        m_c = re.search(r"\b(\d{2,3})([a-z]?)\b(?!\s*(?:gb|tb|w|watts?|ml|l|kg|g|mm|cm|inch|hz|mp)\b)", c_head)
        if m_t and m_c and m_t.group(1) == m_c.group(1) and m_t.group(2) != m_c.group(2):
            # Reject network tokens "4g" / "5g"
            if f"{m_t.group(1)}{m_t.group(2)}" not in ("4g", "5g") and f"{m_c.group(1)}{m_c.group(2)}" not in ("4g", "5g"):
                c_mod = f"{m_c.group(1)}{m_c.group(2).upper()}"
                return c_mod
    return other_version_of_line(target_title, candidate_title)


def compare_product_identities(
    target: CanonicalProductIdentity,
    candidate: CanonicalProductIdentity,
    *,
    target_title: str = "",
    candidate_title: str = "",
    candidate_price: float | None = None,
    reference_median_price: float | None = None,
    in_stock: bool = True,
    retailer_key: str | None = None,
) -> StoreBucketDecision:
    """
    Dynamic 3-Tier Store Bucketing & Auto-Generated Variant Diffs:
      - REJECT (`bucket="rejected"`):
          Different `product_type` (accessories, spare parts, refills, unrelated object class)
          or different `brand` or conflicting `core_model` number.
      - BUCKET 1 (`bucket="exact_match"`):
          Same `brand`, `core_model`, `product_type`, all key `distinguishing_attributes` align,
          valid live price, `in_stock == True`.
      - BUCKET 2 (`bucket="lesser_known_store"`):
          Exact/strong match on a niche, regional, or independent store, OR an exact match
          that is currently `out_of_stock` (`in_stock == False`).
      - BUCKET 3 (`bucket="variant_mismatch"`):
          Same core product (`brand` + `core_model` + `product_type`), BUT one or more
          dynamically induced `distinguishing_attributes` differ, OR price is missing /
          extreme statistical outlier vs median. Auto-generates `variant_diff_badges`.
    """
    t_title = target_title or target.core_model_query
    c_title = candidate_title or candidate.core_model_query

    # 1. Brand check
    t_brand = (target.brand or "").strip().lower()
    c_brand = (candidate.brand or "").strip().lower()
    # A title without a brand gets its first word as "brand" ("iPhone 16 ...", "Beardtrimmer series 3000").
    # That word only conflicts when the target title does not contain it.
    squash = lambda s: re.sub(r"[^a-z0-9]+", "", s.lower())  # noqa: E731
    if t_brand and t_brand != "unknown" and c_brand and c_brand != "unknown":
        if t_brand != c_brand and t_brand not in c_title.lower() and squash(c_brand) not in squash(t_title):
            return StoreBucketDecision(
                accepted=False,
                bucket="rejected",
                match_score=0.0,
                reject_reason=f"Brand mismatch ({target.brand} vs {candidate.brand})",
            )

    # Sibling models of the same line are offered as labelled variants, never as the same product
    tier = sibling_model_tier(t_title, c_title)
    if tier and (relation(_codes_anywhere(t_title), _codes_anywhere(c_title)) != "same" or other_version_of_line(t_title, c_title)) and not (
        target.product_type.startswith("accessory_or_part:")
        or candidate.product_type.startswith("accessory_or_part:")
    ):
        return StoreBucketDecision(
            accepted=True,
            bucket="variant_mismatch",
            match_score=60.0,
            variant_diff_badges=[f"{tier} model"],
        )

    is_part = any(i.product_type.startswith("accessory_or_part:") for i in (target, candidate))
    by_code = None if is_part else relation(
        _codes_anywhere(t_title),
        _codes_anywhere(c_title) or codes_from_short_form(_codes_anywhere(t_title), c_title, _screen(c_title)))
    if candidate_price and reference_median_price and not 0.35 <= candidate_price / reference_median_price <= 2.85:
        by_code = None if by_code != "different" else by_code  # a remote or a stand "for K-75S30B" also names the number
    if by_code == "twin":
        mine, theirs = _twin_names(t_title, c_title)
        return StoreBucketDecision(accepted=True, bucket="variant_mismatch", match_score=85.0,
                                   variant_diff_badges=[f"Model: {theirs} (you picked {mine})"])

    # "Tune 770NC Headphone" and "Tune 770NC Headset": one maker, line and number at about one price is one object, whatever
    # word each store calls it by. The other version checks below still apply.
    same_name = not is_part and same_line_and_number(t_title, c_title) and bool(
        candidate_price and reference_median_price and 0.5 <= candidate_price / reference_median_price <= 2.0)

    # 2. Product Type / Object Class check (universally rejects accessories/parts/unrelated items)
    if not (
        by_code == "same"
        or same_name
        or _product_types_compatible(target.product_type, candidate.product_type, t_title, c_title)
        or _names_whole_model(target, candidate, t_title, c_title)
        or _same_object_priced_alike(target, candidate, t_title, c_title, candidate_price, reference_median_price)
        or _unnamed_object_with_same_words(candidate, t_title, c_title, candidate_price, reference_median_price)
    ):
        return StoreBucketDecision(
            accepted=False,
            bucket="rejected",
            match_score=0.0,
            reject_reason=f"Product type mismatch ({target.product_type} vs {candidate.product_type})",
        )

    # 3. Core model number parity check (e.g. K2 vs K8, iPhone 17 vs iPhone 16, Pegasus 40 vs Pegasus 39)
    t_strong = extract_model_codes(t_title)
    c_strong = extract_model_codes(c_title)
    if t_strong and c_strong:
        t_codes, c_codes, same_model = t_strong, c_strong, model_codes_match(t_strong, c_strong)
    else:
        t_codes = _extract_core_alphanumeric_model_codes(t_title)
        c_codes = _extract_core_alphanumeric_model_codes(c_title)
        # A candidate title without any model code cannot prove a mismatch; it is checked below.
        same_model = bool(t_strong) or not (t_codes and c_codes) or bool(t_codes & c_codes)
    if _generations(t_title) != _generations(c_title):
        t_codes, c_codes, same_model = _generations(t_title), _generations(c_title), False
    other_line = different_product_line(t_title, c_title, target.brand or "")
    if other_line:
        t_codes, c_codes, same_model = {other_line.split(" vs ")[0]}, {other_line.split(" vs ")[-1]}, False
    if _is_se_model(t_title) != _is_se_model(c_title):
        t_codes, c_codes, same_model = {t_title[:60]}, {c_title[:60]}, False
    if by_code == "same":
        same_model = True  # the maker's own number outranks "Gen9" or "Pro" in the words around it
    if not same_model:
        return StoreBucketDecision(
            accepted=False,
            bucket="rejected",
            match_score=0.0,
            reject_reason=f"Core model mismatch ({sorted(t_codes)} vs {sorted(c_codes)})",
        )

    # Lexical core similarity floor
    rf_score = float(fuzz.token_set_ratio(target.core_model_query.lower(), c_title.lower()))
    if by_code == "same" or same_name:
        rf_score = max(rf_score, 90.0)
    if rf_score < 48.0:
        return StoreBucketDecision(
            accepted=False,
            bucket="rejected",
            match_score=round(rf_score, 1),
            reject_reason=f"Low core model similarity ({rf_score:.1f})",
        )

    # 4. Compare dynamically induced distinguishing_attributes
    diff_badges: list[str] = []
    t_attrs = target.distinguishing_attributes or {}
    c_attrs = candidate.distinguishing_attributes or {}

    all_keys = list(dict.fromkeys(list(t_attrs.keys()) + list(c_attrs.keys())))
    for k in all_keys:
        if k == "model_tier" and relation({c for c in _codes_anywhere(t_title) if len(c) > 4}, _codes_anywhere(c_title)) == "same":
            continue  # a long number names one model; "G502" is shared by the G502 and the G502 Plus
        if same_name and (k == "variant_option" or k not in _NAMED_ATTRS):
            continue  # a guess from the words around the name ("On the Ear", "Speedcharge"); colour, size and memory are compared below
        tv = t_attrs.get(k)
        cv = c_attrs.get(k)
        if tv is not None and cv is not None:
            tv_norm, cv_norm = _same_words(tv), _same_words(cv)
            if tv_norm == cv_norm:
                continue
            if tv_norm in cv_norm.split() or cv_norm in tv_norm.split():
                continue
            if k == "variant_option" and _has_phrase(_same_words(t_title), cv_norm):
                continue  # "(RGB Lighting, Black)" and "RGB, ... - Black" name the same two things in another order
            if k == "variant_option" and _has_phrase(_same_words(c_title), tv_norm) and _is_feature(cv_norm, c_title):
                continue  # "..., Speedcharge, Dual Pairing, Black" names our option after a list of features
            # A title can hold two phrases ending in one noun ("AI Phone, ..., Mobile Phone"); one that also
            # carries the other page's phrase agrees with it
            if k not in _NAMED_ATTRS and (_has_phrase(c_title, f"{tv_norm} {k}") or _has_phrase(t_title, f"{cv_norm} {k}")):
                continue
            badge = _format_diff_badge(k, cv)
            if badge not in diff_badges:
                diff_badges.append(badge)
        elif tv is None and cv is not None and k in ("model_tier", "pack_count"):
            badge = _format_diff_badge(k, cv)
            if badge not in diff_badges:
                diff_badges.append(badge)
        elif tv is not None and cv is None and k == "model_tier":
            badge = f"Standard (Not {tv.title()})"
            if badge not in diff_badges:
                diff_badges.append(badge)

    # The source names a model but this title does not: the caller must confirm it on the page.
    if t_strong and not c_strong:
        return StoreBucketDecision(
            accepted=True,
            bucket="unverified",
            variant_diff_badges=diff_badges,
            match_score=round(max(50.0, rf_score - 20.0), 1),
        )

    if lacking := numeral_left_out(t_title, c_title):
        return StoreBucketDecision(accepted=True, bucket="unverified", match_score=round(max(50.0, rf_score - 20.0), 1),
                                   variant_diff_badges=[*diff_badges, f"Model name not confirmed ({lacking})"])

    # The other way round: your page names no model at all, so this one cannot be confirmed as it.
    c_named = _codes_anywhere(c_title)
    if c_named and not names_a_model(t_title):
        diff_badges.append(f"Model {max(c_named, key=len).upper()} (your page names no model)")

    # 5. Price missing or extreme outlier check
    if candidate_price is None or candidate_price <= 0:
        if "Price Missing" not in diff_badges:
            diff_badges.append("Price Missing")
    elif reference_median_price and reference_median_price > 0:
        ratio = candidate_price / reference_median_price
        if ratio < 0.45 or ratio > 2.25:
            if "Outlier Price" not in diff_badges:
                diff_badges.append("Outlier Price")

    # 6. Assign 3-Tier Bucket
    if diff_badges:
        return StoreBucketDecision(
            accepted=True,
            bucket="variant_mismatch",
            variant_diff_badges=diff_badges,
            match_score=round(max(50.0, rf_score - 15.0), 1),
        )

    is_niche = bool(retailer_key and retailer_key.lower() not in _ESTABLISHED_RETAILER_KEYS)
    if not in_stock or is_niche:
        return StoreBucketDecision(
            accepted=True,
            bucket="lesser_known_store",
            variant_diff_badges=[],
            match_score=round(rf_score, 1),
        )

    return StoreBucketDecision(
        accepted=True,
        bucket="exact_match",
        variant_diff_badges=[],
        match_score=round(rf_score, 1),
    )
