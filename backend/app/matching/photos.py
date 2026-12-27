"""Do two product photos show the same thing? Used to settle what titles leave open.

Two checks: a fingerprint of the trimmed picture, computed here, finds the same photo in another size or with other
margins; a vision model then judges photos taken differently. The model reads what is printed on the product too.
A photo never settles size, memory or quantity, and a photo that cannot be loaded settles nothing."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import logging
import re
from collections import OrderedDict
from dataclasses import dataclass

import httpx

from app.fetch.guards import guard_request_async
from app.matching.variant_comparison import _extract_marketing_colour
from app.schemas.extraction import CompetitorQuote

logger = logging.getLogger(__name__)
MAX_BYTES = 4_000_000
# Measured on 48 shop photos of one Nike tee: the same photo elsewhere differs by 0-4 bits of 64 and a tint of 1-2. The
# fingerprint alone is blind to colour: the black and the light blue shirt are 10 bits apart, but 134 in tint.
SAME_PHOTO, SAME_TINT = 8, 12
MAX_PHOTOS, BATCH = 16, 8
_seen: OrderedDict[str, bytes] = OrderedDict()  # thumbnails already loaded, newest last

_FAMILIES = {
    "light": "white grey gray silver cream beige ivory off-white offwhite platinum", "dark": "black charcoal graphite",
    "blue": "blue navy cyan teal turquoise", "red": "red maroon burgundy crimson", "pink": "pink rose peach coral", "green": "green olive mint",
    "yellow": "yellow gold golden mustard", "brown": "brown tan khaki copper bronze", "purple": "purple violet lavender lilac", "orange": "orange",
}


@dataclass(frozen=True)
class PhotoMatch:
    same_photo: bool = False
    design: str = "?"        # S same, D different, ? cannot tell
    colour: str = ""
    our_colour: str = ""

    @property
    def verdict(self) -> str | None:
        """"same", "colour" (this product in another colour, or another product), "design", or None."""
        ours, theirs = family(self.our_colour), family(self.colour)
        if self.same_photo:
            return "same"
        if ours and theirs and ours != theirs:
            return "colour"
        return {"S": "same" if ours and theirs else None, "D": "design"}.get(self.design)


def family(colour: str) -> str:
    return next((name for name, words in _FAMILIES.items() if set(re.findall(r"[a-z-]+", (colour or "").lower())) & set(words.split())), "")


async def load(url: str) -> bytes | None:
    if not (url or "").startswith("https://"):
        return None
    if url in _seen:
        return _seen[url]
    try:
        async with httpx.AsyncClient(timeout=5.0, follow_redirects=True, event_hooks={"request": [guard_request_async]}) as c:
            r = await c.get(url)
        if r.status_code != 200 or len(r.content) > MAX_BYTES:
            return None
        small = await asyncio.to_thread(_thumbnail, r.content)
    except Exception as exc:
        logger.debug("photo %s not loaded: %s", url[:80], exc)
        return None
    _seen[url] = small
    while len(_seen) > 300:
        _seen.popitem(last=False)
    return small


def _thumbnail(data: bytes) -> bytes:
    """Cut the empty border off, so the same photo with other margins gives the same fingerprint."""
    import numpy as np
    from PIL import Image

    img = Image.open(io.BytesIO(data)).convert("RGB")
    img.thumbnail((640, 640))
    pixels = np.asarray(img).astype(int)
    used = np.abs(pixels - pixels[0, 0]).sum(axis=2) > 40
    rows, cols = used.any(axis=1).nonzero()[0], used.any(axis=0).nonzero()[0]
    if len(rows) > 20 and len(cols) > 20:
        img = img.crop((int(cols[0]), int(rows[0]), int(cols[-1]) + 1, int(rows[-1]) + 1))
    img.thumbnail((320, 320))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=85)
    return out.getvalue()


def distance(a: bytes, b: bytes) -> int:
    import imagehash
    from PIL import Image

    x, y = (Image.open(io.BytesIO(d)) for d in (a, b))
    return max(int(imagehash.phash(x) - imagehash.phash(y)), int(imagehash.dhash(x) - imagehash.dhash(y)))


def tint(a: bytes, b: bytes) -> float:
    """Mean difference per colour channel, 0 to 255, between two photos made very small."""
    import numpy as np
    from PIL import Image

    x, y = (np.asarray(Image.open(io.BytesIO(d)).resize((8, 8), Image.Resampling.BILINEAR)).astype(float) for d in (a, b))
    return float(np.abs(x - y).mean())


def _identical(a: bytes, b: bytes) -> bool:
    return distance(a, b) <= SAME_PHOTO and tint(a, b) <= SAME_TINT


async def is_same_photo(ours: str, theirs: str) -> bool:
    a, b = await asyncio.gather(load(ours), load(theirs))
    return ours == theirs or bool(a and b) and await asyncio.to_thread(_identical, a, b)


async def compare(ours: str, theirs: list[str], title: str, picked: str = "") -> dict[str, PhotoMatch]:
    """Address of each photo -> what it shows. Photos that cannot be loaded are left out. When our own photo is not in the
    colour the shopper `picked`, the page showed another version and its photo proves nothing."""
    from app.services.llm_parser import get_llm_parser

    urls = list(dict.fromkeys(u for u in theirs if u and u != ours))[:MAX_PHOTOS]
    mine, *others = await asyncio.gather(load(ours), *(load(u) for u in urls))
    found = {ours: PhotoMatch(same_photo=True)} if ours in theirs else {}
    loaded = [(u, d) for u, d in zip(urls, others) if d]
    if mine is None or not loaded:
        return found
    same = {u for u, d in loaded if await asyncio.to_thread(_identical, mine, d)}
    asked = [(u, d) for u, d in loaded if u not in same]
    groups = [asked[i:i + BATCH] for i in range(0, len(asked), BATCH)]
    parser = await get_llm_parser()
    answers = await asyncio.gather(*(parser.compare_photos(title, [mine, *(d for _, d in g)]) for g in groups))
    our_colour = next((a.root["0"].c for a in answers if a and "0" in a.root), "")
    if family(picked) and family(our_colour) and family(picked) != family(our_colour):
        return {}
    for group, answer in zip(groups, answers):
        for i, (u, _) in enumerate(group, 1):
            v = answer.root.get(str(i)) if answer else None
            found[u] = PhotoMatch(False, v.d if v else "?", v.c if v else "", our_colour)
    return found | {u: PhotoMatch(same_photo=True, our_colour=our_colour) for u in same}


def best(matches: list[PhotoMatch | None]) -> PhotoMatch | None:
    """A page shows several photos, one per colour it sells: the one that fits counts."""
    return min((m for m in matches if m), key=lambda m: {"same": 0, None: 3, "colour": 1, "design": 2}[m.verdict], default=None)


def data_url(jpeg: bytes) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()


def key_of(photos: list[bytes]) -> str:
    return hashlib.sha256(b"|".join(hashlib.sha256(p).digest() for p in photos)).hexdigest()


# ── What a photo changes about a result ──

_COLOUR_DOUBT = re.compile(r"^(?:colou?r\b.*|[A-Za-z][A-Za-z /-]* instead of [A-Za-z][A-Za-z /-]*)$", re.I)
_TWO_COLOURS = re.compile(r"(?:^|: )(.+?) (?:instead of|vs) (.+)$", re.I)
_NAME_DOUBT = re.compile(r"^(?:Name differs|Name adds|Likely the same|Matched by model name)", re.I)
_NOT_COLOUR = re.compile(r"instead of (?:new|used|refurbished|open box)$", re.I)


def only_name_doubted(quote: CompetitorQuote) -> bool:
    return bool(quote.variant_diff_badges) and all(_NAME_DOUBT.match(b) for b in quote.variant_diff_badges)


def _plainly_differ(badge: str) -> bool:
    """"White instead of Black" outweighs a photo, for a page can show one colour's photo while another is picked.
    "Olive instead of Green" may be two names for one colour, so there the photo decides."""
    two = _TWO_COLOURS.search(badge)
    a, b = (family(two.group(1)), family(two.group(2))) if two else ("", "")
    return bool(a and b and a != b)


def with_photo(quote: CompetitorQuote, match: PhotoMatch | None, shelf: str | None) -> CompetitorQuote:
    """The photo settles colour and design. It lifts doubts the title left; it never lifts one about size, memory or pack."""
    verdict = match.verdict if match else None
    if verdict is None or shelf in ("grocery", "beauty") and verdict != "same":
        return quote  # food packs change their print
    badges = list(quote.variant_diff_badges)
    if verdict == "same":
        # The R1 and the R1 SE+ share one body: a photo tells which shirt it is, not which gadget. For those the page
        # itself must have named the version, or the name must already fit.
        by_look = shelf in ("fashion", "home") or "picked_version" in quote.match_reasons
        left = []
        for b in badges:
            if re.match(r"colou?r and size not confirmed", b, re.I):
                left.append("Size not confirmed on this page")
            elif not (_NAME_DOUBT.match(b) and by_look or _COLOUR_DOUBT.match(b) and not _NOT_COLOUR.search(b) and not _plainly_differ(b)):
                left.append(b)
        changes = {"variant_diff_badges": left, "match_reasons": [*quote.match_reasons, "photo_match"]}
        if quote.store_bucket in ("unverified", "variant_mismatch"):
            real = [b for b in left if not re.match(r"(?:Price seen in|Open the store)", b)]
            if not real:
                changes["store_bucket"] = "unverified" if quote.price_unconfirmed else "exact_match"
        return quote.model_copy(update=changes)
    if verdict == "colour" and quote.merchant is None and quote.image_url and not _extract_marketing_colour(quote.title):
        # The page opens on one colour and may sell ours too: a doubt, not a difference
        return quote.model_copy(update={"store_bucket": "variant_mismatch" if quote.store_bucket == "variant_mismatch" else "unverified", "variant_diff_badges": [
            f"Photo shows {match.colour.lower()}", *(b for b in badges if not _COLOUR_DOUBT.match(b))]})
    if verdict == "colour" and match.our_colour and match.our_colour.lower() in (_extract_marketing_colour(quote.title) or "").lower():
        return quote  # the shop names our colour; a banner or a stock photo does not outweigh that
    if verdict == "colour":
        said = f"{match.colour.capitalize()}, not {match.our_colour}"
    elif shelf == "fashion":
        said = "The photo shows another design"
    else:
        return quote  # a phone photographed from the back is still that phone
    return quote.model_copy(update={"store_bucket": "variant_mismatch", "variant_diff_badges": [said, *(b for b in badges if not _COLOUR_DOUBT.match(b))]})
