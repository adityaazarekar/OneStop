"use client";

import { useState } from "react";
import {
  ChevronDown,
  ChevronRight,
  ExternalLink,
  LayoutGrid,
  List,
  X,
} from "lucide-react";
import {
  CalculationTrace,
  EvaluatedOfferItem,
  UniversalStoreOfferSummary,
} from "@/lib/types";
import { BrandMark } from "@/components/BrandMark";
import { StatusTag } from "@/components/StatusTag";
import { formatINR } from "@/lib/utils";

interface Props {
  summary: UniversalStoreOfferSummary;
  defaultOpen?: boolean;
  onManageCards?: () => void;
  onOpenTrace: (trace: CalculationTrace) => void;
}

function OfferTile({
  item,
  onSelect,
}: {
  item: EvaluatedOfferItem;
  onSelect: (o: EvaluatedOfferItem) => void;
}) {
  const muted = !item.terms_complete || !item.eligible_for_product || !item.eligible_for_price || item.is_expired;
  const isNoCostEmi = item.benefit_type === "NO_COST_EMI";
  const tagKind = item.merchant_locked
    ? "wallet"
    : item.is_guaranteed
      ? "guaranteed"
      : item.is_estimated
        ? "estimated"
        : isNoCostEmi
          ? "neutral"
          : muted
            ? "close"
            : "neutral";
  const tagLabel = item.merchant_locked
    ? "Store wallet"
    : item.is_guaranteed
      ? "Guaranteed"
      : item.is_estimated
        ? "Estimated"
        : isNoCostEmi
          ? "EMI option"
          : !item.eligible_for_product
            ? "Excluded"
            : !item.eligible_for_price
              ? "Min not met"
              : "Unverified";

  return (
    <button
      type="button"
      onClick={() => onSelect(item)}
      className={`snap-start flex-shrink-0 w-[264px] sm:w-[276px] text-left rounded-[14px] p-3.5 flex flex-col justify-between gap-2.5 transition-all duration-150 ${
        item.matches_user_card && !muted
          ? "bg-accent-subtle/65 ring-1 ring-accent/35 hover:bg-accent-subtle"
          : muted
            ? "bg-surface-2/60 opacity-80 hover:opacity-100"
            : "bg-surface ring-1 ring-border/80 hover:bg-surface-2/60"
      }`}
    >
      <div className="space-y-2">
        <div className="flex items-start justify-between gap-2">
          <div className="flex items-center gap-2 min-w-0">
            <BrandMark name={item.who_gets_it || item.title} size="sm" />
            <StatusTag kind={tagKind} label={tagLabel} compact />
          </div>
          <ChevronRight strokeWidth={1.75} className="w-4 h-4 text-muted flex-shrink-0 mt-0.5" />
        </div>

        {/* Full headline & card name ALWAYS wrap visibly — never truncated */}
        <div className="money text-[15px] font-semibold text-accent leading-snug break-words">
          {item.headline}
        </div>
        <div className="text-[13px] font-semibold text-text leading-snug break-words">
          {item.who_gets_it}
        </div>
        <div className="text-[12px] text-muted leading-snug break-words">
          {!item.eligible_for_product
            ? item.product_ineligible_reason
            : !item.eligible_for_price
              ? item.price_ineligible_reason
              : item.how_much}
        </div>
      </div>

      <div className="pt-2 border-t border-border/60 flex items-center justify-between gap-2 text-[11px] text-muted">
        <span className="leading-snug">{item.payment_mode_label}</span>
        {item.matches_user_card && (
          <span className="text-accent font-semibold whitespace-nowrap">Your card</span>
        )}
      </div>
    </button>
  );
}

