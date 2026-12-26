"""Every version a product page sells, and the one the shopper means.

A page such as "R1 Series Mouse" sells R1 S, R1 SE+, R1 and R1 Pro, each in two colours, each with its own price. It opens
on one of them, often the cheapest. `versions_in` reads them all out of the page's own data, whatever the shop runs on;
`choose` then settles one option after another (Series, Colour, Size, Memory...) from what the shopper picked.
An option nothing decides stays open and is reported, never guessed."""
from __future__ import annotations

import html as html_lib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Iterator
from urllib.parse import quote, urlencode, urlparse

from selectolax.lexbor import LexborHTMLParser

from app.matching.normalize import normalize_size
from app.matching.variant_comparison import _COLOR_TOKEN_RE, _extract_marketing_colour, same_colour
from app.schemas.extraction import ClientPayload

MAX_VERSIONS = 250
_LISTS = ("variants", "variations", "hasVariant", "skus", "childSkus", "children", "productVariants", "nodes", "edges")
_HINT = re.compile(r'"(?:variants|variations|hasVariant|skus|childSkus|productVariants)"|selectedOptions')
_COLOUR = re.compile(r"colou?r|shade|finish", re.I)
_SIZE = re.compile(r"\bsize\b", re.I)
_NO_OPTION = {"", "default title", "title", "default"}


# ── Reading ──

def _money(value: Any) -> float | None:
    """A price as shops write it: 3195, "3195.00", "₹3,195" or {"amount": "3195.0"}."""
    if isinstance(value, dict):
        value = next((value[k] for k in ("amount", "value", "price", "raw", "selling", "current") if value.get(k) not in (None, "")), None)
    if isinstance(value, (list, dict, bool)) or value is None:
        return None
    found = re.search(r"\d[\d,]*(?:\.\d+)?", str(value))
    return float(found.group(0).replace(",", "")) if found else None


def _first(row: dict, *keys: str) -> Any:
    return next((row[k] for k in keys if row.get(k) not in (None, "", [], {})), None)


def _offer(row: dict) -> dict:
    offer = row.get("offers")
    offer = offer[0] if isinstance(offer, list) and offer else offer
    return offer if isinstance(offer, dict) else {}


def _options(row: dict, names: list[str], owner: str = "", named_list: bool = False) -> dict[str, str]:
    """{"Series": "R1", "Color": "Black"} from the ways shops write it."""
    out: dict[str, Any] = {}
    chosen = _first(row, "selectedOptions", "attributes", "variantAttributes", "optionValues", "options")
    if isinstance(chosen, dict):  # WooCommerce: {"attribute_pa_color": "black"}
        out = {re.sub(r"^attribute_(?:pa_)?", "", k): v for k, v in chosen.items()}
    elif isinstance(chosen, list):
        for i, o in enumerate(chosen):
            if isinstance(o, dict):
                out[str(_first(o, "name", "attribute", "label", "key", "optionName") or f"option {i + 1}")] = _first(o, "value", "option", "displayValue", "optionValue")
            elif isinstance(o, str):
                out[names[i] if i < len(names) else f"option {i + 1}"] = o
    if not out:
        out = {names[i - 1] if i <= len(names) else f"option {i}": row.get(f"option{i}") for i in (1, 2, 3) if row.get(f"option{i}")}
    if not out:  # schema.org
        out = {k: row.get(k) for k in ("model", "color", "size", "material", "pattern") if isinstance(row.get(k), str)}
    if not out and named_list:  # only a name: "R1 SE+ / Black", or the product's name with that behind it
        text = str(_first(row, "public_title", "title", "name") or "")
        text = re.sub(rf"^{re.escape(owner)}[\s,:–—-]*", "", text, flags=re.I) if owner else text
        out = {names[i] if i < len(names) else f"option {i + 1}": part for i, part in enumerate(re.split(r"\s+/\s+", text)) if part}
    return {str(k).strip(): " ".join(str(v).split()) for k, v in out.items()
            if isinstance(v, (str, int, float)) and " ".join(str(v).split()).lower() not in _NO_OPTION}


def _in_stock(row: dict) -> bool | None:
    said = _first(row, "available", "availableForSale", "is_in_stock", "inStock", "in_stock", "isInStock")
    if said is None:
        said = next((row[k] for k in ("available", "availableForSale", "is_in_stock", "inStock", "in_stock", "isInStock") if row.get(k) is False), None)
    if isinstance(said, bool):
        return said
    stated = str(_offer(row).get("availability") or row.get("availability") or "").lower()
    return None if not stated else not re.search(r"out|sold|discontinued", stated)


