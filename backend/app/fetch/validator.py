"""One verdict for every fetched page: the real page, or a block, a rate limit, an empty shell or a network fault.

HTTP 200 does not mean the page is usable: bot walls and login walls are served with 200 too."""
from __future__ import annotations

import json
import re
from enum import Enum
from urllib.parse import urlparse

from app.fetch.guards import looks_like_challenge_page


class Outcome(str, Enum):
    SUCCESS = "success"
    SOFT_BAN = "soft_ban"  # 403/503 or an "access denied" page: try another IP or a stronger tier
    RATE_LIMITED = "rate_limited"  # 429: back off, never retry now
    CHALLENGE_REQUIRED = "challenge_required"  # captcha / JS challenge: a real browser may pass, a solver is never used
    PARSE_EMPTY = "parse_empty"  # empty or near-empty body: a JS shell, try the browser
    NETWORK_ERROR = "network_error"


BLOCKED = frozenset({Outcome.SOFT_BAN, Outcome.CHALLENGE_REQUIRED, Outcome.RATE_LIMITED})

# Seen near the top of bot walls. Real product pages do not open with these.
_CHALLENGE_MARKERS = (
    "enter the characters you see below",
    "type the characters",
    "verify you are a human",
    "checking your browser",
    "cf-browser-verification",
    "robot check",
    "enable javascript and cookies",
)
_BAN_MARKERS = ("access denied", "unusual traffic", "automated queries", "request blocked")
_LOGIN_MARKERS = ("<title>sign in", "<title>login", "<title>log in", "please log in to continue")
# Pages from this host and path always contain this element; a page without it is a decoy.
_PAGE_ANCHORS = (("amazon.in", "/dp/", "productTitle"),)

_HEAD_CHARS = 8_000
_SMALL_PAGE_BYTES = 120_000  # big JS bundles mention "captcha" in code, so only scan smaller pages for it
_MIN_BODY_CHARS = 500


def _sells_own_asin(path: str, text: str) -> bool:
    """Amazon Pharmacy has another layout, but its structured data still prices the product of this address."""
    asin = re.search(r"/dp/([A-Z0-9]{10})", path)
    return bool(asin and re.search(rf'"asin"\s*:\s*"{asin[1]}"\s*,\s*"price"\s*:\s*\d', text))


def validate(status: int, body: str | None, url: str, *, kind: str = "html", error: str | None = None) -> Outcome:
    if error:
        return Outcome.NETWORK_ERROR
    if status == 429:
        return Outcome.RATE_LIMITED
    text = body or ""
    if status in (403, 503):
        return Outcome.CHALLENGE_REQUIRED if looks_like_challenge_page(text) else Outcome.SOFT_BAN
    if status in (404, 410):
        return Outcome.PARSE_EMPTY
    if status >= 500 or status == 0:
        return Outcome.NETWORK_ERROR
    if status >= 400:
        return Outcome.SOFT_BAN
    if kind == "json":
        try:
            json.loads(text)
        except ValueError:
            return Outcome.CHALLENGE_REQUIRED if looks_like_challenge_page(text) else Outcome.PARSE_EMPTY
        return Outcome.SUCCESS
    if len(text) < _MIN_BODY_CHARS:
        return Outcome.PARSE_EMPTY
    if looks_like_challenge_page(text):
        return Outcome.CHALLENGE_REQUIRED
    head = text[:_HEAD_CHARS].lower()
    if any(m in head for m in _CHALLENGE_MARKERS):
        return Outcome.CHALLENGE_REQUIRED
    if any(m in head for m in _BAN_MARKERS) or any(m in head for m in _LOGIN_MARKERS):
        return Outcome.SOFT_BAN
    if len(text) < _SMALL_PAGE_BYTES and "captcha" in text.lower():
        return Outcome.CHALLENGE_REQUIRED
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    for anchor_host, path_part, anchor in _PAGE_ANCHORS:
        if (host == anchor_host or host.endswith("." + anchor_host)) and path_part in parsed.path and anchor not in text \
                and not _sells_own_asin(parsed.path, text):
            return Outcome.SOFT_BAN
    return Outcome.SUCCESS
