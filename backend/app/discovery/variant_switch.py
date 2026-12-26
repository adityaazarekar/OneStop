"""Find the shopper's variant when a store page opens on another one.

A product page lists its other colours and sizes in its own data. `variant_options` reads that list and
`pick_variant` names the one page to open next. The chosen page still goes through the exact-variant gate, so a
wrong pick costs one request and can never become a wrong match."""
from __future__ import annotations

import html as html_lib
import json
import re
from typing import Any
from urllib.parse import parse_qs, urljoin, urlparse

from selectolax.lexbor import LexborHTMLParser

from app.discovery.versions import choose
from app.matching.live_gate import title_variant_alignment

MAX_OPTIONS = 60
_SWATCH_BOX = "[class*='swatch' i], [class*='variant' i], [id*='swatch' i], [id*='variant' i], [data-testid*='swatch' i], [data-testid*='variant' i]"


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _json_after(text: str, marker: str) -> Any:
    at = text.find(marker)
    start = text.find("{", at) if at >= 0 else -1
    if start < 0 or start - at > len(marker) + 12:
        return None
    try:
        return json.JSONDecoder(strict=False).raw_decode(text[start:])[0]
    except ValueError:
        return None


def _amazon(page: str) -> list[dict[str, Any]]:
    found = _json_after(page, '"dimensionValuesDisplayData"')
    named = re.search(r'"dimensionsDisplay"\s*:\s*\[([^\]]*)\]', page)
    names = re.findall(r'"([^"]+)"', named.group(1)) if named else []
    return [
        {"url": f"https://www.amazon.in/dp/{asin}", "label": ", ".join(str(v) for v in values),
         "options": {names[i] if i < len(names) else f"option {i + 1}": str(v) for i, v in enumerate(values)}}
        for asin, values in (found or {}).items()
        if re.fullmatch(r"[A-Z0-9]{10}", asin) and isinstance(values, list)
    ]


def _vijaysales(page: str, url: str) -> list[dict[str, str]]:
    raw = re.search(r'data-variants="([^"]+)"', page)
    parent = re.search(r"/p/(P\d+)/", url)
    try:
        items = json.loads(html_lib.unescape(raw.group(1))) if raw and parent else []
    except ValueError:
        items = []
    return [
        {"url": f"https://www.vijaysales.com/p/{parent.group(1)}/{v['sku']}/{_slug(html_lib.unescape(v['name']))}",
         "label": html_lib.unescape(v["name"])}
        for v in items if isinstance(v, dict) and v.get("sku") and v.get("name")
    ]


def _flipkart(page: str, url: str) -> list[dict[str, str]]:
    """Its swatches carry no class names we can rely on, but every link spells out model, colour and storage."""
    model = urlparse(url).path.strip("/").split("/")[0].split("-")[:3]
    out = []
    for a in LexborHTMLParser(page).css('a[href*="/p/itm"][href*="pid="]'):
        slug = urlparse(a.attributes["href"]).path.strip("/").split("/")[0]
        if slug.split("-")[:3] == model:
            out.append({"url": a.attributes["href"], "label": slug.replace("-", " ")})
    return out


def _structured(products: list[dict]) -> list[dict[str, str]]:
    """schema.org ProductGroup.hasVariant and per-variant offers, which many brand stores publish."""
    out = []
    for p in products:
        for v in p.get("hasVariant") or []:
            if not isinstance(v, dict):
                continue
            offer = v.get("offers")
            offer = offer[0] if isinstance(offer, list) and offer else offer
            link = v.get("url") or (offer.get("url") if isinstance(offer, dict) else None)
            label = " ".join(str(v.get(k) or "") for k in ("name", "color", "size") if isinstance(v.get(k) or "", str))
            if link and label.strip():
                out.append({"url": str(link), "label": label.strip()})
    return out


def _swatch_links(page: str) -> list[dict[str, str]]:
    out = []
    for box in LexborHTMLParser(page).css(_SWATCH_BOX)[:80]:
        for a in ([box] if box.tag == "a" else box.css("a[href]")):
            attrs = a.attributes
            img = a.css_first("img[alt]")
            label = attrs.get("title") or attrs.get("aria-label") or a.text(strip=True) or (img.attributes.get("alt") if img else "")
            if attrs.get("href") and label and len(label) <= 160:
                out.append({"url": attrs["href"], "label": " ".join(label.split())})
    return out


def variant_options(page: str, url: str, products: list[dict] | None = None) -> list[dict[str, str]]:
    """[{url, label}] for the other variants this product page offers, on the same store."""
    host = (urlparse(url).hostname or "").lower().removeprefix("www.")
    if host == "amazon.in":
        found = _amazon(page)
    elif host == "vijaysales.com":
        found = _vijaysales(page, url)
    elif host == "flipkart.com":
        found = _flipkart(page, url)
    else:
        found = _structured(products or []) or _swatch_links(page)
    out: dict[str, dict[str, str]] = {}
    for o in found:
        link = urljoin(url, o["url"])
        if (urlparse(link).hostname or "").lower().removeprefix("www.") == host and _key(link) != _key(url):
            out.setdefault(_key(link), {**o, "url": link, "label": o["label"][:200]})
    return list(out.values())[:MAX_OPTIONS]


def _key(url: str) -> str:
    """Same page, ignoring tracking parameters. `variant` and `pid` name the variant itself."""
    p, q = urlparse(url), {}
    for k, v in parse_qs(p.query).items():
        if k in ("variant", "pid", "color", "colour", "size", "storage", "skuId"):
            q[k] = v[0]
    return f"{p.path.rstrip('/').lower()}?{sorted(q.items())}"


def pick_variant(source_payload: Any, current_url: str, current_title: str, options: list[dict[str, str]]) -> str | None:
    """URL of the option whose own label confirms more of the shopper's choice than the open page does."""
    if options and all("options" in o for o in options):  # named options also tell R1 from R1 SE+
        choice = choose(source_payload, options)
        if choice.version and not choice.open:
            return choice.version["url"]
    here = title_variant_alignment(source_payload, current_url, current_title)
    best = max(((title_variant_alignment(source_payload, o["url"], o["label"]), -i, o["url"]) for i, o in enumerate(options)),
               default=None)
    # An option confirming nothing is no better than the page already open
    return best[2] if best and best[0] > 0 and best[0] > here else None
