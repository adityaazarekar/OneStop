"""A model reads an official terms page and drafts offer rules. Drafts never count toward a price.

Every draft must pass the same import checks as a hand-written rule (`savings.import_errors`): the clause
is copied word for word from the page, and every number is written in that clause. The expiry must be
quoted from the page too. Whatever passes is stored as a draft; only a person's approval makes it count."""
from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import date, datetime, timezone
from typing import Any, Awaitable, Callable

from pydantic import ValidationError

from app.config import settings
from app.pricing.savings import IST, OfferRule, import_errors

logger = logging.getLogger(__name__)

PROVIDER = "llm_offer_draft"
MAX_PAGE_CHARS = 30_000  # shortcut: longer terms pages are cut here; split the page if a clause is past it
_CACHE: dict[str, tuple[list[OfferRule], list[dict[str, str]]]] = {}  # shortcut: per process, lost on restart

ModelCall = Callable[[str], Awaitable[tuple[str, int]]]


class DraftingUnavailable(RuntimeError):
    pass


PROMPT = """You read the official terms of bank, card, UPI and store offers for Indian online shopping.
List every offer on the page below. Copy text word for word; never reword, round or guess.

Return JSON: {{"offers": [ {{
  "leg": "checkout" (paying for the product) or "voucher" (buying a gift voucher of the store),
  "kind": one of instant_percent, instant_flat, cashback_percent, cashback_flat, points, voucher_back_flat,
  "value": the rate or amount, a number as written,
  "cap": the maximum discount if the page states one, else null,
  "cap_period": "order", "month" or "quarter" (how often the cap resets; "order" if not stated),
  "min_spend": the minimum transaction if stated, else 0,
  "bank": the bank or issuer name, or null,
  "product": the card or app name if only one card or app qualifies, else null,
  "instrument_type": "credit_card", "debit_card", "upi" or null,
  "stores": store keys it applies to, from: amazon_in, flipkart, croma, reliance_digital, vijaysales, tatacliq, jiomart, myntra, nykaa,
  "membership": a membership the offer needs (for example a paid store membership), or null,
  "emi_only": true only if the offer is for EMI transactions only,
  "fee": a fee the shopper pays to use the offer, else 0,
  "denominations": voucher face values, only for voucher offers,
  "points_per": rupees spent per point award, only for points offers,
  "point_value": rupee value of one point only if the page states it, else null,
  "excluded_categories": product categories the page excludes,
  "stacks_with": ["voucher"] and/or ["card_offer"] only if the page says it can be combined with them, else [],
  "clause": the shortest run of text that states the rate, the cap and the minimum together, copied exactly
            (on a table page, copy from the rate cell through the minimum cell),
  "valid_from": "YYYY-MM-DD" or null, "valid_to": "YYYY-MM-DD",
  "expiry_quote": the text that states the end date, copied exactly
}} ] }}
Leave out any offer whose rate itself is "up to", or that is only valid with another product.

Page ({source_url}):
<<<
{page}
>>>"""


def rule_id(source_url: str, bank: str | None, clause: str) -> str:
    digest = hashlib.sha256(f"{source_url}|{clause}".encode()).hexdigest()[:10]
    return f"{re.sub(r'[^a-z0-9]+', '-', (bank or 'offer').lower()).strip('-')[:40]}-{digest}"


def _expiry_problem(quote: str, valid_to: date, page: str) -> str | None:
    if not quote or " ".join(quote.split()) not in page:
        return "the expiry is not quoted from the page"
    low = quote.lower()
    month = valid_to.strftime("%B").lower()
    named = month[:3] in low and re.search(rf"\b0?{valid_to.day}(?:st|nd|rd|th)?\b", low) and str(valid_to.year) in low
    numeric = re.search(rf"\b0?{valid_to.day}[/.-]0?{valid_to.month}[/.-](?:{valid_to.year}|{valid_to.year % 100})\b", low)
    if not (named or numeric):
        return f"the expiry quote does not state {valid_to.isoformat()}"
    return None


