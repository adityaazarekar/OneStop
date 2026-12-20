"""Workstream 3: Versioned Reward-Program Registry (`backend/app/pricing/rewards_registry.py`).

Models Layer B (card-intrinsic rewards) and official redemption valuations for every card
in `credit_cards_catalog` plus popular Indian reward/coin/mile programs (YES POP, CRED,
StanC Ultimate, Air India / airline transfer miles).

Rules:
- All earn math uses exact integer floor to the card's earn unit:
    e.g. 5 RP per ₹150 on ₹1,30,900 -> floor(130900 / 150) * 5 = 4,360 RP
    e.g. 10 coins per ₹100 on ₹1,30,900 -> floor(130900 / 100) * 10 = 13,090 coins
- Every redemption option carries conservative / typical / best-case INR value per unit,
  conditions, minimum redemption/fee notes, source URL, `last_verified` date, and
  explicit `is_estimate` flag.
- Store-wallet cashback (e.g. Amazon Pay balance) is flagged with `merchant_locked="amazon_in"`
  and labeled with its liquidity restriction rather than treated identically to statement credit.
- Airline mile valuation is explicitly labeled as an estimate and accepts a user-editable
  `inr_per_mile_override`.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal, ROUND_DOWN
from typing import Literal

from pydantic import BaseModel, Field

RedemptionPreference = Literal["conservative", "typical", "best", "cash", "vouchers", "travel", "miles"]
MerchantLock = str | None  # e.g. "amazon_in" for Amazon Pay balance

ZERO = Decimal("0")
RUPEE = Decimal("1")


def floor_inr(val: Decimal) -> Decimal:
    return max(ZERO, val.quantize(RUPEE, rounding=ROUND_DOWN))


class RedemptionOption(BaseModel):
    option_id: str  # cash | vouchers | catalogue | travel | miles
    label: str  # "Statement credit / Cash", "Gift vouchers", "SmartBuy travel", etc.
    inr_per_unit: Decimal
    tier: Literal["conservative", "typical", "best"]
    condition: str
    transfer_ratio: str | None = None
    min_units: int | None = None
    redemption_fee_inr: Decimal = ZERO
    merchant_locked: MerchantLock = None
    is_estimate: bool = False


class MerchantEarnOverride(BaseModel):
    retailers: tuple[str, ...]
    earn_units_per_step: Decimal | None = None  # for points/coins
    cashback_pct: Decimal | None = None  # for direct cashback / wallet balance
    requires_membership: str | None = None
    fallback_cashback_pct: Decimal | None = None  # e.g. 3% non-Prime on Amazon Pay ICICI
    monthly_cap_inr: Decimal | None = None
    note: str = ""


class RewardProgram(BaseModel):
    program_id: str
    card_name: str  # Canonical display name matching credit_cards_catalog where applicable
    match_aliases: tuple[str, ...] = ()
    bank_name: str
    card_network: str = "visa"  # visa | mastercard | amex | rupay | diners
    card_type: Literal["credit_card", "debit_card"] = "credit_card"
    unit_name: str  # "reward points", "cashback", "POPcoins", "CRED points", "EDGE Miles", "MR points"
    is_guaranteed_cash: bool = False  # True ONLY for bank statement credit cashback
    merchant_locked: MerchantLock = None  # e.g. "amazon_in" for Amazon Pay balance
    liquidity_note: str | None = None
    spend_unit_inr: Decimal = Decimal("100")  # floor(price / spend_unit_inr) * earn_units_per_step
    earn_units_per_step: Decimal = ZERO  # For points/coins/miles
    base_cashback_pct: Decimal = ZERO  # For direct % cashback cards
    monthly_cap_inr: Decimal | None = None
    monthly_cap_units: int | None = None
    merchant_overrides: list[MerchantEarnOverride] = Field(default_factory=list)
    redemption_options: list[RedemptionOption] = Field(default_factory=list)
    best_use_summary: str = ""
    source_url: str
    last_verified: date = date(2026, 12, 20)
    version: str = "2026.12.1"
    is_estimate: bool = False
    devaluation_note: str | None = None


class RewardEarnResult(BaseModel):
    program_id: str
    card_name: str
    bank_name: str
    card_network: str
    unit_name: str
    is_guaranteed_cash: bool
    merchant_locked: MerchantLock = None
    liquidity_note: str | None = None
    # Earn math
    units_earned: int = 0  # points/coins/miles count (0 for pure cashback INR cards)
    guaranteed_cash_inr: Decimal = ZERO  # bank statement credit OR wallet cashback separated below
    wallet_cashback_inr: Decimal = ZERO  # merchant-locked balance (e.g. Amazon Pay balance)
    # Alternate condition (e.g. non-Prime Amazon Pay ICICI 3%)
    condition_assumed: str | None = None
    alternate_condition_label: str | None = None
    alternate_amount_inr: Decimal | None = None
    cap_applied: bool = False
    cap_note: str | None = None
    # 3-tier redemption valuations (for points/coins/miles)
    conservative_value_inr: Decimal = ZERO
    typical_value_inr: Decimal = ZERO
    best_case_value_inr: Decimal = ZERO
    selected_preference: str = "typical"
    selected_estimated_inr: Decimal = ZERO
    redemption_breakdown: list[dict] = Field(default_factory=list)
    best_use_reason: str = ""
    formula: str
    source_url: str
    last_verified: str
    is_estimate: bool = False
    devaluation_note: str | None = None


REWARD_PROGRAMS: tuple[RewardProgram, ...] = (
    # ── 1. ICICI Amazon Pay ──
    RewardProgram(
        program_id="icici_amazon_pay",
        card_name="ICICI Amazon Pay",
        match_aliases=("amazon pay icici", "icici amazon pay", "amazon pay icici bank credit card"),
        bank_name="ICICI",
        card_network="visa",
        unit_name="Amazon Pay balance",
        is_guaranteed_cash=False,  # Store-wallet locked — NOT identical to bank statement credit
        merchant_locked="amazon_in",
        liquidity_note="Spendable only on Amazon.in / Amazon Pay merchants (not withdrawable as bank cash).",
        spend_unit_inr=Decimal("100"),
        base_cashback_pct=Decimal("1"),
        merchant_overrides=[
            MerchantEarnOverride(
                retailers=("amazon_in", "amazon"),
                cashback_pct=Decimal("5"),
                requires_membership="Amazon Prime",
                fallback_cashback_pct=Decimal("3"),
                note="5% for Prime members, 3% for non-Prime members, credited as Amazon Pay balance.",
            )
        ],
        redemption_options=[
            RedemptionOption(
                option_id="cash",
                label="Amazon Pay balance",
                inr_per_unit=Decimal("1"),
                tier="typical",
                condition="Auto-credited after statement cycle; usable only on Amazon Pay",
                merchant_locked="amazon_in",
            )
        ],
        best_use_summary="Use directly on Amazon.in (Prime required for 5%). Store-wallet balance, not bank cash.",
        source_url="https://www.amazon.in/cbcc/marketpage",
        last_verified=date(2026, 12, 20),
    ),
    # ── 2. SBI Cashback ──
    RewardProgram(
        program_id="sbi_cashback",
        card_name="SBI Cashback",
        match_aliases=("sbi cashback", "cashback sbi card"),
        bank_name="SBI",
        card_network="visa",
        unit_name="cashback",
        is_guaranteed_cash=True,
        spend_unit_inr=Decimal("100"),
        base_cashback_pct=Decimal("5"),
        monthly_cap_inr=Decimal("5000"),
        redemption_options=[
            RedemptionOption(
                option_id="cash",
                label="Statement credit",
                inr_per_unit=Decimal("1"),
                tier="typical",
                condition="Auto-credited to card statement within 2 working days of bill generation",
            )
        ],
        best_use_summary="Auto statement credit (5% online on almost all Indian stores, capped ₹5,000/month).",
        source_url="https://www.sbicard.com/en/personal/credit-cards/rewards/cashback-sbi-card.page",
        last_verified=date(2026, 12, 20),
        devaluation_note="Excluded categories: rent, fuel, jewellery, insurance, wallets, utilities, education, govt. Instant bank discounts usually exclude SBI Cashback.",
    ),
    # ── 3. HDFC Infinia ──
    RewardProgram(
        program_id="hdfc_infinia",
        card_name="HDFC Infinia",
        match_aliases=("hdfc infinia", "infinia", "infinia metal", "hdfc diners club black"),
        bank_name="HDFC",
        card_network="visa",
        unit_name="reward points",
        is_guaranteed_cash=False,
        spend_unit_inr=Decimal("150"),
        earn_units_per_step=Decimal("5"),
        redemption_options=[
            RedemptionOption(
                option_id="cash",
                label="Statement credit",
                inr_per_unit=Decimal("0.30"),
                tier="conservative",
                condition="Worst common option — avoid redeeming Infinia points for cash",
                redemption_fee_inr=Decimal("99"),
            ),
            RedemptionOption(
                option_id="vouchers",
                label="Product catalogue / vouchers",
                inr_per_unit=Decimal("0.50"),
                tier="typical",
                condition="SmartBuy catalogue & select vouchers (Apple/Amazon capped lower)",
            ),
            RedemptionOption(
                option_id="travel",
                label="SmartBuy flights / hotels / Apple Imagine",
                inr_per_unit=Decimal("1.00"),
                tier="best",
                condition="Up to 70% of booking value via SmartBuy portal; monthly redemption cap applies",
            ),
        ],
        best_use_summary="Best use: SmartBuy travel / Imagine (₹1/pt). Never redeem as statement credit (₹0.30/pt).",
        source_url="https://www.hdfcbank.com/personal/pay/cards/credit-cards/infinia-credit-card",
        last_verified=date(2026, 12, 20),
        devaluation_note="SmartBuy travel redemption capped at 70% of ticket value; ₹99 + GST fee per redemption.",
    ),
    # ── 4. HDFC Regalia Gold ──
    RewardProgram(
        program_id="hdfc_regalia_gold",
        card_name="HDFC Regalia Gold",
        match_aliases=("regalia gold", "hdfc regalia gold"),
        bank_name="HDFC",
        card_network="visa",
        unit_name="reward points",
        spend_unit_inr=Decimal("150"),
        earn_units_per_step=Decimal("4"),
        redemption_options=[
            RedemptionOption(option_id="cash", label="Statement credit", inr_per_unit=Decimal("0.20"), tier="conservative", condition="Lowest value cash redemption", redemption_fee_inr=Decimal("99")),
            RedemptionOption(option_id="vouchers", label="Exclusive Gold Catalogue", inr_per_unit=Decimal("0.50"), tier="typical", condition="Partner brand vouchers (Marks & Spencer, Reliance Digital, Myntra, Nykaa)"),
            RedemptionOption(option_id="travel", label="SmartBuy flights / hotels", inr_per_unit=Decimal("0.50"), tier="best", condition="Redeem up to 70% via SmartBuy travel portal", transfer_ratio="2 RP = 1 partner mile (select partners)"),
        ],
        best_use_summary="Best use: Gold Catalogue vouchers or SmartBuy flights (₹0.50/pt).",
        source_url="https://www.hdfcbank.com/personal/pay/cards/credit-cards/regalia-gold-credit-card",
        last_verified=date(2026, 12, 20),
    ),
    # ── 5. HDFC Millennia ──
    RewardProgram(
        program_id="hdfc_millennia",
        card_name="HDFC Millennia",
        match_aliases=("hdfc millennia", "millennia"),
        bank_name="HDFC",
        card_network="mastercard",
        unit_name="CashPoints",
        is_guaranteed_cash=True,
        spend_unit_inr=Decimal("100"),
        base_cashback_pct=Decimal("1"),
        merchant_overrides=[
            MerchantEarnOverride(
                retailers=("amazon_in", "amazon", "flipkart", "myntra", "tatacliq"),
                cashback_pct=Decimal("5"),
                monthly_cap_inr=Decimal("1000"),
                note="5% CashPoints on partner merchants (Amazon, Flipkart, Myntra, Tata CLiQ), capped ₹1,000/month.",
            )
        ],
        redemption_options=[
            RedemptionOption(option_id="cash", label="Statement credit", inr_per_unit=Decimal("1.00"), tier="typical", condition="1 CashPoint = ₹1 (₹50 + GST fee on statement redemption)", redemption_fee_inr=Decimal("50")),
            RedemptionOption(option_id="vouchers", label="SmartBuy vouchers", inr_per_unit=Decimal("0.30"), tier="conservative", condition="Lower catalogue value — prefer statement credit"),
        ],
        best_use_summary="Best use: statement credit (₹1/pt, minus ₹50 fee), though 5% partner bonus caps at ₹1,000/month.",
        source_url="https://www.hdfcbank.com/personal/pay/cards/credit-cards/millennia-credit-card",
        last_verified=date(2026, 12, 20),
        devaluation_note="5% merchant cashback capped at ₹1,000 per billing cycle; ₹50+GST fee per statement credit redemption.",
    ),
    # ── 6. Axis Flipkart ──
    RewardProgram(
        program_id="axis_flipkart",
        card_name="Axis Flipkart",
        match_aliases=("flipkart axis", "axis flipkart", "flipkart axis bank credit card"),
        bank_name="Axis",
        card_network="visa",
        unit_name="cashback",
        is_guaranteed_cash=True,
        spend_unit_inr=Decimal("100"),
        base_cashback_pct=Decimal("1"),
        merchant_overrides=[
            MerchantEarnOverride(
                retailers=("flipkart",),
                cashback_pct=Decimal("5"),
                note="5% unlimited cashback on Flipkart as statement credit (per quarterly cap check on T&C).",
            ),
            MerchantEarnOverride(
                retailers=("myntra",),
                cashback_pct=Decimal("7.5"),
                note="7.5% on Myntra (check quarterly cap in Axis T&C).",
            ),
        ],
        redemption_options=[
            RedemptionOption(option_id="cash", label="Statement credit", inr_per_unit=Decimal("1"), tier="typical", condition="Direct credit to card statement in next billing cycle"),
        ],
        best_use_summary="Auto statement credit (5% on Flipkart, 1% elsewhere).",
        source_url="https://www.axisbank.com/retail/cards/credit-card/flipkart-axisbank-credit-card",
        last_verified=date(2026, 12, 20),
        devaluation_note="Base offline/other rate revised from 1.5% to 1% on select cycles; check latest Axis T&C.",
    ),
    # ── 7. Axis Ace ──
    RewardProgram(
        program_id="axis_ace",
        card_name="Axis Ace",
        match_aliases=("axis ace",),
        bank_name="Axis",
        card_network="visa",
        unit_name="cashback",
        is_guaranteed_cash=True,
        spend_unit_inr=Decimal("100"),
        base_cashback_pct=Decimal("1.5"),
        redemption_options=[
            RedemptionOption(option_id="cash", label="Statement credit", inr_per_unit=Decimal("1"), tier="typical", condition="Credited directly to next statement"),
        ],
        best_use_summary="Flat statement credit across all eligible retail merchants.",
        source_url="https://www.axisbank.com/retail/cards/credit-card/axis-bank-ace-credit-card",
        last_verified=date(2026, 12, 20),
        devaluation_note="Standard base cashback revised from 2% to 1.5% in 2024.",
    ),
    # ── 8. Axis Atlas ──
    RewardProgram(
        program_id="axis_atlas",
        card_name="Axis Atlas",
        match_aliases=("axis atlas", "edge miles"),
        bank_name="Axis",
        card_network="visa",
        unit_name="EDGE Miles",
        spend_unit_inr=Decimal("100"),
        earn_units_per_step=Decimal("2"),
        redemption_options=[
            RedemptionOption(option_id="vouchers", label="Gift vouchers / catalogue", inr_per_unit=Decimal("0.50"), tier="conservative", condition="Low cash/voucher value — avoid"),
            RedemptionOption(option_id="travel", label="Travel EDGE portal", inr_per_unit=Decimal("1.00"), tier="typical", condition="1 EDGE Mile = ₹1 on Travel EDGE"),
            RedemptionOption(option_id="miles", label="Partner airline / hotel transfer (1:2)", inr_per_unit=Decimal("1.80"), tier="best", condition="Group A/B partner transfer (e.g. Accor Live Limitless / Air India; annual transfer cap applies)", transfer_ratio="1 EDGE Mile = 2 partner points", is_estimate=True),
        ],
        best_use_summary="Best use: transfer 1:2 to partner hotels/airlines (~₹1.80/mile estimate, user-editable).",
        source_url="https://www.axisbank.com/retail/cards/credit-card/atlas-credit-card",
        last_verified=date(2026, 12, 20),
        is_estimate=True,
        devaluation_note="Partner transfers split into Group A (capped 30,000 EM/yr) and Group B.",
    ),
    # ── 9. ICICI Sapphiro ──
    RewardProgram(
        program_id="icici_sapphiro",
        card_name="ICICI Sapphiro",
        match_aliases=("icici sapphiro", "sapphiro"),
        bank_name="ICICI",
        card_network="visa",
        unit_name="ICICI reward points",
        spend_unit_inr=Decimal("100"),
        earn_units_per_step=Decimal("2"),
        redemption_options=[
            RedemptionOption(option_id="cash", label="Catalogue / cash voucher", inr_per_unit=Decimal("0.25"), tier="conservative", condition="1 RP = ₹0.25; ₹99 + GST redemption fee", redemption_fee_inr=Decimal("99")),
            RedemptionOption(option_id="vouchers", label="ICICI Rewards Portal vouchers", inr_per_unit=Decimal("0.25"), tier="typical", condition="Flat ₹0.25 per point"),
            RedemptionOption(option_id="travel", label="Travel / select offers", inr_per_unit=Decimal("0.25"), tier="best", condition="Flat ₹0.25 per point"),
        ],
        best_use_summary="Flat ₹0.25/point (0.5% domestic return); better saved for ICICI instant bank discounts.",
        source_url="https://www.icicibank.com/personal-banking/cards/credit-card/sapphiro-credit-card",
        last_verified=date(2026, 12, 20),
    ),
    # ── 10. Amex MRCC ──
    RewardProgram(
        program_id="amex_mrcc",
        card_name="Amex MRCC",
        match_aliases=("amex mrcc", "membership rewards credit card"),
        bank_name="Amex",
        card_network="amex",
        unit_name="MR points",
        spend_unit_inr=Decimal("50"),
        earn_units_per_step=Decimal("1"),
        redemption_options=[
            RedemptionOption(option_id="cash", label="Pay with Points (statement)", inr_per_unit=Decimal("0.25"), tier="conservative", condition="Low cash value — avoid for statement credit"),
            RedemptionOption(option_id="vouchers", label="18k / 24k Gold Collection vouchers", inr_per_unit=Decimal("0.40"), tier="typical", condition="Amazon/Flipkart/Taj vouchers at ~₹0.35–₹0.50 per MR"),
            RedemptionOption(option_id="miles", label="Marriott Bonvoy / Airline transfer", inr_per_unit=Decimal("0.70"), tier="best", condition="1:1 Marriott or 2:1 airline partners (value varies by stay/route)", transfer_ratio="1 MR = 1 Marriott / 0.5 airline mile", is_estimate=True),
        ],
        best_use_summary="Best use: 24k Gold Collection vouchers (~₹0.40/MR) or Marriott/airline transfer (~₹0.70/MR estimate).",
        source_url="https://www.americanexpress.com/in/credit-cards/membership-rewards-card/",
        last_verified=date(2026, 12, 20),
        is_estimate=True,
    ),
    # ── 11. Amex SmartEarn ──
    RewardProgram(
        program_id="amex_smartearn",
        card_name="Amex SmartEarn",
        match_aliases=("amex smartearn", "smartearn"),
        bank_name="Amex",
        card_network="amex",
        unit_name="MR points",
        spend_unit_inr=Decimal("50"),
        earn_units_per_step=Decimal("1"),
        merchant_overrides=[
            MerchantEarnOverride(
                retailers=("amazon_in", "amazon", "flipkart"),
                earn_units_per_step=Decimal("10"),
                note="10X MR on Flipkart/Amazon, capped at 500 bonus MR per month.",
            )
        ],
        monthly_cap_units=500,
        redemption_options=[
            RedemptionOption(option_id="cash", label="Statement credit", inr_per_unit=Decimal("0.25"), tier="conservative", condition="Cash value per MR point"),
            RedemptionOption(option_id="vouchers", label="Gift vouchers", inr_per_unit=Decimal("0.35"), tier="typical", condition="Redeem for partner e-vouchers"),
            RedemptionOption(option_id="miles", label="Airline / hotel transfer", inr_per_unit=Decimal("0.55"), tier="best", condition="Partner transfers (estimate)", is_estimate=True),
        ],
        best_use_summary="10X bonus caps at 500 MR/month on Flipkart/Amazon, so big-ticket electronics earn base 2 MR/₹100.",
        source_url="https://www.americanexpress.com/in/credit-cards/smart-earn-credit-card/",
        last_verified=date(2026, 12, 20),
        is_estimate=True,
        devaluation_note="10X bonus is strictly capped at 500 bonus MR points/month — NOT unlimited 10%.",
    ),
    # ── 12. IDFC FIRST Classic ──
    RewardProgram(
        program_id="idfc_first_classic",
        card_name="IDFC FIRST Classic",
        match_aliases=("idfc first classic", "idfc classic"),
        bank_name="IDFC",
        card_network="visa",
        unit_name="reward points",
        spend_unit_inr=Decimal("150"),
        earn_units_per_step=Decimal("3"),
        redemption_options=[
            RedemptionOption(option_id="cash", label="Online checkout redemption", inr_per_unit=Decimal("0.25"), tier="typical", condition="1 RP = ₹0.25 (₹99 + GST redemption fee applies)", redemption_fee_inr=Decimal("99")),
        ],
        best_use_summary="Flat ₹0.25/pt (0.5% base on spends up to ₹20k/mo; 10X above ₹20k).",
        source_url="https://www.idfcfirstbank.com/credit-card/classic",
        last_verified=date(2026, 12, 20),
    ),
    # ── 13. Kotak 811 #DreamDifferent ──
    RewardProgram(
        program_id="kotak_811_dd",
        card_name="Kotak 811 #DreamDifferent",
        match_aliases=("kotak 811", "dreamdifferent"),
        bank_name="Kotak",
        card_network="visa",
        unit_name="reward points",
        spend_unit_inr=Decimal("100"),
        earn_units_per_step=Decimal("2"),
        redemption_options=[
            RedemptionOption(option_id="cash", label="Statement credit / vouchers", inr_per_unit=Decimal("0.25"), tier="typical", condition="1 RP = ₹0.25 (2 RP/₹100 online = 0.5%)"),
        ],
        best_use_summary="0.5% effective base return online (2 RP per ₹100).",
        source_url="https://www.kotak.com/en/personal-banking/cards/credit-cards/811-dream-different-credit-card.html",
        last_verified=date(2026, 12, 20),
    ),
    # ── 14. OneCard Metal ──
    RewardProgram(
        program_id="onecard_metal",
        card_name="OneCard Metal",
        match_aliases=("onecard", "one card", "onecard metal"),
        bank_name="OneCard",
        card_network="visa",
        unit_name="reward points",
        spend_unit_inr=Decimal("50"),
        earn_units_per_step=Decimal("1"),
        redemption_options=[
            RedemptionOption(option_id="cash", label="Statement credit (in-app)", inr_per_unit=Decimal("0.10"), tier="conservative", condition="10 OneCard RP = ₹1 (5X on top-2 categories = 1% effective, NOT 5%!)"),
            RedemptionOption(option_id="vouchers", label="Partner offers (when boosted)", inr_per_unit=Decimal("0.10"), tier="typical", condition="Standard ₹0.10/pt rate"),
        ],
        best_use_summary="Base 0.2% (1% only if this is in your top-2 monthly categories). Legacy DB listed 5% — that is 5X points (= 1%), not 5% cash.",
        source_url="https://www.getonecard.app/legal/terms/",
        last_verified=date(2026, 12, 20),
        devaluation_note="5X Reward Points equals 1% real return because 1 OneCard RP = ₹0.10.",
    ),
    # ── 15. AU Ixigo ──
    RewardProgram(
        program_id="au_ixigo",
        card_name="AU Ixigo",
        match_aliases=("au ixigo", "ixigo au"),
        bank_name="AU",
        card_network="rupay",
        unit_name="reward points",
        spend_unit_inr=Decimal("200"),
        earn_units_per_step=Decimal("10"),
        redemption_options=[
            RedemptionOption(option_id="cash", label="Statement credit", inr_per_unit=Decimal("0.25"), tier="conservative", condition="1 RP = ₹0.25 (10 RP/₹200 online = 1.25%)"),
            RedemptionOption(option_id="travel", label="ixigo booking / vouchers", inr_per_unit=Decimal("0.25"), tier="typical", condition="Flat ₹0.25/pt"),
        ],
        best_use_summary="1.25% effective online return (10 RP per ₹200).",
        source_url="https://www.aubank.in/personal-banking/credit-cards/ixigo-au-credit-card",
        last_verified=date(2026, 12, 20),
    ),
    # ── 16. YES POP-CLUB ──
    RewardProgram(
        program_id="yes_pop_club",
        card_name="YES POP-CLUB Credit Card",
        match_aliases=("yes pop", "pop-club", "pop club"),
        bank_name="YES Bank",
        card_network="rupay",
        unit_name="POPcoins",
        spend_unit_inr=Decimal("100"),
        earn_units_per_step=Decimal("10"),
        redemption_options=[
            RedemptionOption(option_id="cash", label="Statement cash conversion", inr_per_unit=Decimal("0.20"), tier="conservative", condition="Effective cash value on non-POPstore redemptions (estimate)", is_estimate=True),
            RedemptionOption(option_id="vouchers", label="POPstore curated brands", inr_per_unit=Decimal("0.50"), tier="typical", condition="Typical partial redemption discount on POPstore (estimate)", is_estimate=True),
            RedemptionOption(option_id="travel", label="Full face-value POPstore offer", inr_per_unit=Decimal("1.00"), tier="best", condition="Only on select minimum-cart POPstore brand deals", is_estimate=True),
        ],
        best_use_summary="10 POPcoins per ₹100 online. Real value varies widely by POPstore brand (estimated ₹0.20–₹1.00/coin).",
        source_url="https://www.yesbank.in/personal-banking/yes-individual/cards/credit-cards/pop-club-credit-card",
        last_verified=date(2026, 12, 20),
        is_estimate=True,
        devaluation_note="Redemption value depends on eligible POPstore partner cart minimums; not guaranteed cash.",
    ),
    # ── 17. IndusInd CRED RuPay ──
    RewardProgram(
        program_id="indusind_cred_rupay",
        card_name="IndusInd CRED RuPay Credit Card",
        match_aliases=("indusind cred", "cred rupay"),
        bank_name="IndusInd",
        card_network="rupay",
        unit_name="CRED points",
        spend_unit_inr=Decimal("100"),
        earn_units_per_step=Decimal("5"),
        redemption_options=[
            RedemptionOption(option_id="cash", label="Low-tier CRED deals", inr_per_unit=Decimal("0.10"), tier="conservative", condition="Conservative estimate; depends on active CRED redemption deals", is_estimate=True),
            RedemptionOption(option_id="vouchers", label="CRED store / travel vouchers", inr_per_unit=Decimal("0.25"), tier="typical", condition="Typical voucher redemption rate (estimate)", is_estimate=True),
            RedemptionOption(option_id="best", label="Select partner promo", inr_per_unit=Decimal("0.50"), tier="best", condition="Only during capped CRED partner promotions", is_estimate=True),
        ],
        best_use_summary="Value depends heavily on merchant MCC and active CRED offers — treat as estimated, not cash.",
        source_url="https://www.indusind.com/in/en/personal/cards/credit-card.html",
        last_verified=date(2026, 12, 20),
        is_estimate=True,
    ),
    # ── 18. StanC Ultimate ──
    RewardProgram(
        program_id="stanc_ultimate",
        card_name="StanC Ultimate Credit Card",
        match_aliases=("stanc ultimate", "standard chartered ultimate"),
        bank_name="Standard Chartered",
        card_network="visa",
        unit_name="reward points",
        spend_unit_inr=Decimal("150"),
        earn_units_per_step=Decimal("5"),
        redemption_options=[
            RedemptionOption(option_id="cash", label="Catalogue lower tier", inr_per_unit=Decimal("0.50"), tier="conservative", condition="Conservative lower-value catalogue redemption"),
            RedemptionOption(option_id="vouchers", label="Brand gift vouchers", inr_per_unit=Decimal("1.00"), tier="typical", condition="1 RP = ₹1.00 across partner e-vouchers (no statement cash)", redemption_fee_inr=Decimal("99")),
            RedemptionOption(option_id="travel", label="Travel / hotel vouchers", inr_per_unit=Decimal("1.00"), tier="best", condition="1 RP = ₹1.00 on eligible voucher catalogue"),
        ],
        best_use_summary="Best use: ₹1.00/pt gift vouchers (5 RP per ₹150 = 3.33% effective, ₹99 redemption fee).",
        source_url="https://www.sc.com/in/credit-cards/ultimate-card/",
        last_verified=date(2026, 12, 20),
    ),
)

_BY_ID = {p.program_id: p for p in REWARD_PROGRAMS}


def find_program_for_card(card_name: str, bank_name: str | None = None) -> RewardProgram | None:
    """Resolve a user's saved card name (from `credit_cards_catalog` or extension wallet) to its versioned program."""
    low = (card_name or "").strip().lower()
    if not low:
        return None
    for p in REWARD_PROGRAMS:
        if low == p.card_name.lower() or low == p.program_id:
            return p
    for p in REWARD_PROGRAMS:
        if any(alias in low for alias in p.match_aliases):
            return p
    if bank_name:
        combo = f"{bank_name} {card_name}".strip().lower()
        for p in REWARD_PROGRAMS:
            if any(alias in combo for alias in p.match_aliases):
                return p
    return None


