"use client";

import { useState } from "react";
import { ChevronDown, ChevronRight, ExternalLink, X } from "lucide-react";
import { StoreOffer, StoreOffersBundle } from "@/lib/types";
import { formatINR } from "@/lib/utils";

interface Props {
  bundle: StoreOffersBundle;
  storeLabel: string;
  defaultOpen?: boolean;
  onManageCards?: () => void;
}

function OfferRow({
  title,
  offers,
  onSelect,
  actionLabel,
  onAction,
}: {
  title: string;
  offers: StoreOffer[];
  onSelect: (o: StoreOffer) => void;
  actionLabel?: string;
  onAction?: () => void;
}) {
  if (!offers.length) return null;
  return (
    <div className="space-y-1.5">
      <div className="flex items-center justify-between gap-2">
        <span className="text-[12px] font-medium text-muted">{title}</span>
        {actionLabel && onAction && (
          <button
            type="button"
            onClick={onAction}
            className="text-[12px] font-medium text-accent hover:underline"
          >
            {actionLabel} ›
          </button>
        )}
      </div>
      <div className="flex gap-2 overflow-x-auto pb-1 snap-x">
        {offers.map((o) => {
          const isMuted = !o.eligible || o.is_expired;
          return (
            <button
              key={o.id}
              type="button"
              onClick={() => onSelect(o)}
              className={`snap-start flex-shrink-0 w-[220px] text-left rounded-[10px] border px-3 py-2.5 transition-colors duration-150 ${
                o.matches_user_card
                  ? "border-accent/60 bg-accent-subtle/40 hover:bg-accent-subtle/70"
                  : isMuted
                    ? "border-border bg-surface-2/60 opacity-75"
                    : "border-border bg-surface hover:bg-surface-2/60"
              }`}
            >
              <div className="flex items-start justify-between gap-1.5">
                <div className="min-w-0">
                  <div className="text-[13px] font-semibold text-accent font-mono tabular-nums truncate">
                    {o.display_headline}
                  </div>
                  <div className="text-[12px] font-medium text-text line-clamp-1 mt-0.5">
                    {o.instrument}
                  </div>
                </div>
                <ChevronRight strokeWidth={1.5} className="w-3.5 h-3.5 text-muted flex-shrink-0 mt-1" />
              </div>
              <div className="text-[11px] text-muted line-clamp-2 mt-1">
                {o.eligible ? o.display_subtitle : o.ineligible_reason || "Not eligible"}
              </div>
              <div className="mt-1.5 pt-1.5 border-t border-border/60 flex items-center justify-between text-[11px] text-muted">
                <span>{o.payment_mode}</span>
                {o.matches_user_card && <span className="text-accent font-medium">Your card</span>}
              </div>
            </button>
          );
        })}
      </div>
    </div>
  );
}

