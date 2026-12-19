"""Phase 4 savings (docs/PLAN_PHASE1_4.md, cases S1-S19, G1-G10, P1-P3).

Every bank, rate and amount here is a made-up fixture, not a real offer."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.config import settings
from app.db.session import get_db
from app.main import app
from app.models.offer_rule import OfferRuleRow
from app.pricing.offers import VersionedOfferRule, evaluate_offers_five_gates
from app.pricing.savings import Instrument, OfferRule, Wallet, best_savings, import_errors

TODAY = date(2026, 6, 15)
D = Decimal
BANK_A = Instrument(bank="Bank A", product="Card", type="credit_card")
BANK_B = Instrument(bank="Bank B", product="Card", type="credit_card")


def rule(**kw) -> OfferRule:
    base = dict(id="r", leg="checkout", kind="instant_percent", value=D(10), stores=["shop"], status="approved",
                source_url="https://bank.example/terms", clause="10% off", valid_from=date(2026, 1, 1),
                valid_to=date(2026, 12, 31))
    return OfferRule(**{**base, **kw})


def R1(**kw):
    return rule(**{**dict(id="R1", bank="Bank A", value=D(10), cap=D(1500), min_spend=D(20000),
                          clause="10% instant discount up to Rs 1,500 on a minimum of Rs 20,000"), **kw})


def R2(**kw):
    return rule(**{**dict(id="R2", bank="Bank B", kind="cashback_percent", value=D(5), cap=D(1000),
                          cap_period="month", clause="5% cashback, maximum Rs 1,000 a month"), **kw})


def V1(**kw):
    return rule(**{**dict(id="V1", leg="voucher", bank="Bank A", value=D(3), denominations=[1000, 5000, 10000],
                          clause="3% off vouchers of 1,000, 5,000 and 10,000 when bought with Bank A"), **kw})


def run(price, rules, *instruments, **kw):
    wallet = kw.pop("wallet", None) or Wallet(instruments=list(instruments), **{
        k: kw.pop(k) for k in ("memberships", "used", "emi") if k in kw})
    return best_savings(D(price), "shop", rules, wallet, today=kw.pop("today", TODAY), **kw)


# ── Arithmetic ──

def test_s1_no_rule_no_saving():
    r = run(50000, [], BANK_A)
    assert r.pay_now == 50000 and r.effective == 50000 and r.savings == []


@pytest.mark.parametrize("price,pay", [(50000, 48500), (19999, 19999), (20000, 18500)])
def test_s2_s3_minimum_and_cap(price, pay):
    assert run(price, [R1()], BANK_A).pay_now == pay


def test_s4_without_minimum():
    assert run(12000, [R1(min_spend=D(0), clause="10% off up to Rs 1,500")], BANK_A).pay_now == 10800


def test_s5_card_not_owned_is_listed_apart():
    r = run(50000, [R1()], BANK_B)
    assert r.pay_now == 50000 and r.savings == []
    assert [x.rule_id for x in r.locked] == ["R1"] and "do not have" in r.locked[0].reason


@pytest.mark.parametrize("used,pay", [(1000, 49500), (1500, 50000)])
def test_s6_monthly_cap_already_used(used, pay):
    assert run(50000, [R1(cap_period="month")], BANK_A, used={"R1": D(used)}).pay_now == pay


def test_s7_cashback_is_not_paid_now():
    r = run(50000, [R2()], BANK_B)
    assert (r.pay_now, r.back_later.cashback, r.effective) == (50000, 1000, 49000)


def test_s8_points_without_a_stated_value():
    r = run(50000, [rule(id="P", bank="Bank A", kind="points", value=D(4), points_per=D(100),
                         clause="4 reward points per Rs 100")], BANK_A)
    assert r.back_later.points == 2000 and r.effective == 50000


@pytest.mark.parametrize("price,pay", [(50000, 48500), (52499, 50939)])
def test_s9_s10_voucher_then_checkout(price, pay):
    r = run(price, [V1()], BANK_A)
    assert r.pay_now == pay and len(r.steps) == 2


def test_s11_silence_means_no_combining():
    r = run(52499, [V1(), R1()], BANK_A)
    assert r.pay_now == 50939 and [s.rule_id for s in r.savings] == ["V1"]


def test_s12_combined_when_both_terms_allow():
    r = run(52499, [V1(stacks_with=["card_offer"]), R1(stacks_with=["voucher"])], BANK_A)
    assert r.pay_now == 50039 and {s.rule_id for s in r.savings} == {"V1", "R1"}
    assert "32000" in r.steps[0] and "31040" in r.steps[0]


def test_s13_tie_goes_to_fewer_steps():
    r = run(50000, [V1(), R1()], BANK_A)
    assert r.pay_now == 48500 and [s.rule_id for s in r.savings] == ["R1"]


def test_s14_card_beats_voucher():
    assert run(30000, [R1(), V1()], BANK_A).pay_now == 28500


def test_s15_voucher_monthly_limit():
    assert run(50000, [V1(monthly_purchase_limit=D(10000))], BANK_A).pay_now == 49700


def test_s16_voucher_fee():
    assert run(10000, [V1(fee=D(100))], BANK_A).pay_now == 9800


def test_s17_remainder_below_card_minimum():
    r = run(20499, [V1(stacks_with=["card_offer"], monthly_purchase_limit=D(20000)),
                    R1(stacks_with=["voucher"])], BANK_A)
    paid_by_voucher_path = [s for s in r.savings if s.rule_id == "V1"]
    assert not (paid_by_voucher_path and any(s.rule_id == "R1" for s in r.savings))


def test_s18_membership():
    locked = run(50000, [R1(membership="M")], BANK_A)
    assert locked.pay_now == 50000 and "M" in locked.locked[0].reason
    assert run(50000, [R1(membership="M")], BANK_A, memberships=["M"]).pay_now == 48500


def test_s19_emi():
    emi = R1(emi_only=True)
    assert run(50000, [emi], BANK_A).pay_now == 50000
    r = run(50000, [R1(emi_only=True, fee=D(2000))], BANK_A, emi=True)
    assert r.pay_now == 50000 and r.savings == []


# ── Rules that must not count ──

@pytest.mark.parametrize("status", ["draft", "rejected", "suspended"])
def test_g1_only_approved_rules(status):
    assert run(50000, [R1(status=status)], BANK_A).pay_now == 50000


def test_g2_expiry_is_inclusive_and_india_time():
    assert run(50000, [R1(valid_to=TODAY - timedelta(days=1))], BANK_A).pay_now == 50000
    assert run(50000, [R1(valid_to=TODAY)], BANK_A).pay_now == 48500
    # 19:00 UTC on 31 Dec is already 1 January in India
    late = datetime(2026, 12, 31, 19, 0, tzinfo=timezone.utc)
    assert best_savings(D(50000), "shop", [R1()], Wallet(instruments=[BANK_A]), now=late).pay_now == 50000


def test_g3_valid_to_is_required():
    with pytest.raises(ValueError):
        rule(valid_to=None)
    assert not OfferRuleRow.__table__.c.valid_to.nullable


PAGE = "Offer terms. 10% instant discount up to Rs 1,500 on a minimum of Rs 20,000. Valid on phones."


def test_g4_clause_must_be_on_the_page():
    assert import_errors(R1(), PAGE) == []
    assert any("not in the saved page" in e for e in import_errors(R1(clause="20% off everything"), PAGE))


@pytest.mark.parametrize("kw", [dict(value=D(15)), dict(cap=D(2500)), dict(min_spend=D(10000)), dict(fee=D(99))])
def test_g5_numbers_must_be_in_the_clause(kw):
    assert import_errors(R1(**kw), PAGE)


def test_g6_up_to_rate_refused_up_to_cap_accepted():
    assert import_errors(rule(clause="up to 10% off"), "up to 10% off")
    ok = "10% off up to 1,500"
    assert import_errors(rule(clause=ok, cap=D(1500)), ok) == []
    assert import_errors(rule(clause=ok, cap=None), ok)          # leaving the cap out would overstate


def test_g6_same_rule_in_the_old_engine():
    now = datetime(2026, 6, 15, tzinfo=timezone.utc)
    r = VersionedOfferRule(rule_id="x", bank="A", instrument_id="a", discount_kind="instant_percent", value=D(10),
                           max_discount_cap=D(1500), valid_from=now, valid_to=now, source_url="u",
                           raw_terms_span="10% off up to Rs 1,500", human_approved=True)
    assert evaluate_offers_five_gates(D(50000), [r], owned_instruments={"a"}, now=now).instant_discount == 1500


def test_g7_cross_sell_refused():
    text = "10% off when you bundle with a case"
    assert import_errors(rule(clause=text), text)


def test_g9_store_not_accepted():
    assert run(50000, [R1(stores=["elsewhere"]), V1(stores=["elsewhere"])], BANK_A).pay_now == 50000


def test_g10_excluded_or_unknown_category():
    r = R1(excluded_categories=["phones"])
    assert run(50000, [r], BANK_A, category="phones").pay_now == 50000
    assert run(50000, [r], BANK_A).pay_now == 50000
    assert run(50000, [r], BANK_A, category="laptops").pay_now == 48500


def test_p3_every_saving_has_its_proof():
    r = run(52499, [V1(stacks_with=["card_offer"]), R1(stacks_with=["voucher"])], BANK_A)
    assert r.savings and all(s.source_url and s.clause and s.valid_to for s in r.savings)


# ── API, approval and safety ──

@pytest.fixture
def client(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    created = []

    async def _db():
        if not created:
            async with engine.begin() as conn:
                await conn.run_sync(OfferRuleRow.__table__.create)
            created.append(True)
        async with factory() as s:
            yield s

    app.dependency_overrides[get_db] = _db
    monkeypatch.setattr(settings, "admin_token", "t0ken")
    yield TestClient(app)
    app.dependency_overrides.pop(get_db)


ADMIN = {"X-Admin-Token": "t0ken"}


def _draft():
    return {"rule": R1(status="approved", valid_from=date(2020, 1, 1), valid_to=date(2099, 1, 1)).model_dump(mode="json"),
            "page_text": PAGE}


def _pay(client):
    body = {"price": "50000", "store": "shop", "wallet": {"instruments": [BANK_A.model_dump()]}}
    return Decimal(client.post("/api/v1/savings", json=body).json()["pay_now"])


def test_p1_and_g8_approval_flow(client, monkeypatch):
    assert client.post("/api/v1/offer-rules", json=_draft()).status_code == 401
    assert client.post("/api/v1/offer-rules", json=_draft(), headers=ADMIN).status_code == 200
    assert _pay(client) == 50000                                 # imported as a draft, whatever it claimed
    assert client.post("/api/v1/offer-rules/R1/approve").status_code == 401
    assert client.post("/api/v1/offer-rules/R1/approve", headers=ADMIN).status_code == 200
    assert _pay(client) == 48500
    edited = client.put("/api/v1/offer-rules/R1", json=_draft(), headers=ADMIN)
    assert edited.status_code == 200 and edited.json()["status"] == "draft"
    assert _pay(client) == 50000
    monkeypatch.setattr(settings, "admin_token", "")             # no token configured: nobody can approve
    assert client.post("/api/v1/offer-rules/R1/approve", headers={"X-Admin-Token": ""}).status_code == 401


def test_g4_import_refused_over_the_api(client):
    body = _draft()
    body["page_text"] = "something else"
    r = client.post("/api/v1/offer-rules", json=body, headers=ADMIN)
    assert r.status_code == 422 and "not in the saved page" in r.text


@pytest.mark.parametrize("wallet", [
    {"instruments": [{"bank": "HDFC", "product": "4111 1111 1111 1111", "type": "credit_card"}]},
    {"instruments": [], "memberships": ["5500-0000-0000-0004"]},
])
def test_p2_card_number_refused_and_not_echoed(client, caplog, wallet):
    r = client.post("/api/v1/savings", json={"price": "1", "store": "shop", "wallet": wallet})
    assert r.status_code == 422
    for digits in ("4111", "5500"):
        assert digits not in r.text and digits not in caplog.text


def test_page_offers_are_not_counted():
    from app.api.v1.routes import _counted_live_offers
    from app.schemas.extraction import LiveOfferRaw

    offers = [LiveOfferRaw(title="t", offer_type="bank", raw_text="10% off", discount_amount=500),
              LiveOfferRaw(title="t", offer_type="coupon", raw_text="Rs 100 coupon", discount_amount=100),
              LiveOfferRaw(title="t", offer_type="fee", raw_text="Protect fee", discount_amount=29)]
    assert [o.offer_type for o in _counted_live_offers(offers)] == ["fee"]