function OfferGroupRow({
  title,
  items,
  listMode,
  onSelect,
}: {
  title: string;
  items: EvaluatedOfferItem[];
  listMode: boolean;
  onSelect: (o: EvaluatedOfferItem) => void;
}) {
  if (!items.length) return null;
  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between gap-2">
        <h4 className="text-[12px] font-semibold text-muted tracking-wide uppercase">
          {title} <span className="font-normal">({items.length})</span>
        </h4>
      </div>

      {listMode ? (
        <div className="divide-y divide-border/70 rounded-[12px] bg-surface ring-1 ring-border/70 overflow-hidden">
          {items.map((item) => (
            <button
              key={item.offer_id}
              type="button"
              onClick={() => onSelect(item)}
              className="w-full text-left px-3.5 py-3 flex items-start justify-between gap-3 hover:bg-surface-2/60 transition-colors"
            >
              <div className="flex items-start gap-2.5 min-w-0">
                <BrandMark name={item.who_gets_it || item.title} size="sm" className="mt-0.5" />
                <div className="min-w-0 space-y-0.5">
                  <div className="text-[13px] font-semibold text-text leading-snug break-words">
                    {item.who_gets_it}
                  </div>
                  <div className="text-[12px] text-muted leading-snug break-words">
                    {item.how_much} · {item.payment_mode_label}
                  </div>
                </div>
              </div>
              <div className="money text-[13px] font-semibold text-accent text-right flex-shrink-0 max-w-[140px] leading-snug">
                {item.headline}
              </div>
            </button>
          ))}
        </div>
      ) : (
        <div className="flex gap-2.5 overflow-x-auto pb-1.5 pr-4 snap-scroll-x">
          {items.map((item) => (
            <OfferTile key={item.offer_id} item={item} onSelect={onSelect} />
          ))}
        </div>
      )}
    </div>
  );
}

function DetailRow({ label, value }: { label: string; value?: string | null }) {
  if (!value) return null;
  return (
    <div className="grid grid-cols-[118px_1fr] gap-2 py-2 border-b border-border/60 last:border-b-0 text-[13px]">
      <span className="text-muted">{label}</span>
      <span className="text-text font-medium break-words">{value}</span>
    </div>
  );
}

