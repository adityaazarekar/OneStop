"""Offer rules (import, approve) and the savings calculation. No model reads anything here."""
from __future__ import annotations

import hmac
import re
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.session import get_db
from app.fetch.stores import DbUsageStore
from app.models.offer_rule import OfferRuleRow
from app.pricing import offer_drafter
from app.pricing.savings import OfferRule, Savings, Wallet, best_savings, import_errors

router = APIRouter(prefix="/api/v1", tags=["savings"])
_CARD_NUMBER = re.compile(r"(?:\d[ -]?){12,19}")


def require_admin(x_admin_token: str = Header(default="")) -> None:
    """The API has no login, so changing rules needs ADMIN_TOKEN from .env. Unset means nobody can."""
    token = settings.admin_token
    if not token or not hmac.compare_digest(x_admin_token.encode(), token.encode()):
        raise HTTPException(401, "admin token required")


class Draft(BaseModel):
    rule: OfferRule
    page_text: str = Field(min_length=1, max_length=500_000)


class DraftRequest(BaseModel):
    source_url: str = Field(pattern=r"^https?://", max_length=2000)
    page_text: str | None = Field(default=None, max_length=500_000)  # leave out to read the link


class SavingsRequest(BaseModel):
    price: Decimal = Field(gt=0, le=10_000_000)
    store: str
    category: str | None = None
    wallet: Wallet = Field(default_factory=Wallet)


def _view(row: OfferRuleRow) -> dict:
    return {**row.data, "status": row.status}


def _store(row: OfferRuleRow, draft: Draft) -> None:
    errors = import_errors(draft.rule, draft.page_text)
    if errors:
        raise HTTPException(422, "; ".join(errors))
    row.status = "draft"  # whatever the caller sent: only the approve step approves
    row.valid_to = draft.rule.valid_to
    row.data = draft.rule.model_dump(mode="json")
    row.page_text = draft.page_text


async def _get(db: AsyncSession, rule_id: str) -> OfferRuleRow:
    row = await db.get(OfferRuleRow, rule_id)
    if row is None:
        raise HTTPException(404, "no such rule")
    return row


@router.get("/offer-rules")
async def list_rules(db: AsyncSession = Depends(get_db)) -> list[dict]:
    rows = (await db.execute(select(OfferRuleRow).order_by(OfferRuleRow.id))).scalars().all()
    return [_view(r) for r in rows]


@router.get("/offer-rules/{rule_id}/page", dependencies=[Depends(require_admin)])
async def saved_page(rule_id: str, db: AsyncSession = Depends(get_db)) -> dict:
    return {"page_text": (await _get(db, rule_id)).page_text}


@router.post("/offer-rules", dependencies=[Depends(require_admin)])
async def import_rule(draft: Draft, db: AsyncSession = Depends(get_db)) -> dict:
    if await db.get(OfferRuleRow, draft.rule.id):
        raise HTTPException(409, "a rule with this id exists; edit it instead")
    row = OfferRuleRow(id=draft.rule.id)
    _store(row, draft)
    db.add(row)
    await db.commit()
    return _view(row)


@router.post("/offer-rules/draft", dependencies=[Depends(require_admin)])
async def draft_from_terms(req: DraftRequest, db: AsyncSession = Depends(get_db)) -> dict:
    """A model drafts rules from an official terms page. They are stored as drafts and count only once approved."""
    import asyncio

    from app.services.live_terms_engine import _fast_http_tc_text_sync

    page = req.page_text or await asyncio.to_thread(_fast_http_tc_text_sync, req.source_url, 15.0)
    if not page:
        raise HTTPException(422, "could not read that page; paste its text instead")
    try:
        drafts, refused = await offer_drafter.draft_rules(page, req.source_url, usage=DbUsageStore(db))
    except offer_drafter.DraftingUnavailable as exc:
        raise HTTPException(503, str(exc))
    saved = []
    for rule in drafts:
        if await db.get(OfferRuleRow, rule.id):
            refused.append({"clause": rule.clause, "reason": f"already drafted as {rule.id}"})
            continue
        row = OfferRuleRow(id=rule.id)
        _store(row, Draft(rule=rule, page_text=page))
        db.add(row)
        saved.append(_view(row))
    await db.commit()
    return {"drafted": saved, "refused": refused}


@router.put("/offer-rules/{rule_id}", dependencies=[Depends(require_admin)])
async def edit_rule(rule_id: str, draft: Draft, db: AsyncSession = Depends(get_db)) -> dict:
    row = await _get(db, rule_id)
    if draft.rule.id != rule_id:
        raise HTTPException(422, "the rule id cannot change")
    _store(row, draft)
    await db.commit()
    return _view(row)


@router.post("/offer-rules/{rule_id}/{action}", dependencies=[Depends(require_admin)])
async def decide_rule(rule_id: str, action: Literal["approve", "reject", "suspend"],
                      db: AsyncSession = Depends(get_db)) -> dict:
    row = await _get(db, rule_id)
    if action == "approve":
        errors = import_errors(OfferRule(**row.data), row.page_text)
        if errors:
            raise HTTPException(422, "; ".join(errors))
    row.status = {"approve": "approved", "reject": "rejected", "suspend": "suspended"}[action]
    await db.commit()
    return _view(row)


@router.post("/savings", response_model=Savings)
async def savings(req: SavingsRequest, db: AsyncSession = Depends(get_db)) -> Savings:
    w = req.wallet
    words = [*w.memberships, *w.used, *(x for i in w.instruments for x in (i.bank, i.product))]
    if any(_CARD_NUMBER.search(x) for x in words):
        raise HTTPException(422, "remove the card number: the wallet takes bank and product names only")
    rows = (await db.execute(select(OfferRuleRow).where(OfferRuleRow.status.in_(("approved", "draft"))))).scalars().all()
    return best_savings(req.price, req.store, [OfferRule(**_view(r)) for r in rows], w, category=req.category)
