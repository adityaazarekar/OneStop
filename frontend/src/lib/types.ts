export interface CreditCard {
  id: string;
  bank_name: string;
  card_name: string;
  card_network: string;
  base_reward_pct: number;
  amazon_reward_pct: number;
  flipkart_reward_pct: number;
  annual_fee: number;
}

export interface BankOfferRule {
  bank_name: string;
  card_type?: "credit" | "debit" | "both" | "emi" | null;
  card_network?: "visa" | "mastercard" | "amex" | "rupay" | "any" | null;
  min_txn_amount: number;
  discount_flat: number;
  discount_pct: number;
  max_discount_cap: number;
  excluded_cards: string[];
  valid_until?: string | null;
  summary: string;
}

export interface CardResult {
  card_name: string;
  bank_name: string;
  effective_price: number;
  guaranteed_price: number;
  bank_discount: number;
  reward_value: number;
  reward_pct: number;
  offer_summary: string;
}

export interface MissedSaving {
  card_name: string;
  bank_name: string;
  effective_price: number;
  savings_vs_best_owned: number;
}

export interface TrustReport {
  trust_score: number | null;
  seller_name: string;
  is_authorized: boolean;
  trust_tier: string;
  warnings: string[];
  breakdown: Record<string, string>;
}

export interface BuyWaitVerdict {
  verdict: "BUY_NOW" | "WAIT" | "OVERPRICED" | "FAIR_PRICE" | "INSUFFICIENT_HISTORY" | string;
  current_price: number;
  p10: number | null;
  median_90d: number | null;
  all_time_low: number | null;
  observation_count: number;
  next_sale_name: string | null;
  days_to_next_sale: number | null;
  reasoning: string;
}

export interface ListingSnapshot {
  id?: string;
  retailer: string;
  listing_url: string;
  listed_price: number;
  current_listed_price?: number;
  mrp?: number | null;
  current_mrp?: number | null;
  in_stock: boolean;
  seller_name?: string | null;
  seller_rating?: number | null;
  trust_score?: number | null;
  match_confidence?: number | null;
  last_checked_at?: string;
  bank_offers?: BankOfferRule[];
}

export interface StackStep {
  step_name: string;
  description: string;
  amount_deducted: number;
  running_price: number;
  verification_status: "verified_on_page" | "stack_path" | "fee" | "post_purchase";
}

export interface AlternativeOptimizationPath {
  title: string;
  method: string;
  potential_savings: number;
  net_price: number;
  confidence: "high" | "medium" | "conditional";
  eligibility: string;
}

export interface StackedEffectivePriceResult {
  original_listed_price: number;
  best_stacked_price: number;
  total_savings: number;
  steps: StackStep[];
  applied_offers: Array<Record<string, any>>;
  alternative_paths: AlternativeOptimizationPath[];
  notes: string;
}

export interface SellerAnalysisItem {
  seller_name: string;
  price: number | null;
  rating: number | null;
  review_count: number | null;
  verdict: "Recommended" | "Proceed with Caution" | "High Risk" | "Not enough data";
  peace_of_mind_score: number | null;
  is_buy_box_winner: boolean;
  pros: string[];
  cons: string[];
  risk_assessment: string;
  fulfillment_type: string;
  return_policy: string;
  why_buy_here: string;
}

export interface MultiSellerReport {
  recommended_seller: string;
  recommended_reason: string;
  sellers: SellerAnalysisItem[];
}

export type StoreTerminalStatus =
  | "FOUND_EXACT"
  | "FOUND_CLOSE"
  | "OUT_OF_STOCK"
  | "NOT_LISTED"
  | "NOT_DELIVERABLE_TO_PINCODE"
  | "BLOCKED"
  | "TIMEOUT"
  | "PARSE_ERROR";

export interface StoreCheckStatus {
  store_id: string;
  store_name: string;
  domain: string;
  status: StoreTerminalStatus;
  reason: string;
  retryable: boolean;
  search_url?: string | null;
  best_url?: string | null;
  listed_price?: number | null;
  ms?: number;
}