export function StoreOffersPanel({ bundle, storeLabel, defaultOpen = false, onManageCards }: Props) {
  const [open, setOpen] = useState(defaultOpen);
  const [selected, setSelected] = useState<StoreOffer | null>(null);

  const maxSaving = Number(bundle.best_stack?.max_justified_saving_inr || 0);
  const hasAnyOffers =
    bundle.offers_for_my_cards.length +
      bundle.gift_card_offers.length +
      bundle.bank_credit_offers.length +
      bundle.bank_debit_offers.length +
      bundle.emi_offers.length +
      bundle.upi_wallet_offers.length +
      bundle.coupon_offers.length >
    0;

  if (!hasAnyOffers && bundle.unparsed_offers.length === 0) return null;

  return (
    <div className="pt-2">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className="inline-flex items-center gap-1.5 text-[12px] font-medium text-accent hover:underline"
      >
        <span>
          {maxSaving > 0
            ? `Save up to ${formatINR(maxSaving)} extra with offers`
            : "View offers"}
        </span>
        <ChevronDown
          strokeWidth={1.75}
          className={`w-3.5 h-3.5 transition-transform duration-200 ${open ? "rotate-180" : ""}`}
        />
        <span className="text-[11px] font-normal text-muted ml-1">
          · {bundle.freshness_label}
        </span>
      </button>

      {open && (
        <div className="mt-2.5 rounded-[10px] border border-border bg-surface-2/40 p-3 space-y-3">
          {maxSaving > 0 && (
            <div className="rounded-[8px] border border-accent/30 bg-accent-subtle/40 px-3 py-2 text-[12px] space-y-1">
              <div className="font-mono tabular-nums font-medium text-text">
                {bundle.best_stack.arithmetic_explanation}
              </div>
              {bundle.best_stack.mutual_exclusion_note && (
                <div className="text-muted text-[11px]">
                  {bundle.best_stack.mutual_exclusion_note}
                </div>
              )}
            </div>
          )}

          <OfferRow
            title="Offers for my cards"
            offers={bundle.offers_for_my_cards}
            onSelect={setSelected}
            actionLabel="Manage cards"
            onAction={onManageCards}
          />
          <OfferRow
            title="Gift Card Offers"
            offers={bundle.gift_card_offers}
            onSelect={setSelected}
          />
          <OfferRow
            title="Bank Offers (Credit Card)"
            offers={bundle.bank_credit_offers}
            onSelect={setSelected}
            actionLabel={bundle.offers_for_my_cards.length === 0 ? "Offers for my cards" : undefined}
            onAction={onManageCards}
          />
          <OfferRow
            title="Bank Offers (Debit Card)"
            offers={bundle.bank_debit_offers}
            onSelect={setSelected}
          />
          <OfferRow
            title="EMI Offers"
            offers={bundle.emi_offers}
            onSelect={setSelected}
          />
          <OfferRow
            title="UPI & Coupons"
            offers={[...bundle.upi_wallet_offers, ...bundle.coupon_offers]}
            onSelect={setSelected}
          />

          {bundle.unparsed_offers.length > 0 && (
            <div className="text-[11px] text-muted pt-1 border-t border-border/60">
              {bundle.unparsed_offers.length} page teaser{bundle.unparsed_offers.length === 1 ? "" : "s"} excluded (terms not available on product page).
            </div>
          )}
        </div>
      )}

      {/* Selected Offer Terms & Arithmetic Drawer */}
      {selected && (
        <div
          className="fixed inset-0 z-50 flex items-end sm:items-center justify-center bg-black/40 p-4"
          role="dialog"
          aria-modal="true"
          aria-label={`${selected.instrument} offer details`}
          onClick={() => setSelected(null)}
        >
          <div
            className="w-full max-w-md rounded-[12px] border border-border bg-surface p-5 space-y-3 shadow-popover"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-start justify-between gap-3">
              <div>
                <div className="text-[11px] font-medium text-muted uppercase tracking-wide">
                  {storeLabel} · {selected.payment_mode}
                </div>
                <h3 className="text-[16px] font-semibold text-text mt-0.5">
                  {selected.instrument}
                </h3>
              </div>
              <button
                type="button"
                onClick={() => setSelected(null)}
                aria-label="Close offer details"
                className="p-1.5 rounded-[8px] text-muted hover:bg-surface-2 hover:text-text"
              >
                <X strokeWidth={1.75} className="w-4 h-4" />
              </button>
            </div>

            <div className="rounded-[8px] border border-border bg-surface-2/60 p-3 space-y-1">
              <div className="text-[15px] font-semibold font-mono tabular-nums text-accent">
                {selected.display_headline}
              </div>
              {selected.arithmetic_line && (
                <div className="text-[12px] font-mono tabular-nums text-text">
                  {selected.arithmetic_line}
                </div>
              )}
              {selected.point_value_assumption && (
                <div className="text-[11px] text-muted">
                  Assumption: {selected.point_value_assumption}
                </div>
              )}
            </div>

            {selected.conditional_variants && selected.conditional_variants.length > 0 && (
              <div className="space-y-1.5">
                <div className="text-[12px] font-medium text-text">Condition-dependent payout</div>
                {selected.conditional_variants.map((cv) => (
                  <div
                    key={cv.label}
                    className="flex items-center justify-between text-[12px] rounded-[8px] border border-border px-2.5 py-1.5"
                  >
                    <span className="text-muted">{cv.label}</span>
                    <span className="font-mono tabular-nums font-medium text-text">
                      {formatINR(Number(cv.amount_inr))}
                    </span>
                  </div>
                ))}
              </div>
            )}

            <div className="text-[12px] text-muted space-y-1">
              <div>
                <span className="font-medium text-text">Terms: </span>
                {selected.raw_terms_text}
              </div>
              {selected.min_purchase && Number(selected.min_purchase) > 0 && (
                <div>Minimum purchase: {formatINR(Number(selected.min_purchase))}</div>
              )}
              {selected.cap && Number(selected.cap) > 0 && (
                <div>Discount cap: {formatINR(Number(selected.cap))}</div>
              )}
              {selected.exclusions.length > 0 && (
                <div className="text-warn">Excludes: {selected.exclusions.join(", ")}</div>
              )}
              {selected.validity && <div>{selected.validity}</div>}
            </div>

            <div className="flex items-center justify-between pt-2 border-t border-border text-[12px]">
              <span className="text-muted">{bundle.freshness_label}</span>
              {selected.source_url && (
                <a
                  href={selected.source_url}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1 font-medium text-accent hover:underline"
                >
                  <span>Source terms</span>
                  <ExternalLink strokeWidth={1.5} className="w-3.5 h-3.5" />
                </a>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