async def _call_model(prompt: str) -> tuple[str, int]:
    from openai import AsyncOpenAI

    direct = settings.offer_draft_model.startswith("gemini")
    client = AsyncOpenAI(
        base_url="https://generativelanguage.googleapis.com/v1beta/openai/" if direct else "https://openrouter.ai/api/v1",
        api_key=settings.gemini_api_key if direct else settings.openrouter_api_key,
        timeout=90.0, max_retries=0)  # no retry loops on paid calls
    resp = await client.chat.completions.create(
        model=settings.offer_draft_model,
        messages=[{"role": "user", "content": prompt}],
        response_format={"type": "json_object"},
        temperature=0,
        max_tokens=6000,
    )
    return resp.choices[0].message.content or "", int(getattr(resp.usage, "total_tokens", 0) or 0)


async def draft_rules(page_text: str, source_url: str, *, usage: Any,
                      call: ModelCall | None = None) -> tuple[list[OfferRule], list[dict[str, str]]]:
    """Draft rules from `page_text`. Returns (drafts that pass every check, refused offers with the reason)."""
    key = settings.gemini_api_key if settings.offer_draft_model.startswith("gemini") else settings.openrouter_api_key
    if not settings.offer_drafting_enabled or not (call or key):
        raise DraftingUnavailable("offer drafting is off: set OFFER_DRAFTING_ENABLED=true and the model's API key")
    page = " ".join(page_text.split())[:MAX_PAGE_CHARS]
    key = hashlib.sha256(f"{source_url}|{page}".encode()).hexdigest()
    if key in _CACHE:
        return _CACHE[key]
    calls, _ = await usage.today(PROVIDER)
    if calls >= settings.offer_drafts_daily_cap:
        raise DraftingUnavailable(f"daily cap of {settings.offer_drafts_daily_cap} drafting calls reached")

    try:
        text, tokens = await (call or _call_model)(PROMPT.format(source_url=source_url, page=page))
    except Exception as exc:  # out of credit, retired model, timeout: say so, never retry
        await usage.add(PROVIDER, 0)
        raise DraftingUnavailable(f"the model call failed ({type(exc).__name__}): {str(exc)[:200]}") from exc
    await usage.add(PROVIDER, tokens)
    logger.info("offer draft: %s tokens for %s", tokens, source_url)

    try:
        offers = json.loads(text)["offers"]
        assert isinstance(offers, list)
    except Exception:
        return [], [{"clause": "", "reason": "the model's answer could not be read"}]

    today = datetime.now(timezone.utc).astimezone(IST).date()
    drafts: list[OfferRule] = []
    refused: list[dict[str, str]] = []
    for raw in offers:
        if not isinstance(raw, dict):
            continue
        clause = " ".join(str(raw.get("clause") or "").split())
        fields = {k: v for k, v in raw.items() if k in OfferRule.model_fields and v is not None}
        for k in ("stores", "excluded_categories", "stacks_with", "denominations"):
            if isinstance(fields.get(k), (str, int, float)):  # models often send one value for a list
                fields[k] = [fields[k]] if fields[k] != "" else []
        fields.update(id=rule_id(source_url, raw.get("bank"), clause), clause=clause, source_url=source_url,
                      status="draft", valid_from=raw.get("valid_from") or today.isoformat())
        try:
            rule = OfferRule(**fields)
        except ValidationError as exc:
            refused.append({"clause": clause, "reason": "; ".join(
                f"{'.'.join(map(str, e['loc'])) or 'rule'}: {e['msg']}" for e in exc.errors())})
            continue
        errors = import_errors(rule, page)
        if problem := _expiry_problem(str(raw.get("expiry_quote") or ""), rule.valid_to, page):
            errors.append(problem)
        if errors:
            refused.append({"clause": clause, "reason": "; ".join(errors)})
        else:
            drafts.append(rule)
    _CACHE[key] = (drafts, refused)
    return drafts, refused