export interface StoreRankingChoice {
  retailer: string;
  store_name: string;
  title?: string;
  url: string;
  listed_price: number;
  mrp?: number | null;
  checkout_cash_price?: number;
  best_user_card_net_price?: number;
  effective_price: number;
  in_stock?: boolean;
  is_current_store?: boolean;
  seller_name: string;
  seller_type?: string;
  peace_of_mind_score: number | null;
  return_terms: string;
  warranty_terms: string;
  overall_score: number;
  rank_badge: string;
  is_overall_winner: boolean;
  store_bucket?: "exact_match" | "lesser_known_store" | "variant_mismatch" | "unverified";
  terminal_status?: StoreTerminalStatus | null;
  variant_diff_badges?: string[];
  variant_note?: string | null;
  eta_label?: string;
  pincode_confirmed?: boolean;
  is_grey_import?: boolean;
  grey_import_reason?: string | null;
  title_spec_conflict?: boolean;
  price_unconfirmed?: boolean;
  price_delta_vs_exact?: number | null;
  is_comparable?: boolean;
  unusually_low_price?: boolean;
  price_sanity_warning?: string | null;
  is_long_tail?: boolean;
  raw_bank_offers?: string[];
}

export interface ConditionalOfferVariant {
  label: string;
  condition: string;
  rate_pct?: string | number | null;
  amount_inr: string | number;
  requires_membership?: string | null;
}

export interface StoreOffer {
  id: string;
  store: string;
  group: "GIFT_CARD" | "BANK_CREDIT" | "BANK_DEBIT" | "EMI" | "UPI_WALLET" | "COUPON";
  offer_type: string;
  instrument: string;
  card_network?: string | null;
  benefit_type: "INSTANT_DISCOUNT" | "CASHBACK" | "REWARD_POINTS" | "COINS" | "GIFT_CARD_DISCOUNT";
  rate_pct?: string | number | null;
  flat_amount?: string | number | null;
  cap?: string | number | null;
  min_purchase?: string | number | null;
  emi_only?: boolean;
  non_emi_only?: boolean;
  tenure?: string | null;
  min_tenure_months?: number | null;
  payment_mode: string;
  requires_membership?: string | null;
  validity?: string | null;
  valid_until?: string | null;
  is_expired?: boolean;
  exclusions: string[];
  mutually_exclusive_with: string[];
  source_url: string;
  raw_terms_text: string;
  scraped_at: string;
  confidence: "high" | "medium" | "low";
  terms_available: boolean;
  eligible: boolean;
  ineligible_reason?: string | null;
  computed_amount_inr?: string | number | null;
  points_count?: number | null;
  point_value_assumption?: string | null;
  estimated_value_inr?: string | number | null;
  conditional_variants?: ConditionalOfferVariant[];
  matches_user_card?: boolean;
  conflict_note?: string | null;
  display_headline: string;
  display_subtitle: string;
  arithmetic_line: string;
}

export interface OfferStackSelection {
  store: string;
  listed_price_inr: string | number;
  max_justified_saving_inr: string | number;
  winning_offer_ids: string[];
  winning_instrument?: string | null;
  winning_benefit_type?: string | null;
  requires_user_card?: boolean;
  required_card_name?: string | null;
  pay_now_inr: string | number;
  instant_discount_inr: string | number;
  cashback_later_inr: string | number;
  gift_card_discount_inr: string | number;
  effective_price_inr: string | number;
  arithmetic_explanation: string;
  steps: string[];
  caveat?: string | null;
  mutual_exclusion_note?: string | null;
  freshness_label: string;
}

export interface StoreOffersBundle {
  store: string;
  listed_price_inr: string | number;
  freshness_label: string;
  scraped_at: string;
  offers_for_my_cards: StoreOffer[];
  gift_card_offers: StoreOffer[];
  bank_credit_offers: StoreOffer[];
  bank_debit_offers: StoreOffer[];
  emi_offers: StoreOffer[];
  upi_wallet_offers: StoreOffer[];
  coupon_offers: StoreOffer[];
  expired_offers: StoreOffer[];
  unparsed_offers: StoreOffer[];
  best_stack: OfferStackSelection;
}