def _version(row: Any, names: list[str], url: str, owner: str = "", named_list: bool = False) -> dict[str, Any] | None:
    row = row.get("node", row) if isinstance(row, dict) else None
    if not isinstance(row, dict):
        return None
    offer = _offer(row)
    price = _money(_first(row, "display_price", "salePrice", "sellingPrice", "finalPrice", "price", "priceV2", "currentPrice") or offer.get("price"))
    whole = row.get("product") if isinstance(row.get("product"), dict) else {}
    owner = owner or str(whole.get("title") or "")
    options = _options(row, names, owner, named_list)
    if not price or not options:
        return None
    image = _first(row, "featured_image", "image", "featuredImage")
    image = (image[0] if isinstance(image, list) and image else image)
    image = _first(image, "src", "url", "contentUrl") if isinstance(image, dict) else image
    number = _first(row, "id", "variation_id", "variantId", "sku")
    link = row.get("url") or offer.get("url")
    form = {k: v for k, v in (row.get("attributes") if isinstance(row.get("attributes"), dict) else {}).items() if k.startswith("attribute_") and v}
    if form:  # WooCommerce opens on the version named in the address
        link = f"{url.split('?')[0]}?{urlencode(form)}"
    if not isinstance(link, str) or not link.startswith("http"):
        link = f"{url.split('?')[0]}?variant={quote(str(number), safe='')}" if number and "variation_id" not in row else url
    return {"id": str(number or ""), "of": owner, "options": options, "price": price, "in_stock": _in_stock(row), "url": link,
            "mrp": _money(_first(row, "compare_at_price", "compareAtPrice", "display_regular_price", "mrp", "listPrice")),
            "image": ("https:" + image if image.startswith("//") else image) if isinstance(image, str) else None}


def _lists(node: Any, owner: dict, depth: int = 0) -> Iterator[tuple[list, dict, str]]:
    """Every list that could hold versions, with the product it belongs to."""
    if depth > 14:
        return
    if isinstance(node, dict):
        mine = node if _first(node, "title", "name", "handle", "slug") else owner
        for key, value in node.items():
            if key in _LISTS and isinstance(value, list) and len(value) > 1:
                yield value, mine, key
            if isinstance(value, (dict, list)):
                yield from _lists(value, mine, depth + 1)
    elif isinstance(node, list):
        for value in node[:400]:
            if isinstance(value, (dict, list)):
                yield from _lists(value, owner, depth + 1)


def versions_from(data: Any, url: str, page_price: float | None = None) -> list[dict[str, Any]]:
    """The version list of the product at this address, out of any JSON. Lists of other products are left alone: the owner must
    be the page's own product, or one of the prices must be the price the page shows."""
    path = urlparse(url).path.lower()
    best: list[dict[str, Any]] = []
    for rows, owner, key in _lists(data, {}):
        names = [str(o.get("name") if isinstance(o, dict) else o) for o in owner.get("options") or [] if isinstance(o, (dict, str))]
        whose = str(_first(owner, "title", "name") or "")
        found = [v for v in (_version(r, names, url, whose, key in ("variants", "productVariants", "hasVariant")) for r in rows[:MAX_VERSIONS]) if v]
        if len({v["of"] for v in found}) > 1:
            continue  # several products, not one product's versions
        if len(found) < 2 or len(found) <= len(best):
            continue
        prices = {v["price"] for v in found}
        if page_price and page_price not in prices and any(abs(p / 100 - page_price) < 1 for p in prices):  # paise
            for v in found:
                v["price"], v["mrp"] = v["price"] / 100, v["mrp"] and v["mrp"] / 100
            prices = {v["price"] for v in found}
        handle = str(_first(owner, "handle", "slug") or "").lower()
        if (handle and handle in path) or (page_price and any(abs(p - page_price) < 1 for p in prices)):
            best = found
    return best


def versions_in(page: str, url: str, price: float | None, products: list[dict] | None = None) -> list[dict[str, Any]]:
    """The same out of a whole page: schema.org, WooCommerce's form, embedded state, and data the page fetched while loading."""
    if found := versions_from({"children": [], "all": products or []}, url, price):
        return found
    if form := re.search(r'data-product_variations="([^"]{20,})"', page):
        try:
            if found := versions_from({"variations": json.loads(html_lib.unescape(form.group(1)))}, url, price):
                return found
        except ValueError:
            pass
    if not _HINT.search(page):
        return []
    best: list[dict[str, Any]] = []
    for script in LexborHTMLParser(page).css("script"):
        text = script.text() or ""
        if not _HINT.search(text):
            continue
        starts = [m.start(1) for m in re.finditer(r"(?:^\s*|[=(:]\s*)([\[{])", text[:4000])][:6] or [text.find("{")]
        for at in starts:
            try:
                data = json.JSONDecoder(strict=False).raw_decode(text[at:])[0]
            except ValueError:
                continue
            found = versions_from(data, url, price)
            if len(found) > len(best):
                best = found
            break
    return best