def _pick_option_by_pref(
    options: list[RedemptionOption],
    pref: RedemptionPreference,
    inr_per_mile_override: Decimal | None = None,
) -> tuple[Decimal, RedemptionOption | None]:
    if not options:
        return ZERO, None

    def _val(o: RedemptionOption) -> Decimal:
        if o.option_id == "miles" and inr_per_mile_override is not None and inr_per_mile_override > ZERO:
            return inr_per_mile_override
        return o.inr_per_unit

    if pref in ("cash", "vouchers", "travel", "miles"):
        exact = next((o for o in options if o.option_id == pref), None)
        if exact:
            return _val(exact), exact
    if pref == "conservative":
        opt = min(options, key=_val)
        return _val(opt), opt
    if pref == "best":
        opt = max(options, key=_val)
        return _val(opt), opt
    # Default "typical" — never best case unless typical IS the only option
    typ = next((o for o in options if o.tier == "typical"), None)
    if typ:
        return _val(typ), typ
    sorted_opts = sorted(options, key=_val)
    mid = sorted_opts[len(sorted_opts) // 2]
    return _val(mid), mid


def calculate_intrinsic_reward(
    program: RewardProgram,
    price: Decimal,
    store: str,
    *,
    redemption_pref: RedemptionPreference = "typical",
    is_prime_member: bool | None = None,
    inr_per_mile_override: Decimal | None = None,
) -> RewardEarnResult:
    """Compute exact Layer B intrinsic card reward on `price` at `store` using floor-to-earn-unit math."""
    p_val = max(ZERO, Decimal(str(price)))
    store_low = (store or "").strip().lower()
    override = next(
        (ov for ov in program.merchant_overrides if any(r == store_low or store_low.startswith(r) for r in ov.retailers)),
        None,
    )

    cap_applied = False
    cap_note: str | None = None
    condition_assumed: str | None = None
    alt_label: str | None = None
    alt_amt: Decimal | None = None

    # ── Cashback / Store-wallet % cards ──
    if program.base_cashback_pct > ZERO or (override and override.cashback_pct is not None):
        pct = override.cashback_pct if (override and override.cashback_pct is not None) else program.base_cashback_pct
        if override and override.requires_membership and override.fallback_cashback_pct is not None:
            prime_amt = floor_inr(p_val * pct / Decimal("100"))
            non_prime_amt = floor_inr(p_val * override.fallback_cashback_pct / Decimal("100"))
            if is_prime_member is False:
                pct = override.fallback_cashback_pct
                condition_assumed = f"Assumed non-{override.requires_membership} ({pct:g}%)"
                alt_label = f"With {override.requires_membership} ({override.cashback_pct:g}%)"
                alt_amt = prime_amt
            else:
                condition_assumed = f"Assumed {override.requires_membership} active ({pct:g}%)"
                alt_label = f"Without {override.requires_membership} ({override.fallback_cashback_pct:g}%)"
                alt_amt = non_prime_amt

        raw_amt = floor_inr(p_val * pct / Decimal("100"))
        eff_cap = (override.monthly_cap_inr if (override and override.monthly_cap_inr is not None) else program.monthly_cap_inr)
        if eff_cap is not None and raw_amt > eff_cap:
            raw_amt = floor_inr(eff_cap)
            cap_applied = True
            cap_note = f"Capped at ₹{int(eff_cap):,}/month"

        guaranteed_cash = raw_amt if program.is_guaranteed_cash else ZERO
        wallet_cash = raw_amt if (not program.is_guaranteed_cash and program.merchant_locked) else ZERO
        formula = f"floor(₹{int(p_val):,} × {pct:g}%)" + (f" capped at ₹{int(eff_cap):,}" if cap_applied and eff_cap else "") + f" = ₹{int(raw_amt):,}"

        return RewardEarnResult(
            program_id=program.program_id,
            card_name=program.card_name,
            bank_name=program.bank_name,
            card_network=program.card_network,
            unit_name=program.unit_name,
            is_guaranteed_cash=program.is_guaranteed_cash,
            merchant_locked=program.merchant_locked,
            liquidity_note=program.liquidity_note,
            guaranteed_cash_inr=guaranteed_cash,
            wallet_cashback_inr=wallet_cash,
            condition_assumed=condition_assumed,
            alternate_condition_label=alt_label,
            alternate_amount_inr=alt_amt,
            cap_applied=cap_applied,
            cap_note=cap_note,
            conservative_value_inr=raw_amt,
            typical_value_inr=raw_amt,
            best_case_value_inr=raw_amt,
            selected_preference=redemption_pref,
            selected_estimated_inr=ZERO if (program.is_guaranteed_cash or program.merchant_locked) else raw_amt,
            redemption_breakdown=[
                {
                    "option_id": "cash",
                    "label": program.redemption_options[0].label if program.redemption_options else "Cashback",
                    "value_inr": int(raw_amt),
                    "inr_per_unit": "1.00",
                    "condition": program.redemption_options[0].condition if program.redemption_options else "",
                    "merchant_locked": program.merchant_locked,
                    "is_estimate": False,
                }
            ],
            best_use_reason=program.best_use_summary,
            formula=formula,
            source_url=program.source_url,
            last_verified=program.last_verified.isoformat(),
            is_estimate=program.is_estimate,
            devaluation_note=program.devaluation_note,
        )

    # ── Points / Coins / Miles cards (exact floor to earn unit!) ──
    step = program.spend_unit_inr if program.spend_unit_inr > ZERO else Decimal("100")
    units_per_step = (
        override.earn_units_per_step
        if (override and override.earn_units_per_step is not None)
        else program.earn_units_per_step
    )
    steps_count = int((p_val // step))
    raw_units = int(Decimal(steps_count) * units_per_step)
    if program.monthly_cap_units is not None and override and override.earn_units_per_step is not None:
        base_units = int(Decimal(steps_count) * program.earn_units_per_step)
        bonus_units = max(0, raw_units - base_units)
        if bonus_units > program.monthly_cap_units:
            raw_units = base_units + program.monthly_cap_units
            cap_applied = True
            cap_note = f"Bonus capped at {program.monthly_cap_units:,} {program.unit_name}/month"

    def _opt_val(o: RedemptionOption) -> Decimal:
        rate = (
            inr_per_mile_override
            if (o.option_id == "miles" and inr_per_mile_override is not None and inr_per_mile_override > ZERO)
            else o.inr_per_unit
        )
        return floor_inr(Decimal(raw_units) * rate)

    vals = [_opt_val(o) for o in program.redemption_options] or [ZERO]
    cons_val = min(vals)
    best_val = max(vals)
    typ_rate, _ = _pick_option_by_pref(program.redemption_options, "typical", inr_per_mile_override)
    typ_val = floor_inr(Decimal(raw_units) * typ_rate)
    sel_rate, sel_opt = _pick_option_by_pref(program.redemption_options, redemption_pref, inr_per_mile_override)
    sel_val = floor_inr(Decimal(raw_units) * sel_rate)

    # Never silently inflate headline with best_case unless user explicitly asked for "best"
    if redemption_pref == "typical":
        sel_val = typ_val

    breakdown = [
        {
            "option_id": o.option_id,
            "label": o.label,
            "value_inr": int(_opt_val(o)),
            "inr_per_unit": str(
                inr_per_mile_override
                if (o.option_id == "miles" and inr_per_mile_override is not None and inr_per_mile_override > ZERO)
                else o.inr_per_unit
            ),
            "tier": o.tier,
            "condition": o.condition,
            "transfer_ratio": o.transfer_ratio,
            "redemption_fee_inr": int(o.redemption_fee_inr),
            "is_estimate": o.is_estimate or program.is_estimate,
        }
        for o in program.redemption_options
    ]
    formula = f"floor(₹{int(p_val):,} / ₹{int(step)}) × {units_per_step:g} = {raw_units:,} {program.unit_name}"
    if cap_applied and cap_note:
        formula += f" ({cap_note})"

    return RewardEarnResult(
        program_id=program.program_id,
        card_name=program.card_name,
        bank_name=program.bank_name,
        card_network=program.card_network,
        unit_name=program.unit_name,
        is_guaranteed_cash=False,
        merchant_locked=program.merchant_locked,
        liquidity_note=program.liquidity_note,
        units_earned=raw_units,
        guaranteed_cash_inr=ZERO,
        wallet_cashback_inr=ZERO,
        cap_applied=cap_applied,
        cap_note=cap_note,
        conservative_value_inr=cons_val,
        typical_value_inr=typ_val,
        best_case_value_inr=best_val,
        selected_preference=sel_opt.option_id if sel_opt else redemption_pref,
        selected_estimated_inr=sel_val,
        redemption_breakdown=breakdown,
        best_use_reason=program.best_use_summary,
        formula=formula,
        source_url=program.source_url,
        last_verified=program.last_verified.isoformat(),
        is_estimate=program.is_estimate or (sel_opt.is_estimate if sel_opt else False),
        devaluation_note=program.devaluation_note,
    )


def list_all_programs() -> list[dict]:
    return [p.model_dump(mode="json") for p in REWARD_PROGRAMS]