export interface WhyNotStore {
  store: string;
  reason: string;
  category: string;
}

export interface FollowUpPrompt {
  id: string;
  label: string;
  query_hint: string;
}

export interface ActionableRecommendation {
  headline: string;
  best_store: string;
  best_payment_method?: string | null;
  pay_now_inr: number;
  effective_price_inr: number;
  savings_total_inr: number;
  arithmetic_line: string;
  steps: string[];
  caveat: string;
  mutual_exclusion_note?: string | null;
  why_not_others: WhyNotStore[];
  price_history_note: string;
  follow_up_prompts: FollowUpPrompt[];
}

export interface QuickCommerceQuote {
  platform: string;
  app_name: string;
  title: string;
  url: string;
  pincode: string | null;
  selling_price: number;
  mrp?: number | null;
  pack_size?: string | null;
  unit_price_inr?: number | null;
  unit_price_label?: string | null;
  eta_minutes_label: string;
  in_stock: boolean;
  handling_fee_inr: number;
  delivery_fee_inr: number;
  surge_fee_inr: number;
  small_cart_fee_inr: number;
  total_payable_inr: number;
  badge: string;
}

export interface ExecutiveSummary {
  best_store: string;
  best_seller: string;
  best_offer_stack: string;
  final_net_price: number;
  why_this_wins: string;
  key_caveat: string;
  summary_bullets: string[];
}

export type VerificationStatus = "page_verified" | "live_tc_verified" | "issuer_tc_verified" | "no_verified_offer";

export interface PostPurchaseRewards {
  reward_type: string;
  points_earned: number;
  conversion_ratio_cash: string;
  conversion_ratio_travel: string;
  cash_value_inr: number;
  travel_value_inr: number;
  monthly_cap_inr: number | null;
  cap_applied: boolean;
  processing_fee_inr: number;
}

export interface PaymentRouteAnalysis {
  route_type: "direct_points_card" | "direct_cashback_card" | "gift_voucher_stack" | "upi_app_offer" | "unowned_card";
  route_label: string;
  method_name: string;
  is_owned_card?: boolean;
  available: boolean;
  checkout_payable_inr: number;
  instant_discount_inr: number;
  rewards: PostPurchaseRewards;
  effective_cost_if_cash_inr: number;
  effective_cost_if_optimal_redemption_inr: number;
  verification_status: VerificationStatus;
  source_urls: string[];
  exclusions: string[];
  last_verified_at: string | null;
  summary: string;
}

export interface CashVsPointsReport {
  listed_price: number;
  coupon_discount_inr: number;
  mandatory_fees_inr: number;
  instant_bank_discount_inr: number;
  checkout_payable_inr: number;
  best_user_card_net_price_cash?: number;
  best_user_card_net_price_optimal?: number;
  winning_owned_card_name?: string | null;
  winning_instant_offer_summary?: string | null;
  user_wallet_empty?: boolean;
  requires_offer_verification?: boolean;
  offer_verification_note?: string;
  emi_offers?: Array<Record<string, any>>;
  gate_audit_log?: Array<Record<string, any>>;
  routes: PaymentRouteAnalysis[];
  unowned_card_routes?: PaymentRouteAnalysis[];
  best_route_cash: string | null;
  best_route_optimal: string | null;
  efficiency_verdict: string;
  terms_last_verified_at: string | null;
}

