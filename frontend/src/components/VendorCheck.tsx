"use client";

import { useEffect, useRef, useState } from "react";
import { ArrowUpRight, BadgeCheck, CircleHelp, Minus, Plus, ShieldAlert, ShieldCheck } from "lucide-react";
import { Sheet } from "@/components/ui/Sheet";
import { checkVendor } from "@/lib/api";
import { StoreRankingChoice, VendorReport, VendorVoice } from "@/lib/types";

export type VendorReports = Record<string, VendorReport>;

const GOOGLE = /^https?:\/\/(www\.)?google\./;
export const hasSeller = (s: StoreRankingChoice) => !!s.seller_name && !/not stated|direct merchant|unknown/i.test(s.seller_name);
export const storeKey = (s: StoreRankingChoice) => `store:${GOOGLE.test(s.url || "") ? s.store_name : s.retailer}`;
export const sellerKey = (s: StoreRankingChoice) => `seller:${s.seller_name}`;

/** Checks each shop and marketplace seller once. Results appear one by one. */
export function useVendorReports(stores: StoreRankingChoice[], brand: string): VendorReports {
  const [reports, setReports] = useState<VendorReports>({});
  const asked = useRef<Record<string, boolean>>({});
  useEffect(() => {
    const ask = (key: string, req: Parameters<typeof checkVendor>[0]) => {
      if (asked.current[key]) return;
      asked.current[key] = true;
      checkVendor(req).then(
        (r) => setReports((prev) => ({ ...prev, [key]: r })),
        () => { asked.current[key] = false; } // asked again when the list changes
      );
    };
    stores.slice(0, 14).forEach((s) => {
      ask(storeKey(s), { name: s.store_name || s.retailer, url: s.url, kind: "store", brand });
      if (hasSeller(s)) ask(sellerKey(s), { name: s.seller_name!, kind: "seller", brand, market: s.retailer });
    });
  }, [stores, brand]);
  return reports;
}

/** 0: nothing speaks against it. 1: a known store, but watch the seller. 2: a shop little is known about. 3: be careful. */
export function vendorRisk(s: StoreRankingChoice, reports: VendorReports): number {
  const shop = reports[storeKey(s)]?.verdict;
  if (shop === "careful") return 3;
  if (shop === "unknown") return 2;
  return hasSeller(s) && reports[sellerKey(s)]?.verdict === "careful" ? 1 : 0;
}

const LOOK = {
  strong: { tone: "bg-mark text-mark-fg", Icon: ShieldCheck },
  fair: { tone: "bg-mark text-mark-fg", Icon: ShieldCheck },
  mixed: { tone: "bg-warn-subtle text-warn", Icon: ShieldAlert },
  careful: { tone: "bg-danger-subtle text-danger", Icon: ShieldAlert },
  unknown: { tone: "bg-surface-2 text-muted", Icon: CircleHelp },
};
const PARTS: Array<[string, string]> = [["orders", "Real orders"], ["reviews", "Review sites"], ["buyers", "Buyers' posts"], ["record", "Track record"], ["openness", "Openness"]];