# ── Choosing ──

@dataclass
class Choice:
    version: dict[str, Any] | None = None
    settled: dict[str, str] = field(default_factory=dict)  # option -> the shopper's value
    open: list[str] = field(default_factory=list)          # options that nothing decides
    missing: list[str] = field(default_factory=list)       # what the shopper picked and this page does not sell


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+\+?", re.sub(r"(?<=[a-z0-9])\s+\+", "+", (text or "").lower()))


def _said_in(value: str, words: list[str]) -> bool:
    """"R1 SE+" is said by "ATK R1SE+ Mouse". Whole words only: "R1" is not said by "R10"."""
    wanted = "".join(_tokens(value))
    return bool(wanted) and any("".join(words[i:j]) == wanted for i in range(len(words)) for j in range(i + 1, min(i + 6, len(words)) + 1))


def _colour_of(value: str, values: list[str]) -> str:
    """"r1-black" beside "r1-white" is black: words that every value repeats say nothing."""
    each = [_tokens(v.replace("-", " ")) for v in values]
    rest = [t for t in _tokens(value.replace("-", " ")) if not all(t in e for e in each)]
    return " ".join(rest) or value


def _written(name: str, value: str, values: list[str]) -> str:
    """How the version is named to people: "r1-pro" is R1 Pro."""
    text = _colour_of(value, values) if _COLOUR.search(name) else value
    return re.sub(r"[a-z0-9+]+", lambda m: m[0].upper() if re.search(r"\d", m[0]) else m[0].title(), text.replace("-", " ")) if text == text.lower() else text


def _fits(name: str, values: list[str], shopper: ClientPayload, words: list[str]) -> tuple[list[str], str]:
    """(values that are the shopper's, what the shopper picked in words). ([], "") when nothing says."""
    from app.services.product_identity import sibling_model_tier
    from app.services.product_matcher import extract_variant_specs_from_title

    specs = shopper.variant_specs or {}
    chosen = {k.lower(): (v or {}).get("value") for k, v in (specs.get("selected_attrs") or {}).items() if isinstance(v, dict)}
    if picked := chosen.get(name.lower()):
        if exact := [v for v in values if _tokens(v) == _tokens(str(picked))]:
            return exact, str(picked)
    if _COLOUR.search(name) or sum(bool(_COLOR_TOKEN_RE.search(v)) for v in values) * 2 > len(values):
        mine = chosen.get("color") or _extract_marketing_colour(shopper.title, specs)
        if not mine:
            return [], ""
        shown = {v: _colour_of(v, values) for v in values}
        if exact := [v for v in values if _tokens(shown[v]) == _tokens(mine)] or [v for v in values if same_colour(mine, shown[v], shopper.title, shown[v])]:
            return exact, mine
        return ([v for v in values if _tokens(v) == _tokens(mine)] or [v for v in values if same_colour(mine, v, shopper.title, v)]), mine
    if _SIZE.search(name) and (mine := chosen.get("size") or specs.get("size")):
        size = normalize_size(str(mine))[2]
        return [v for v in values if _tokens(v) == _tokens(str(mine)) or size and normalize_size(v)[2] == size], str(mine)
    # Memory, weight and packs are compared as numbers: "8GB/128GB" is 8 GB RAM and 128 GB storage
    measured = {v: {k: x for k, x in extract_variant_specs_from_title(v).items() if k in ("ram_gb", "storage_gb", "volume", "screen_size_inches") and x} for v in values}
    shared = {k for m in measured.values() for k in m if specs.get(k)}
    if shared:
        return [v for v, m in measured.items() if m and all(str(m[k]) == str(specs[k]) for k in m if k in shared)], ", ".join(str(specs[k]) for k in sorted(shared))
    said = [v for v in values if _said_in(v, words)]
    longest = max((len("".join(_tokens(v))) for v in said), default=0)
    # A web address cannot hold a plus: the shop's "r1se" may be the shopper's R1 SE+ or not. That is a doubt, and no reason to take the R1
    plain = [w.rstrip("+") for w in words]
    if any(len("".join(_tokens(v)).replace("+", "")) > longest for v in values if _said_in(v.replace("+", ""), plain)):
        return [], ""
    said = [v for v in said if len("".join(_tokens(v))) == longest]
    # The page has "R1" and "R1 SE+", the shopper an "R1 Pro Max": R1 is said, and still another mouse
    if said and sibling_model_tier(said[0].replace("-", " "), shopper.title):
        return [], "This version"
    return said, said[0] if said else ""