export interface AnalysisResponse {
  canonical_product_id: string;
  brand: string;
  model_name: string;
  category: string;
  variant_specs: Record<string, any>;
  listings: ListingSnapshot[];
  ranked_cards: CardResult[];
  best_card: CardResult | null;
  missed_savings: MissedSaving | null;
  guaranteed_price: number;
  listed_price: number;
  trust_report: TrustReport | null;
  buy_wait: BuyWaitVerdict | null;
  bank_offers_parsed: BankOfferRule[];
  stacked_offers?: StackedEffectivePriceResult | null;
  seller_report?: MultiSellerReport | null;
  ranked_store_choices?: StoreRankingChoice[];
  quick_commerce_quotes?: QuickCommerceQuote[];
  llm_summary?: ExecutiveSummary | null;
  cash_vs_points?: CashVsPointsReport | null;
  structured_offers?: StoreOffersBundle | null;
  recommendation?: ActionableRecommendation | null;
}

export interface RecentProduct {
  id: string;
  brand: string;
  model_name: string;
  category: string;
  variant_specs: Record<string, any>;
  created_at: string;
  listings_count: number;
  lowest_price: number | null;
  highest_mrp: number | null;
  retailers: string[];
  in_stock: boolean;
  listing_url: string | null;
  seller_name: string | null;
  trust_score: number | null;
}

export interface ProductDetails {
  id: string;
  brand: string;
  model_name: string;
  mpn_or_ean: string | null;
  category: string;
  variant_specs: Record<string, any>;
  created_at: string;
  listings: ListingSnapshot[];
  buy_wait: BuyWaitVerdict | null;
  stacked_offers?: StackedEffectivePriceResult | null;
  seller_report?: MultiSellerReport | null;
  ranked_store_choices?: StoreRankingChoice[];
  quick_commerce_quotes?: QuickCommerceQuote[];
  llm_summary?: ExecutiveSummary | null;
  cash_vs_points?: CashVsPointsReport | null;
  structured_offers?: StoreOffersBundle | null;
  recommendation?: ActionableRecommendation | null;
}

// ── Workstream 1–6: Universal Offer Engine Types ──
export type RedemptionPreference =
  | "typical"
  | "conservative"
  | "cash"
  | "vouchers"
  | "travel"
  | "miles";

export type OfferStatus =
  | "OFFERS_READ"
  | "OFFERS_PARTIAL"
  | "NO_OFFERS_FOUND"
  | "OFFERS_BLOCKED";

export interface CalculationStep {
  label: string;
  formula: string;
  amount_inr: number;
  cap_applied?: boolean;
  kind:
    | "sticker"
    | "instant"
    | "guaranteed_cashback"
    | "wallet_cashback"
    | "estimated_reward"
    | "total";
  source_url?: string;
  checked_at?: string;
}

export interface CalculationTrace {
  store: string;
  store_display: string;
  card_name: string;
  sticker_price_inr: number;
  pay_now_inr: number;
  effective_guaranteed_inr: number;
  effective_after_wallet_inr: number;
  effective_estimated_inr: number;
  redemption_preference: string;
  assumption_note: string;
  steps: CalculationStep[];
}

export interface CardEligibilityMatch {
  card_name: string;
  bank_name: string;
  card_network: string;
  eligible: boolean;
  reason: string;
  supporting_clause: string;
}

export interface RedemptionBreakdownOption {
  option_id: string;
  label: string;
  value_inr: number;
  inr_per_unit: string;
  tier?: string;
  condition: string;
  transfer_ratio?: string | null;
  redemption_fee_inr?: number;
  is_estimate?: boolean;
}

export interface EvaluatedOfferItem {
  offer_id: string;
  store: string;
  title: string;
  group: string;
  benefit_type: string;
  headline: string;
  who_gets_it: string;
  how_much: string;
  minimum_text: string;
  payment_mode_label: string;
  what_you_receive: string;
  valid_till?: string | null;
  limits?: string | null;
  source_url: string;
  checked_at: string;
  freshness_label: string;
  supporting_clause: string;
  conflict_note?: string | null;
  is_guaranteed: boolean;
  is_estimated: boolean;
  merchant_locked?: string | null;
  liquidity_note?: string | null;
  eligible_for_product: boolean;
  product_ineligible_reason?: string | null;
  eligible_for_price: boolean;
  price_ineligible_reason?: string | null;
  computed_amount_inr?: number | null;
  cap_applied?: boolean;
  terms_complete: boolean;
  missing_terms_reason?: string | null;
  matches_user_card: boolean;
  matching_user_cards: string[];
  db_card_matches?: CardEligibilityMatch[];
  condition_assumed?: string | null;
  alternate_condition?: string | null;
  is_expired?: boolean;
  layer: "merchant_offer" | "card_reward";
  units_earned: number;
  unit_name: string;
  redemption_breakdown: RedemptionBreakdownOption[];
  conservative_inr?: number | null;
  typical_inr?: number | null;
  best_case_inr?: number | null;
  best_use_reason: string;
  devaluation_note?: string | null;
  last_verified?: string | null;
}