export function Voices({ voices }: { voices: VendorVoice[] }) {
  return (
    <ul className="space-y-2.5">
      {voices.map((v) => (
        <li key={v.url + v.quote} className="flex gap-2.5 text-[14px] leading-snug">
          {v.kind === "praise" ? <Plus aria-label="Praise" className="mt-0.5 h-4 w-4 shrink-0 text-save" /> : <Minus aria-label="Complaint" className="mt-0.5 h-4 w-4 shrink-0 text-danger" />}
          <span className="min-w-0">
            “{v.quote}”{" "}
            <a href={v.url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-0.5 whitespace-nowrap font-semibold text-muted hover:text-text">
              {v.site}{v.when ? `, ${v.when}` : ""} <ArrowUpRight className="h-3 w-3" />
            </a>
          </span>
        </li>
      ))}
    </ul>
  );
}

/** A small label that opens everything we found about a shop or seller. */
export function VendorBadge({ report: r, label }: { report?: VendorReport; label?: string }) {
  const [open, setOpen] = useState(false);
  if (!r) return null;
  const { tone, Icon } = LOOK[r.verdict];
  const voices = [...r.voices].sort((a, b) => a.kind.localeCompare(b.kind)); // complaints first
  return (
    <>
      <button type="button" onClick={() => setOpen(true)} aria-label={`About ${r.name}: ${r.headline}`}
        className={`inline-flex min-h-[28px] max-w-full items-center gap-1 rounded-full px-2.5 text-[12px] font-semibold tracking-normal ${tone}`}>
        <Icon className="h-3.5 w-3.5 shrink-0" />
        <span className="truncate">{label ? `${label}: ` : ""}{r.headline}</span>
        {r.score != null && <span className="money opacity-80">{r.score}</span>}
      </button>
      <Sheet open={open} onClose={() => setOpen(false)} title={r.name} description={r.score != null ? `${r.headline}, ${r.score} of 100` : r.headline}>
        <div className="space-y-6">
          {Object.keys(r.parts).length > 0 && (
            <dl className="space-y-2.5 rounded-[20px] bg-bg p-4">
              {PARTS.filter(([k]) => r.parts[k] != null).map(([k, name]) => (
                <div key={k} className="grid grid-cols-[104px_1fr_28px] items-center gap-3 text-[13px]">
                  <dt className="text-muted">{name}</dt>
                  <dd className="h-1.5 overflow-hidden rounded-full bg-surface-3">
                    <span className={`block h-full rounded-full ${r.parts[k] >= 50 ? "bg-save" : r.parts[k] >= 35 ? "bg-warn" : "bg-danger"}`} style={{ width: `${r.parts[k]}%` }} />
                  </dd>
                  <dd className="money text-right font-semibold">{r.parts[k]}</dd>
                </div>
              ))}
            </dl>
          )}
          {r.verdict === "unknown" && <p className="text-[14px]">Too few independent reviews to give a score. Prefer cash on delivery, or a store with a record.</p>}
          {r.good.length + r.bad.length > 0 && (
            <ul className="space-y-2 text-[14px] leading-snug">
              {r.bad.map((t) => <li key={t} className="flex gap-2.5"><ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-warn" />{t}</li>)}
              {r.good.map((t) => <li key={t} className="flex gap-2.5"><BadgeCheck className="mt-0.5 h-4 w-4 shrink-0 text-save" />{t}</li>)}
            </ul>
          )}
          {r.feedback?.percent != null && (
            <a href={r.feedback.url} target="_blank" rel="noreferrer" className="block rounded-[20px] bg-bg p-4">
              <p className="money text-[28px] font-semibold leading-none tracking-[-0.03em]">{r.feedback.percent}%</p>
              <p className="mt-1.5 text-[13px] text-muted">of {r.feedback.count.toLocaleString("en-IN")} buyers rated this seller positive on {r.feedback.market} in the last 12 months. Good sellers keep 90% or more.</p>
            </a>
          )}
          {r.ratings.length > 0 && (
            <section>
              <h3 className="mb-1 text-[15px] font-semibold">Review sites</h3>
              <ul className="divide-y divide-border">
                {r.ratings.map((x) => (
                  <li key={x.site}>
                    <a href={x.url} target="_blank" rel="noreferrer" className="flex min-h-[44px] items-center justify-between gap-3 text-[14px]">
                      <span className="font-medium">{x.site} <span className="font-normal text-muted">{x.count.toLocaleString("en-IN")} reviews</span></span>
                      <span className="money whitespace-nowrap font-semibold">{x.stars} <span className="font-normal text-muted">usual {x.typical}</span></span>
                    </a>
                  </li>
                ))}
              </ul>
              <p className="mt-1 text-[12px] text-muted">Unhappy buyers post more often, so we compare with what large Indian stores get on the same site.</p>
            </section>
          )}
          {voices.length > 0 && (
            <section>
              <h3 className="mb-2.5 text-[15px] font-semibold">In buyers&apos; words</h3>
              <Voices voices={voices} />
            </section>
          )}
          <p className="text-[12px] leading-relaxed text-muted">
            From public pages, checked {new Date(r.checked_at).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" })}. Nobody can pay to change it. The shop&apos;s own testimonials and adverts are not counted.
          </p>
        </div>
      </Sheet>
    </>
  );
}