export function UniversalStoreOffersPanel({
  summary,
  defaultOpen = false,
  onManageCards,
  onOpenTrace,
}: Props) {
  const [open, setOpen] = useState(defaultOpen);
  const [onlyMyCards, setOnlyMyCards] = useState(false);
  const [showAllCardRoutes, setShowAllCardRoutes] = useState(false);
  const [listMode, setListMode] = useState(false);
  const [selected, setSelected] = useState<EvaluatedOfferItem | null>(null);

  const br = summary.best_route;
  const savings = br.total_benefit_vs_sticker_inr;

  const statusTag =
    summary.offer_status === "OFFERS_BLOCKED"
      ? { kind: "close" as const, label: "Offers blocked — rewards shown" }
      : summary.offer_status === "OFFERS_PARTIAL"
        ? { kind: "close" as const, label: "Partial offers read" }
        : summary.offer_status === "NO_OFFERS_FOUND"
          ? { kind: "neutral" as const, label: "No store offers · rewards shown" }
          : { kind: "exact" as const, label: "Offers read" };

  const visibleGift = onlyMyCards ? [] : summary.gift_card_offers;
  const visibleCredit = onlyMyCards
    ? summary.bank_credit_offers.filter((x) => x.matches_user_card)
    : summary.bank_credit_offers;
  const visibleDebit = onlyMyCards
    ? summary.bank_debit_offers.filter((x) => x.matches_user_card)
    : summary.bank_debit_offers;
  const visibleEmi = onlyMyCards
    ? summary.emi_offers.filter((x) => x.matches_user_card)
    : summary.emi_offers;
  const visibleWallet = onlyMyCards ? [] : summary.wallet_upi_coupons;
  const visibleRewards = onlyMyCards
    ? summary.rewards_you_earn.filter((x) => x.matches_user_card)
    : summary.rewards_you_earn;

  return (
    <div className="pt-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          aria-expanded={open}
          className="inline-flex items-center gap-1.5 min-h-[36px] text-[13px] font-semibold text-accent hover:underline"
        >
          <span>
            {summary.has_owned_cards && savings > 0
              ? `Save up to ${formatINR(savings)} with ${br.card_name}`
              : "View offers & rewards"}
          </span>
          <ChevronDown
            strokeWidth={2}
            className={`w-4 h-4 transition-transform duration-200 ${open ? "rotate-180" : ""}`}
          />
        </button>

        <div className="flex flex-wrap items-center gap-2 text-[11px] text-muted">
          <StatusTag kind={statusTag.kind} label={statusTag.label} compact />
          <span>{summary.freshness_label}</span>
        </div>
      </div>

      {open && (
        <div className="mt-3 rounded-[14px] bg-surface-2/60 p-3.5 sm:p-4 space-y-4 animate-expand-in">
          {/* Best-way-to-pay summary bar */}
          <div className="rounded-[12px] bg-surface p-3.5 flex flex-col sm:flex-row sm:items-center justify-between gap-3 ring-1 ring-border/70">
            <div className="space-y-1 min-w-0">
              <div className="text-[13px] font-semibold text-text leading-snug">
                {summary.has_owned_cards
                  ? `Best way to pay: ${br.card_name}`
                  : "Add your cards to see exact store discounts & rewards"}
              </div>
              <div className="text-[12px] text-muted leading-snug">
                {br.summary_line}
              </div>
              {br.condition_assumed && (
                <div className="text-[11px] text-warn font-medium">
                  {br.condition_assumed}
                  {br.alternate_condition ? ` · ${br.alternate_condition}` : ""}
                </div>
              )}
            </div>
            <button
              type="button"
              onClick={() => onOpenTrace(br.calculation_trace)}
              className="self-start sm:self-center min-h-[36px] px-3 rounded-[9px] bg-accent-subtle text-accent text-[12px] font-semibold hover:bg-accent hover:text-accent-fg transition-colors whitespace-nowrap"
            >
              See the maths
            </button>
          </div>

          {/* Filter controls */}
          <div className="flex flex-wrap items-center justify-between gap-2 text-[12px]">
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                onClick={() => setOnlyMyCards((v) => !v)}
                className={`min-h-[34px] px-3 rounded-full font-medium transition-colors ${
                  onlyMyCards
                    ? "bg-accent text-accent-fg"
                    : "bg-surface text-text ring-1 ring-border/80 hover:bg-surface-3"
                }`}
              >
                Offers for my cards
              </button>
              <button
                type="button"
                onClick={() => setShowAllCardRoutes((v) => !v)}
                className={`min-h-[34px] px-3 rounded-full font-medium transition-colors ${
                  showAllCardRoutes
                    ? "bg-text text-bg"
                    : "bg-surface text-text ring-1 ring-border/80 hover:bg-surface-3"
                }`}
              >
                {showAllCardRoutes ? "Hide card ranking" : "Show all cards"}
              </button>
              {onManageCards && (
                <button
                  type="button"
                  onClick={onManageCards}
                  className="min-h-[34px] px-2 text-accent font-medium hover:underline"
                >
                  Edit my cards
                </button>
              )}
            </div>

            <button
              type="button"
              onClick={() => setListMode((v) => !v)}
              className="inline-flex items-center gap-1.5 min-h-[34px] px-2.5 rounded-[8px] text-muted hover:text-text hover:bg-surface"
              aria-label="Toggle list view"
            >
              {listMode ? <LayoutGrid className="w-3.5 h-3.5" /> : <List className="w-3.5 h-3.5" />}
              <span>{listMode ? "Cards view" : "See all"}</span>
            </button>
          </div>

          {showAllCardRoutes && (
            <div className="rounded-[12px] bg-surface ring-1 ring-border/70 divide-y divide-border/60 overflow-hidden">
              {summary.all_card_routes.slice(0, 12).map((route) => (
                <button
                  key={route.card_name}
                  type="button"
                  onClick={() => onOpenTrace(route.calculation_trace)}
                  className="w-full px-3.5 py-2.5 flex items-center justify-between gap-3 text-left hover:bg-surface-2/60 transition-colors"
                >
                  <div className="flex items-center gap-2.5 min-w-0">
                    <BrandMark name={`${route.bank_name} ${route.card_name}`} size="sm" />
                    <div className="min-w-0">
                      <div className="text-[13px] font-medium text-text leading-snug">
                        {route.card_name}
                        {route.is_owned && (
                          <span className="ml-2 text-[11px] font-semibold text-accent">Owned</span>
                        )}
                      </div>
                      <div className="text-[11px] text-muted leading-snug">
                        {route.summary_line}
                      </div>
                    </div>
                  </div>
                  <div className="text-right flex-shrink-0">
                    <div className="money text-[14px] font-semibold text-text">
                      {formatINR(route.effective_estimated_inr)}
                    </div>
                    {route.total_benefit_vs_sticker_inr > 0 && (
                      <div className="money text-[11px] text-accent">
                        −{formatINR(route.total_benefit_vs_sticker_inr)}
                      </div>
                    )}
                  </div>
                </button>
              ))}
            </div>
          )}

          {summary.status_note && summary.offer_status !== "OFFERS_READ" && (
            <p className="text-[12px] text-muted">{summary.status_note}</p>
          )}

          <OfferGroupRow
            title="Offers for my cards"
            items={summary.offers_for_my_cards}
            listMode={listMode}
            onSelect={setSelected}
          />
          <OfferGroupRow
            title="Gift cards"
            items={visibleGift}
            listMode={listMode}
            onSelect={setSelected}
          />
          <OfferGroupRow
            title="Bank offers · Credit"
            items={visibleCredit}
            listMode={listMode}
            onSelect={setSelected}
          />
          <OfferGroupRow
            title="Bank offers · Debit"
            items={visibleDebit}
            listMode={listMode}
            onSelect={setSelected}
          />
          <OfferGroupRow
            title="EMI offers"
            items={visibleEmi}
            listMode={listMode}
            onSelect={setSelected}
          />
          <OfferGroupRow
            title="Wallet, UPI & coupons"
            items={visibleWallet}
            listMode={listMode}
            onSelect={setSelected}
          />
          <OfferGroupRow
            title="Rewards you'd earn"
            items={visibleRewards}
            listMode={listMode}
            onSelect={setSelected}
          />

          {summary.couldn_t_verify.length > 0 && (
            <details className="pt-2 border-t border-border/70 text-[12px]">
              <summary className="cursor-pointer font-medium text-muted hover:text-text min-h-[32px] flex items-center">
                Couldn&apos;t verify ({summary.couldn_t_verify.length} — excluded from totals)
              </summary>
              <ul className="mt-2 space-y-2">
                {summary.couldn_t_verify.map((u) => (
                  <li
                    key={u.offer_id}
                    className="rounded-[10px] bg-surface px-3 py-2 flex items-start justify-between gap-3 ring-1 ring-border/60"
                  >
                    <div className="min-w-0 space-y-0.5">
                      <div className="text-[12px] font-medium text-text break-words">{u.title}</div>
                      <div className="text-[11px] text-muted break-words">
                        {u.missing_terms_reason || "Terms not available on product page"}
                      </div>
                    </div>
                    {u.source_url && (
                      <a
                        href={u.source_url}
                        target="_blank"
                        rel="noreferrer"
                        className="inline-flex items-center gap-1 text-[11px] text-accent font-medium hover:underline whitespace-nowrap flex-shrink-0"
                      >
                        <span>Terms</span>
                        <ExternalLink className="w-3 h-3" />
                      </a>
                    )}
                  </li>
                ))}
              </ul>
            </details>
          )}
        </div>
      )}

      {/* Detail Dialog */}
      {selected && (
        <div
          className="fixed inset-0 z-50 flex items-end sm:items-center justify-center bg-black/45 p-3 sm:p-5"
          role="dialog"
          aria-modal="true"
          aria-label={`${selected.who_gets_it} offer details`}
          onClick={() => setSelected(null)}
        >
          <div
            className="w-full max-w-lg max-h-[88vh] overflow-y-auto rounded-[18px] bg-surface p-5 sm:p-6 shadow-popover space-y-4 animate-fade-in-up"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-start justify-between gap-3">
              <div className="flex items-start gap-3 min-w-0">
                <BrandMark name={selected.who_gets_it || selected.title} size="lg" />
                <div className="min-w-0">
                  <div className="text-[12px] text-muted">{summary.store_display}</div>
                  <h3 className="font-display text-[20px] font-semibold text-text leading-tight mt-0.5">
                    {selected.who_gets_it}
                  </h3>
                  <div className="money text-[16px] font-semibold text-accent mt-1">
                    {selected.headline}
                  </div>
                </div>
              </div>
              <button
                type="button"
                onClick={() => setSelected(null)}
                aria-label="Close offer details"
                className="min-w-[40px] min-h-[40px] rounded-full flex items-center justify-center text-muted hover:bg-surface-2 hover:text-text"
              >
                <X className="w-5 h-5" />
              </button>
            </div>

            {selected.liquidity_note && (
              <div className="rounded-[10px] bg-warn-subtle text-warn px-3 py-2 text-[12px] font-medium">
                {selected.liquidity_note}
              </div>
            )}

            {selected.conflict_note && (
              <div className="rounded-[10px] bg-info-subtle text-info px-3 py-2 text-[12px]">
                {selected.conflict_note}
              </div>
            )}

            <div className="rounded-[12px] bg-surface-2/60 px-3.5 py-1">
              <DetailRow label="Who gets it" value={selected.who_gets_it} />
              <DetailRow label="How much" value={selected.how_much} />
              <DetailRow label="Minimum" value={selected.minimum_text} />
              <DetailRow label="Payment mode" value={selected.payment_mode_label} />
              <DetailRow label="What you receive" value={selected.what_you_receive} />
              <DetailRow label="Valid till" value={selected.valid_till} />
              <DetailRow label="Limits" value={selected.limits} />
              <DetailRow label="Checked" value={selected.freshness_label} />
              <DetailRow label="Condition" value={selected.condition_assumed} />
              <DetailRow label="Other case" value={selected.alternate_condition} />
            </div>

            {/* Earn vs Redeem 3-tier breakdown */}
            {selected.redemption_breakdown && selected.redemption_breakdown.length > 0 && (
              <div className="space-y-2">
                <div className="text-[13px] font-semibold text-text">
                  Redemption options
                  {selected.units_earned > 0 && (
                    <span className="font-normal text-muted ml-1">
                      ({selected.units_earned.toLocaleString("en-IN")} {selected.unit_name})
                    </span>
                  )}
                </div>
                <div className="space-y-1.5">
                  {selected.redemption_breakdown.map((opt) => (
                    <div
                      key={opt.option_id}
                      className="rounded-[10px] bg-surface-2/70 px-3 py-2 flex items-start justify-between gap-3 text-[12px]"
                    >
                      <div className="min-w-0 space-y-0.5">
                        <div className="font-semibold text-text">
                          {opt.label}
                          {opt.tier === "best" && (
                            <span className="ml-1.5 text-[10px] font-medium text-warn uppercase">
                              best case
                            </span>
                          )}
                          {opt.is_estimate && (
                            <span className="ml-1.5 text-[10px] font-medium text-info uppercase">
                              estimate
                            </span>
                          )}
                        </div>
                        <div className="text-muted leading-snug">{opt.condition}</div>
                        {opt.transfer_ratio && (
                          <div className="text-[11px] text-muted">Ratio: {opt.transfer_ratio}</div>
                        )}
                      </div>
                      <div className="money text-[13px] font-semibold text-text whitespace-nowrap">
                        ≈ {formatINR(opt.value_inr)}
                      </div>
                    </div>
                  ))}
                </div>
                {selected.best_use_reason && (
                  <p className="text-[12px] text-muted leading-relaxed">{selected.best_use_reason}</p>
                )}
                {selected.devaluation_note && (
                  <p className="text-[11px] text-warn leading-relaxed">
                    Note: {selected.devaluation_note}
                  </p>
                )}
              </div>
            )}

            {selected.supporting_clause && (
              <div className="text-[12px] text-muted space-y-1">
                <div className="font-semibold text-text">Supporting clause</div>
                <p className="leading-relaxed">{selected.supporting_clause}</p>
              </div>
            )}

            {selected.source_url && (
              <a
                href={selected.source_url}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1.5 text-[13px] font-semibold text-accent hover:underline"
              >
                <span>Open official terms</span>
                <ExternalLink className="w-3.5 h-3.5" />
              </a>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
