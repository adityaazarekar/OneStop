"use client";

import React from "react";

export interface HonestListingViewProps {
  store: string;
  url: string;
  title: string;
  displayed_price: string;
  verification_state: "Verified" | "Unconfirmed" | "Needs review";
  agreeing_sources: string[];
  conflicting_values?: string[];
  as_of_display: string;
  store_support_status?: string;
  in_stock: string;
  seller_name: string;
  is_recommended_winner: boolean;
}

export function HonestListingCard({ item }: { item: HonestListingViewProps }) {
  const badgeColor =
    item.verification_state === "Verified"
      ? "bg-emerald-950/70 text-emerald-300 border-emerald-700"
      : item.verification_state === "Unconfirmed"
        ? "bg-amber-950/70 text-amber-300 border-amber-700"
        : "bg-rose-950/70 text-rose-300 border-rose-700";

  // Hard UI guardrail: never render Best Price badge unless Verified AND recommended winner
  const showWinner = item.is_recommended_winner && item.verification_state === "Verified" && item.store_support_status !== "limited_support";

  return (
    <div className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-4 space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <span className="font-semibold text-zinc-100 uppercase tracking-wide text-sm">{item.store}</span>
          <span className={`rounded-full border px-2.5 py-0.5 text-xs font-medium ${badgeColor}`}>
            {item.verification_state}
          </span>
          {item.store_support_status === "limited_support" && (
            <span className="rounded-full border border-orange-700 bg-orange-950/70 px-2.5 py-0.5 text-xs font-medium text-orange-300">
              Limited support
            </span>
          )}
          {showWinner && (
            <span className="rounded-full bg-emerald-600 px-2.5 py-0.5 text-xs font-semibold text-white">
              Verified Best Price
            </span>
          )}
        </div>
        <span className="text-xs text-zinc-400">{item.as_of_display}</span>
      </div>

      <div className="flex items-baseline justify-between gap-4">
        <a href={item.url} target="_blank" rel="noreferrer" className="text-sm text-zinc-200 hover:underline line-clamp-1">
          {item.title}
        </a>
        <div className="text-right shrink-0">
          <div className="text-lg font-bold text-zinc-100">
            {item.verification_state === "Needs review" || item.displayed_price === "not verified"
              ? item.displayed_price
              : `₹${item.displayed_price}`}
          </div>
          {item.verification_state === "Unconfirmed" && (
            <div className="text-[11px] text-amber-400">Single source — unconfirmed (cannot win)</div>
          )}
        </div>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-zinc-400 pt-1 border-t border-zinc-800/80">
        <div>
          {item.agreeing_sources.length > 0 ? (
            <span>Sources agreeing: <strong className="text-zinc-300">{item.agreeing_sources.join(", ")}</strong></span>
          ) : item.conflicting_values && item.conflicting_values.length > 0 ? (
            <span className="text-rose-300">Conflicting values: ₹{item.conflicting_values.join(" vs ₹")}</span>
          ) : (
            <span>Sources: none verified</span>
          )}
        </div>
        <div>
          Stock: <span className="text-zinc-300">{item.in_stock}</span> · Seller: <span className="text-zinc-300">{item.seller_name}</span>
        </div>
      </div>
    </div>
  );
}