export interface CardPaymentRoute {
  card_name: string;
  bank_name: string;
  card_network: string;
  is_owned: boolean;
  pay_now_inr: number;
  instant_discount_inr: number;
  guaranteed_cashback_inr: number;
  wallet_cashback_inr: number;
  wallet_merchant_lock?: string | null;
  estimated_rewards_inr: number;
  effective_guaranteed_inr: number;
  effective_after_wallet_inr: number;
  effective_estimated_inr: number;
  total_benefit_vs_sticker_inr: number;
  points_earned: number;
  unit_name: string;
  applied_merchant_offer_id?: string | null;
  applied_merchant_offer_title?: string | null;
  applied_payment_mode: string;
  condition_assumed?: string | null;
  alternate_condition?: string | null;
  redemption_breakdown: RedemptionBreakdownOption[];
  best_use_reason: string;
  arithmetic_line: string;
  summary_line: string;
  calculation_trace: CalculationTrace;
}

export interface UniversalStoreOfferSummary {
  store: string;
  store_display: string;
  url: string;
  offer_status: OfferStatus;
  status_note: string;
  checked_at: string;
  freshness_label: string;
  seller_name?: string | null;
  delivery_estimate?: string | null;
  pdp_notes: string[];
  sticker_price_inr: number;
  has_owned_cards: boolean;
  best_route: CardPaymentRoute;
  best_unowned_route?: CardPaymentRoute | null;
  all_card_routes: CardPaymentRoute[];
  offers_for_my_cards: EvaluatedOfferItem[];
  gift_card_offers: EvaluatedOfferItem[];
  bank_credit_offers: EvaluatedOfferItem[];
  bank_debit_offers: EvaluatedOfferItem[];
  emi_offers: EvaluatedOfferItem[];
  wallet_upi_coupons: EvaluatedOfferItem[];
  rewards_you_earn: EvaluatedOfferItem[];
  couldn_t_verify: EvaluatedOfferItem[];
}

export interface UniversalStoreRankingResult {
  cheapest_sticker_store?: string | null;
  cheapest_sticker_display?: string | null;
  cheapest_sticker_price_inr?: number | null;
  cheapest_effective_store?: string | null;
  cheapest_effective_display?: string | null;
  cheapest_effective_price_inr?: number | null;
  comparison_headline: string;
  ranked_stores: UniversalStoreOfferSummary[];
}

export interface PriceObservationPoint {
  observed_at: string;
  retailer: string;
  listed_price: number;
  coupon_discount: number;
  best_bank_discount: number;
  in_stock: boolean;
}

export interface PriceHistoryResponse {
  canonical_product_id: string;
  days: number;
  observations: PriceObservationPoint[];
}

export interface ExchangeComparisonResponse {
  marketplace_option: {
    label: string;
    gross_value: number;
    haircut_pct: number;
    net_value: number;
    effective_upgrade_cost: number;
  };
  external_option: {
    label: string;
    gross_value: number;
    haircut_pct: number;
    net_value: number;
    effective_upgrade_cost: number;
  };
  recommendation: string;
  reasoning: string;
}

export interface VaultItem {
  id: string;
  product_name: string;
  retailer: string | null;
  purchase_date: string;
  price_paid: number;
  seller_name: string | null;
  invoice_number: string | null;
  warranty_months: number;
  warranty_expiry_date: string;
  days_remaining: number;
}
