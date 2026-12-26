"""
Fair Multi-Site Ranking & Dynamic 3-Tier Store Bucketing Engine.

Ranks all discovered transactional stores & sellers without marketplace bias:
  - Strictly blocks price trackers, review portals, coupon sites, and forums.
  - Never duplicates the active tab's store with a conflicting price (`is_current_store=True`).
  - Organizes stores transparently into 3 dynamic tiers:
      1. `exact_match`: Confirmed variant, valid price, in stock on established/verified store.
      2. `lesser_known_store`: Confirmed variant on niche/specialty/independent store, OR an exact match that is currently `out_of_stock` (`in_stock=False`).
      3. `variant_mismatch` ("May not be the exact item"): Same core model & product_type, but one or more dynamically induced `distinguishing_attributes` differ (or price is missing/extreme outlier), with auto-generated `variant_diff_badges`.
  - Winner Guardrail: ONLY an `in_stock == True` store in `exact_match` or confirmed-variant `lesser_known_store` can win `"Lowest Net Price"` / `is_overall_winner=True`. Never lets `variant_mismatch` or `out_of_stock` distort the winning recommendation.
"""
from __future__ import annotations

import statistics

from app.schemas.extraction import CompetitorQuote, ListingSnapshot, StoreRankingChoice, VerifiedPaymentRule
from app.matching.live_gate import gate_live_candidate, shopper_specs
from app.services.card_optimizer import CardLike
from app.services.product_matcher import classify_store_candidate
from app.services.rate_guard import extract_domain
from app.services.universal_scraper import is_blocked_non_retailer_domain


RETAILER_DISPLAY_NAMES = {
    "amazon_in": "Amazon India",
    "flipkart": "Flipkart",
    "croma": "Croma",
    "reliance_digital": "Reliance Digital",
    "vijaysales": "Vijay Sales",
    "tatacliq": "Tata CLiQ",
    "tataneu": "Tata Neu",
    "jiomart": "JioMart",
    "myntra": "Myntra",
    "ajio": "Ajio",
    "nykaa": "Nykaa",
    "meesho": "Meesho",
    "snapdeal": "Snapdeal",
    "pepperfry": "Pepperfry",
    "lenskart": "Lenskart",
    "poorvika": "Poorvika",
    "sangeetha": "Sangeetha Mobiles",
    "sangeethamobiles": "Sangeetha Mobiles",
    "digihaat": "Digihaat",
    "digihaat_in": "Digihaat",
    "pai_international": "Pai International",
    "paiinternational": "Pai International",
    "swiftronics": "Swiftronics",
    "swiftronicsinc_com": "Swiftronics",
    "oneplus_in": "OnePlus India",
    "boat": "boAt Official Store",
    "lg_official": "LG India Official",
    "samsung_official": "Samsung India Official",
    "apple_official": "Apple Store India",
    "sony_official": "Sony India Official",
    "nike_official": "Nike India Official",
    "adidas_official": "Adidas India Official",
}


def _compute_store_best_user_card_net(
    checkout_cash_price: float,
    user_cards: list[CardLike] | None,
    verified_rules: list[VerifiedPaymentRule] | None,
) -> float:
    """Compute best net price using ONLY verified rules for the user's owned cards."""
    if not user_cards or not verified_rules or checkout_cash_price <= 0:
        return round(checkout_cash_price, 2)

    from app.services.offer_stack_engine import _evaluate_rule_rewards

    rule_map = {
        r.method_name.lower(): r
        for r in verified_rules
        if r.verification_status in ("page_verified", "live_tc_verified", "issuer_tc_verified")
    }
    best_net = checkout_cash_price
    for card in user_cards:
        rule = rule_map.get(card.card_name.lower())
        if not rule:
            continue
        rewards = _evaluate_rule_rewards(checkout_cash_price, rule)
        net = max(0.0, round(checkout_cash_price + rewards.processing_fee_inr - rewards.cash_value_inr, 2))
        if net < best_net:
            best_net = net
    return round(best_net, 2)