def choose(shopper: ClientPayload, versions: list[dict[str, Any]]) -> Choice:
    out, words = Choice(), _tokens(shopper.title)
    left = versions
    for name in dict.fromkeys(k for v in versions for k in v["options"]):
        values = list(dict.fromkeys(v["options"][name] for v in versions if name in v["options"]))
        if len(values) < 2:
            if _COLOUR.search(name) and _COLOR_TOKEN_RE.search(values[0]) and (only := _fits(name, values, shopper, words)) and not only[0] and only[1]:
                out.missing.append(only[1])  # made in one colour, and it is not theirs
            continue
        mine, picked = _fits(name, values, shopper, words)
        if mine:
            out.settled[name] = _written(name, mine[0], values)
            left = [v for v in left if v["options"].get(name) in mine]
        elif picked:
            out.missing.append(picked)
        else:
            out.open.append(name)
    if not left and not out.missing:
        out.missing.append(" / ".join(out.settled.values()))  # each is sold, only not together
    if not out.missing:
        out.version = min(left, key=lambda v: (v.get("in_stock") is False, v.get("price") or 0))
    return out


def apply(page: ClientPayload, choice: Choice) -> ClientPayload:
    """The page as if it had opened on the shopper's version."""
    from app.services.product_matcher import extract_variant_specs_from_title

    v, specs = choice.version, dict(page.variant_specs or {})
    base = v.get("of") or (specs.get("versions") or {}).get("title") or page.title
    base = re.sub(r"^\s*buy\s+|\s+(?:online\s+)?in india\b.*$|\s+\|.*$", "", base, flags=re.I)
    label = " / ".join(x for x in choice.settled.values() if not re.search(rf"\({re.escape(x)}\)", base))
    title = f"{base} ({label})"[:300] if label else base
    chosen = dict(specs.get("selected_attrs") or {})
    for name in v["options"]:
        key = "color" if _COLOUR.search(name) else "size" if _SIZE.search(name) else None
        if key and name in choice.settled:
            chosen[key] = {"value": choice.settled[name], "source": "url_param", "span": choice.settled[name]}
        elif key:
            chosen[key] = {"value": None, "source": "unknown", "span": None}
    specs = {**specs, **{k: x for k, x in extract_variant_specs_from_title(title).items() if x}, "selected_attrs": chosen}
    return page.model_copy(update={
        "title": title, "listed_price": v["price"], "mrp": v["mrp"] if (v["mrp"] or 0) >= v["price"] else None, "url": v["url"],
        "in_stock": page.in_stock if v["in_stock"] is None else v["in_stock"], "image_url": v["image"] or page.image_url, "variant_specs": specs})


# ── What the shops' lists say about each other ──

def named_lists(versions: list[dict[str, Any]]) -> list[list[str]]:
    """The values of each option that names a version ("R1 S", "R1", "R1 Pro"), not colours or sizes."""
    out = []
    for name in dict.fromkeys(k for v in versions for k in v["options"]):
        values = list(dict.fromkeys(v["options"][name] for v in versions if name in v["options"]))
        if len(values) > 1 and not _SIZE.search(name) and not _COLOUR.search(name) and sum(bool(_COLOR_TOKEN_RE.search(v)) for v in values) * 2 <= len(values):
            out.append(values)
    return out


def _named(title: str, values: list[str]) -> str:
    """The longest of these versions that the title says."""
    words = _tokens(title)
    return max((v for v in values if _said_in(v, words)), key=lambda v: len("".join(_tokens(v))), default="")


def other_version(mine: str, theirs: str, lists: list[list[str]]) -> str:
    """"R1 Nearlink" when that is what their title says and mine says R1. One shop lists both, so they are two products,
    also at the shops that sell only one of them."""
    for values in lists:
        a, b = _named(mine, values), _named(theirs, values)
        if a and b and _tokens(a) != _tokens(b):
            return _written("", b, values)
    return ""


def same_series(title: str, lists: list[list[str]], shopper_title: str, pages: list[tuple[str, list[list[str]]]]) -> bool:
    """A shop that leaves a word out ("R1 Series" for "Dragonfly R1") sells the same line when the shops that list the same
    three versions or more do say it."""
    plain = lambda values: {"".join(_tokens(v)).rstrip("+") for v in values}  # noqa: E731
    said = set(_tokens(title))
    for other, theirs in pages:
        if any(len(plain(a) & plain(b)) >= 3 for a in lists for b in theirs):
            said |= set(_tokens(other))
    return set(_tokens(shopper_title)) <= said