def _infer_eta_label(retailer: str, in_stock: bool, existing_eta: str | None = None) -> str:
    if not in_stock:
        return "Out of stock"
    if existing_eta:
        return existing_eta
    return "Delivery not stated"


def rank_stores_fairly(
    current_retailer: str,
    current_listed_price: float,
    current_checkout_cash_price: float,
    current_best_user_card_net_price: float,
    current_url: str,
    current_seller: str | None,
    current_peace_of_mind: int | None,
    competitors: list[CompetitorQuote],
    existing_listings: list[ListingSnapshot] | None = None,
    user_cards: list[CardLike] | None = None,
    verified_rules: list[VerifiedPaymentRule] | None = None,
    *,
    target_title: str | None = None,
    target_brand: str | None = None,
    target_specs: dict | None = None,
    current_in_stock: bool = True,
    current_confirmed: bool = True,
) -> list[StoreRankingChoice]:
    """
    Ranks transactional stores across uniform metrics (`checkout_cash_price` and
    `best_user_card_net_price`), dynamic 3-tier bucketing (`exact_match`,
    `lesser_known_store`, `variant_mismatch`), and stock guardrails.
    """
    stores: list[StoreRankingChoice] = []
    seen_retailers: set[str] = set()
    seen_domains: set[str] = set()

    cur_ret_norm = (current_retailer or "store").lower().strip()
    cur_dom = extract_domain(current_url) if current_url else ""

    # Compute reference median price for statistical outlier detection
    valid_prices: list[float] = []
    if current_listed_price and current_listed_price > 0:
        valid_prices.append(current_listed_price)
    for q in competitors or []:
        if q.listed_price and q.listed_price > 0:
            valid_prices.append(q.listed_price)
    for l in existing_listings or []:
        if l.listed_price and l.listed_price > 0:
            valid_prices.append(l.listed_price)
    median_price = float(statistics.median(valid_prices)) if valid_prices else 0.0

    # 1. Add active tab's current store ONCE, clearly marked is_current_store=True
    if current_listed_price > 0 and not (current_url and is_blocked_non_retailer_domain(current_url)):
        seen_retailers.add(cur_ret_norm)
        if cur_dom:
            seen_domains.add(cur_dom)
        cur_bucket = "exact_match" if current_in_stock else "lesser_known_store"
        if not current_confirmed:
            cur_bucket = "unverified"
        stores.append(
            StoreRankingChoice(
                retailer=cur_ret_norm,
                store_name=RETAILER_DISPLAY_NAMES.get(cur_ret_norm, cur_ret_norm.replace("_", " ").title()),
                title=target_title or "",
                url=current_url,
                listed_price=round(current_listed_price, 2),
                checkout_cash_price=round(current_checkout_cash_price, 2),
                best_user_card_net_price=round(current_best_user_card_net_price, 2),
                effective_price=round(current_best_user_card_net_price, 2),
                in_stock=current_in_stock,
                is_current_store=True,
                seller_name=current_seller or "Seller not stated",
                peace_of_mind_score=current_peace_of_mind,
                return_terms="Not stated",
                warranty_terms="Not stated",
                overall_score=0.0,
                rank_badge="",
                is_overall_winner=False,
                store_bucket=cur_bucket,  # type: ignore[arg-type]
                terminal_status="FOUND_EXACT" if (current_in_stock and current_confirmed) else ("OUT_OF_STOCK" if not current_in_stock else "FOUND_CLOSE"),
                variant_diff_badges=[],
                eta_label=_infer_eta_label(cur_ret_norm, current_in_stock),
            )
        )

    # 2. Add verified transactional competitors (skip blocked domains & active store)
    for q in competitors or []:
        merchant = getattr(q, "merchant", None)  # its link is Google's panel, shared by every such merchant
        if (not merchant and is_blocked_non_retailer_domain(q.url)) or is_blocked_non_retailer_domain(q.retailer):
            continue
        ret_norm = (q.retailer or "").lower().strip()
        dom = "" if merchant else extract_domain(q.url) if q.url else ""
        if ret_norm in seen_retailers or (dom and dom in seen_domains):
            continue

        # Determine bucket & dynamic variant diff badges
        bucket = getattr(q, "store_bucket", "exact_match") or "exact_match"
        diff_badges = list(getattr(q, "variant_diff_badges", None) or [])
        variant_note = getattr(q, "variant_note", None)
        q_in_stock = bool(getattr(q, "in_stock", True))
        q_price = float(q.listed_price or 0.0)
        q_unconfirmed = bool(getattr(q, "price_unconfirmed", False))

        if target_title and q.title and not diff_badges and bucket == "exact_match":
            decision = classify_store_candidate(
                target_title,
                q.title,
                target_brand=target_brand,
                target_specs=target_specs,
                candidate_price=q_price if q_price > 0 else None,
                reference_median_price=median_price if median_price > 0 else None,
                in_stock=q_in_stock,
                retailer_key=ret_norm,
            )
            if not decision.accepted:
                continue
            bucket = decision.bucket
            diff_badges = list(decision.variant_diff_badges)
        else:
            # Still enforce price missing / extreme outlier & out-of-stock bucketing rules
            if q_price <= 0:
                bucket = "unverified" if q_unconfirmed else "variant_mismatch"
                if not q_unconfirmed and "Price Missing" not in diff_badges:
                    diff_badges.append("Price Missing")
            elif median_price > 0 and (q_price < median_price * 0.45 or q_price > median_price * 2.25):
                bucket = "variant_mismatch"
                if "Outlier Price" not in diff_badges:
                    diff_badges.append("Outlier Price")
            elif bucket == "exact_match" and not q_in_stock:
                bucket = "lesser_known_store"

        # Exact-variant gate + Task 3 comparison enrichment
        if target_title and q.title:
            from app.matching.variant_comparison import enrich_candidate_quote_comparison
            from app.schemas.extraction import ClientPayload

            target = ClientPayload(
                retailer=cur_ret_norm, url=current_url or "", title=target_title,
                brand=target_brand, variant_specs=shopper_specs(target_specs, target_title),
            )
            if bucket in ("exact_match", "lesser_known_store"):
                gate = gate_live_candidate(target, q, legacy_bucket=bucket, legacy_badges=diff_badges)
                if gate.bucket == "rejected":
                    continue
                bucket, diff_badges, variant_note = gate.bucket, gate.badges, gate.variant_note
            cand_p = ClientPayload(
                retailer=ret_norm,
                url=q.url,
                title=q.title,
                listed_price=q_price if q_price > 0 else None,
                mrp=getattr(q, "mrp", None),
                in_stock=q_in_stock,
                seller_name=q.seller_name,
                delivery_estimate=getattr(q, "delivery_estimate", None) or getattr(q, "eta_label", None),
                variant_specs={"price_unconfirmed": q_unconfirmed},
            )
            q = enrich_candidate_quote_comparison(
                target,
                cand_p,
                q.model_copy(update={"store_bucket": bucket, "variant_diff_badges": diff_badges, "variant_note": variant_note}),
            )
            bucket = q.store_bucket
            diff_badges = list(q.variant_diff_badges)
            variant_note = q.variant_note
        elif bucket in ("exact_match", "lesser_known_store"):
            bucket = "unverified"  # nothing to check it against

        if q_price <= 0 and not q_unconfirmed and bucket not in ("variant_mismatch", "unverified"):
            continue

        seen_retailers.add(ret_norm)
        if dom:
            seen_domains.add(dom)

        comp_checkout_cash = round(q_price + max(0.0, q.delivery_fee or 0.0), 2) if q_price > 0 else 0.0
        comp_best_net = (
            _compute_store_best_user_card_net(comp_checkout_cash, user_cards, verified_rules)
            if comp_checkout_cash > 0
            else 0.0
        )

        term_st = (
            "OUT_OF_STOCK"
            if not q_in_stock
            else ("FOUND_EXACT" if (bucket in ("exact_match", "lesser_known_store") and not q_unconfirmed) else "FOUND_CLOSE")
        )
        stores.append(
            StoreRankingChoice(
                retailer=ret_norm,
                store_name=merchant or RETAILER_DISPLAY_NAMES.get(ret_norm, ret_norm.replace("_", " ").title()),
                title=q.title or "",
                url=q.url,
                listed_price=round(q_price, 2),
                mrp=getattr(q, "mrp", None),
                checkout_cash_price=comp_checkout_cash,
                best_user_card_net_price=comp_best_net,
                effective_price=comp_best_net,
                in_stock=q_in_stock,
                is_current_store=False,
                seller_name=q.seller_name or "Seller not stated",
                seller_type=getattr(q, "seller_type", None) or "marketplace_third_party",
                peace_of_mind_score=None,
                return_terms=q.return_policy or "Not stated",
                warranty_terms=q.warranty_notes or "Not stated",
                overall_score=0.0,
                rank_badge="",
                is_overall_winner=False,
                store_bucket=bucket,  # type: ignore[arg-type]
                terminal_status=term_st,  # type: ignore[arg-type]
                variant_diff_badges=diff_badges,
                variant_note=variant_note if "Outlier Price" not in diff_badges else None,
                eta_label=_infer_eta_label(ret_norm, q_in_stock, getattr(q, "delivery_estimate", None) or getattr(q, "eta_label", None)),
                pincode_confirmed=bool(getattr(q, "pincode_confirmed", False)),
                stock_confirmed=bool(getattr(q, "stock_confirmed", True)),
                stock_note=getattr(q, "stock_note", None),
                is_grey_import=bool(getattr(q, "is_grey_import", False)),
                grey_import_reason=getattr(q, "grey_import_reason", None),
                title_spec_conflict=bool(getattr(q, "title_spec_conflict", False)),
                price_unconfirmed=q_unconfirmed,
                price_source=getattr(q, "price_source", None),
                unit_price_label=getattr(q, "unit_price_label", None),
            )
        )

    # 3. Add distinct DB listings (strictly deduplicated by retailer AND domain, blocking non-retailers)
    for l in existing_listings or []:
        if not l.listed_price or l.listed_price <= 0:
            continue
        if is_blocked_non_retailer_domain(l.listing_url) or is_blocked_non_retailer_domain(l.retailer):
            continue
        ret_norm = (l.retailer or "").lower().strip()
        dom = extract_domain(l.listing_url) if l.listing_url else ""
        if ret_norm in seen_retailers or (dom and dom in seen_domains):
            continue
        seen_retailers.add(ret_norm)
        if dom:
            seen_domains.add(dom)

        l_in_stock = bool(getattr(l, "in_stock", True))
        # Stored listings carry no title to re-check; only exact identity links (same SKU/MPN) count as matches
        if (l.match_confidence or 0.0) < 1.0:
            l_bucket = "unverified"
        else:
            l_bucket = "exact_match" if l_in_stock else "lesser_known_store"
        db_checkout_cash = round(l.listed_price, 2)
        db_best_net = _compute_store_best_user_card_net(db_checkout_cash, user_cards, verified_rules)
        stores.append(
            StoreRankingChoice(
                retailer=ret_norm,
                store_name=RETAILER_DISPLAY_NAMES.get(ret_norm, ret_norm.replace("_", " ").title()),
                url=l.listing_url,
                listed_price=round(l.listed_price, 2),
                checkout_cash_price=db_checkout_cash,
                best_user_card_net_price=db_best_net,
                effective_price=db_best_net,
                in_stock=l_in_stock,
                is_current_store=False,
                seller_name=l.seller_name or "Seller not stated",
                peace_of_mind_score=l.trust_score,
                return_terms="Not stated",
                warranty_terms="Not stated",
                overall_score=0.0,
                rank_badge="",
                is_overall_winner=False,
                store_bucket=l_bucket,  # type: ignore[arg-type]
                variant_diff_badges=["Not confirmed today"] if l_bucket == "unverified" else [],
                eta_label=_infer_eta_label(ret_norm, l_in_stock),
            )
        )

    if not stores:
        return []

    # ── Winner Guardrail: ONLY in_stock stores in exact_match (or confirmed lesser_known_store) with price > 0 and NOT grey_import / unconfirmed can win ──
    exact_verified_winners = [
        s
        for s in stores
        if s.in_stock
        and s.store_bucket == "exact_match"
        and s.best_user_card_net_price > 0
        and not s.price_unconfirmed
        and s.stock_confirmed
        and not s.is_grey_import
        and not s.title_spec_conflict
    ]
    eligible_winners = exact_verified_winners or [
        s
        for s in stores
        if s.in_stock
        and s.store_bucket in ("exact_match", "lesser_known_store")
        and s.best_user_card_net_price > 0
        and not s.price_unconfirmed
        and s.stock_confirmed
        and not s.is_grey_import
        and not s.title_spec_conflict
    ]
    reference_pool = eligible_winners if eligible_winners else [s for s in stores if s.best_user_card_net_price > 0]
    lowest_price = min((s.best_user_card_net_price for s in reference_pool), default=0.0)
    exact_baseline = min((s.listed_price for s in eligible_winners if s.listed_price > 0), default=0.0)

    for s in stores:
        if s.listed_price > 0 and exact_baseline > 0 and not s.is_current_store:
            s.price_delta_vs_exact = round(s.listed_price - exact_baseline, 2)
        if s.best_user_card_net_price > 0 and lowest_price > 0:
            price_diff_pct = ((s.best_user_card_net_price - lowest_price) / lowest_price) * 100.0
            price_score = max(0.0, 100.0 - (price_diff_pct * 2.0))
        else:
            price_score = 0.0
        base_overall = round(price_score, 1)
        # Penalize variant_mismatch, unverified, and out_of_stock so they never rank above confirmed in-stock exact matches
        if s.store_bucket == "variant_mismatch":
            base_overall = round(max(1.0, base_overall - 50.0), 1)
        elif s.store_bucket == "unverified":
            base_overall = round(max(1.0, base_overall - 40.0), 1)
        elif not s.in_stock:
            base_overall = round(max(1.0, base_overall - 35.0), 1)
        s.overall_score = base_overall

    # Sort: 0 = exact in-stock, 1 = niche exact in-stock, 2 = close in-stock (by fewest diff chips then price),
    # 3 = unpriced close in-stock ("View price"), 4 = out of stock (visible, clearly marked, de-prioritised)
    def _sort_tier(x: StoreRankingChoice) -> tuple[int, int, float]:
        if not x.in_stock:
            return (4, len(x.variant_diff_badges), x.listed_price if x.listed_price > 0 else 9e9)
        if x.store_bucket == "exact_match" and not x.price_unconfirmed:
            return (0, 0, x.best_user_card_net_price)
        if x.store_bucket == "lesser_known_store" and not x.price_unconfirmed:
            return (1, 0, x.best_user_card_net_price)
        if x.listed_price > 0:
            return (2, len(x.variant_diff_badges) + (2 if x.is_grey_import else 0), x.listed_price)
        return (3, len(x.variant_diff_badges), 9e9)

    stores.sort(key=_sort_tier)

    cheapest = min(eligible_winners, key=lambda x: x.best_user_card_net_price) if eligible_winners else None
    overall_best = eligible_winners[0] if eligible_winners else None
    if eligible_winners:
        overall_best = max(eligible_winners, key=lambda x: x.overall_score)

    for s in stores:
        badges: list[str] = []
        if s.is_current_store:
            badges.append("Current Page")
        if not s.in_stock:
            badges.append("Out of Stock")
        if s.store_bucket == "variant_mismatch":
            badges.append("Different Variant: " + ", ".join(s.variant_diff_badges[:2]) if s.variant_diff_badges else "Different Variant")
        elif s.store_bucket == "unverified":
            badges.append("Needs Review: " + ", ".join(s.variant_diff_badges[:2]) if s.variant_diff_badges else "Needs Review")
        else:
            if overall_best is not None and s == overall_best:
                badges.append("Overall Best Choice")
                s.is_overall_winner = True
            if cheapest is not None and s == cheapest:
                badges.append("Lowest Net Price")

        s.rank_badge = " · ".join(badges) or ""

    from app.matching.price_sanity import apply_sanity_and_comparability

    return apply_sanity_and_comparability(stores)
