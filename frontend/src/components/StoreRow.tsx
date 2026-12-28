"use client";

import { useEffect, useRef, type ReactNode } from "react";
import { ArrowUpRight, Check, ChevronDown, Zap } from "lucide-react";
import { BrandMark } from "@/components/BrandMark";
import { hasSeller, sellerKey, storeKey, VendorBadge, VendorReports } from "@/components/VendorCheck";
import { mostSaved, WaysToPay } from "@/components/WaysToPay";
import { StoreOfferSummary, StoreRankingChoice } from "@/lib/types";
import { formatINR, retailerLabel } from "@/lib/utils";

import { storeDestination } from "@/lib/storeDestination";

export const storeName = (s: StoreRankingChoice) => retailerLabel(s.store_name || s.retailer);

/** The exact product, from a page whose price we trust. Stock is a separate question. */
export const isExact = (s: StoreRankingChoice) =>
  (s.store_bucket === "exact_match" || s.store_bucket === "lesser_known_store") &&
  !s.is_grey_import && !s.title_spec_conflict && !s.price_unconfirmed;

const known = (text?: string | null) => (text && !/not (stated|confirmed)|out of stock/i.test(text) ? text : null);

/** Minutes until delivery, to sort by. A store that does not say comes last. */
export function deliveryMinutes(s: StoreRankingChoice): number {
  const t = (known(s.eta_label) || "").toLowerCase();
  const n = Number(t.match(/\d+/)?.[0] || 0);
  if (/min/.test(t)) return n || 30;
  if (/hour|hr/.test(t)) return (n || 4) * 60;
  if (/today/.test(t)) return 600;
  if (/tomorrow/.test(t)) return 1440;
  if (/\d\s*day/.test(t)) return n * 1440;
  const date = t.match(/(\d{1,2})(?:st|nd|rd|th)?\s+([a-z]{3})|([a-z]{3})[a-z]*\s+(\d{1,2})/);
  if (!date) return Infinity;
  const now = new Date();
  const when = new Date(`${date[1] || date[4]} ${date[2] || date[3]} ${now.getFullYear()}`);
  if (isNaN(when.getTime())) return Infinity;
  if (when.getTime() < now.getTime() - 86_400_000) when.setFullYear(now.getFullYear() + 1);
  return (when.getTime() - now.getTime()) / 60_000;
}

/** "Quantity not confirmed (you picked 500 g)" -> "Check quantity"; "Pack: 2 (you picked 1)" -> "Pack 2, not 1". */
export function shortDifference(badge: string): string {
  return badge
    .replace(/^(.+?) not confirmed(?: on this page)?(?: \(.*\))?$/i, (_, what) => `Check ${what.toLowerCase().replace(/\bram\b/, "RAM")}`)
    .replace(/^(.+?): (.+?) \(you picked (.+)\)$/i, "$1 $2, not $3")
    .replace(/^(.+?): (.+?) \(not stated on your page\)$/i, "$1 $2")
    .replace(/^Different model:.*/i, "Different model")
    .replace(/^Imported version.*/i, "Imported version")
    .replace(/^Price seen in search results only$/i, "Price from Google")
    .replace(/^The store does not say if it is new$/i, "Check if new")
    .replace(/^Outlier price$/i, "Unusual price");
}

export function PriceLink({ url, name, price, strong, muted, about, label }: { url?: string; name: string; price: number | null; strong?: boolean; muted?: boolean; about?: boolean; label?: string }) {
  const amount = price ? `${about ? "~" : ""}${formatINR(price)}` : "";
  if (!url) return <span className="shrink-0 text-right text-muted">{amount}<small className="block">Store link unavailable</small></span>;
  return (
    <a href={url} target="_blank" rel="noreferrer" aria-label={`${label || "Open"} ${name}${amount ? `, ${amount}` : ""}`}
      className={`press money inline-flex min-h-[44px] shrink-0 items-center gap-1 rounded-full px-4 text-[16px] font-semibold tracking-[-0.01em] ${strong ? "bg-accent text-accent-fg" : muted ? "bg-surface-2 text-muted" : "bg-surface-2 text-text hover:bg-surface-3"}`}>
      <span>{amount || label || "See price"}{amount && label && <small className="block text-xs">{label}</small>}</span> <ArrowUpRight className="h-4 w-4 opacity-60" />
    </a>
  );
}

/** Every way to pay less at one shop, folded under its row. */
function OfferRow({ children, ...props }: React.HTMLAttributes<HTMLDivElement> & { children: ReactNode }) {
  const timer = useRef<number | undefined>(undefined);
  const rowRef = useRef<HTMLDivElement>(null);
  const hoverMatured = useRef(false);
  // Offers may arrive after the hover timer expires.
  useEffect(() => {
    const details = rowRef.current?.querySelector<HTMLDetailsElement>("details[data-offers]");
    if (hoverMatured.current && details) details.open = true;
  }, [children]);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  return (
    <div {...props} ref={rowRef}
      onPointerEnter={(event) => {
        if (event.pointerType !== "mouse") return;
        const row = event.currentTarget;
        window.clearTimeout(timer.current);
        timer.current = window.setTimeout(() => {
          hoverMatured.current = row.matches(":hover");
          const details = row.querySelector<HTMLDetailsElement>("details[data-offers]");
          if (details && hoverMatured.current) details.open = true;
        }, 1000);
      }}
      onPointerLeave={(event) => {
        if (event.pointerType !== "mouse") return;
        hoverMatured.current = false;
        window.clearTimeout(timer.current);
        const details = event.currentTarget.querySelector<HTMLDetailsElement>("details[data-offers]");
        if (details) details.open = false;
      }}>
      {children}
    </div>
  );
}

function Offers({ offers, about }: { offers?: StoreOfferSummary; about?: boolean }) {
  const saved = mostSaved(offers);
  if (!offers || !(saved > 0 || offers.ways_to_pay.emi.length > 0)) return <div className="h-4" />;
  return (
    <details data-offers className="group">
      <summary onClick={(e) => {
        if (e.detail && window.matchMedia("(hover: hover) and (pointer: fine)").matches) e.preventDefault();
      }} className="flex min-h-[44px] items-center gap-1 pb-1 pl-[74px] pr-4 text-[14px] font-semibold text-save sm:pl-[78px]">
        {saved > 0 ? `Save up to ${about ? "~" : ""}${formatINR(saved)} with offers` : "EMI plans"}
        <ChevronDown className="h-4 w-4 transition-transform duration-300 group-open:rotate-180" />
      </summary>
      <div className="bg-bg/70 px-4 py-5 sm:px-5"><WaysToPay summary={offers} /></div>
    </details>
  );
}

function PhotoTick() {
  return <span className="inline-flex items-center gap-0.5 rounded-full bg-surface-2 px-2 py-0.5 text-[11px] font-semibold text-save"><Check className="h-3 w-3" />Same photo</span>;
}

export function StoreRow({ store: s, offers, badges, isPick, pincode, i, vendors }: {
  store: StoreRankingChoice; offers?: StoreOfferSummary; badges: string[]; isPick: boolean; pincode: string; i: number; vendors: VendorReports;
}) {
  const name = storeName(s);
  const gone = s.in_stock === false;
  const dest = storeDestination(s.url, name, s.title, vendors[storeKey(s)]?.domain);
  const unsure = s.stock_confirmed === false;
  const fee = offers?.ways_to_pay.best.fee;
  const where = gone ? s.stock_note || "Out of stock" : unsure ? "Check stock" : known(s.eta_label) || (s.pincode_confirmed && pincode ? `Delivers to ${pincode}` : "In stock");
  return (
    <OfferRow className="rise border-t border-border first:border-t-0" style={{ "--i": i } as React.CSSProperties}>
      <div className="flex items-center gap-3.5 px-4 pt-4 sm:px-5">
        <BrandMark name={name} url={s.url} size="lg" />
        <div className="min-w-0 flex-1">
          <p className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[16px] font-semibold tracking-[-0.01em]">
            {name}
            {badges.map((b) => (
              <span key={b} className="inline-flex items-center gap-0.5 rounded-full bg-mark px-2 py-0.5 text-[11px] font-semibold tracking-normal text-mark-fg">
                {b === "Fastest" && <Zap className="h-3 w-3" />}{b}
              </span>
            ))}
          </p>
          <p className="mt-0.5 truncate text-[13px] text-muted">
            <span className={gone ? "text-danger" : unsure ? "text-warn" : ""}>{where}</span>
            {fee ? `, +${formatINR(fee)} fee` : ""}
            {hasSeller(s) ? `, sold by ${s.seller_name}` : ""}
          </p>
          <div className="mt-1.5 flex flex-wrap gap-1.5 empty:hidden">
            {s.photo_match && <PhotoTick />}
            <VendorBadge report={vendors[storeKey(s)]} />
            {hasSeller(s) && <VendorBadge report={vendors[sellerKey(s)]} label="Seller" />}
          </div>
        </div>
        <PriceLink url={dest.href} label={dest.label} name={name} price={s.listed_price} strong={isPick} muted={gone} />
      </div>
      <Offers offers={offers && { ...offers, url: dest.href || "" }} />
    </OfferRow>
  );
}

/** "Model: K-75S30 (you picked K-75S30B)": the same number except a letter or two at its end. */
export const isTwin = (s: StoreRankingChoice) => (s.variant_diff_badges || []).some((b) => /^Model: /.test(b));

const NOT_A_DIFFERENCE = /not stated on your page|^price seen in|^open the store|^(colour and )?size not confirmed|^colour not confirmed/i;

/** The product you picked in another shop, either as Google lists it or on a page where you still choose the size. */
export const isAlsoSold = (s: StoreRankingChoice) =>
  s.store_bucket === "unverified" && s.in_stock !== false && !s.is_grey_import && !s.title_spec_conflict &&
  (s.price_source === "google" || (s.variant_diff_badges || []).some((b) => /size not confirmed/i.test(b))) &&
  (s.variant_diff_badges || []).every((b) => NOT_A_DIFFERENCE.test(b));

/** A listing that is not confirmed as the same product. What differs comes first, in a few words. */
export function OtherRow({ store: s, vendors = {}, offers }: { store: StoreRankingChoice; vendors?: VendorReports; offers?: StoreOfferSummary }) {
  const name = storeName(s);
  const about = s.price_source === "google";
  const priced = s.listed_price > 0 && (about || !s.price_unconfirmed);
  const listed = isAlsoSold(s);
  const choose = (s.variant_diff_badges || []).some((b) => /size not confirmed/i.test(b)) ? "Choose your size there" : "";
  const pack = listed && /^Quantity: (.+?) \(not stated/.exec((s.variant_diff_badges || []).join("|"))?.[1];
  const differs = [
    ...(s.variant_diff_badges || []).filter((b) => !/^open the store/i.test(b)).map(shortDifference),
    s.title_spec_conflict && "Page contradicts itself",
    s.in_stock === false && "Out of stock",
  ].filter(Boolean).slice(0, 2) as string[];
  const domain = vendors[storeKey(s)]?.domain;
  const dest = storeDestination(s.url, name, s.title, domain);
  const mark = dest.href;
  return (
    <OfferRow className="border-t border-border first:border-t-0">
      <div className="flex items-center gap-3.5 px-4 pt-3.5 sm:px-5">
      <BrandMark key={mark} name={name} url={mark} size="lg" />
      <div className="min-w-0 flex-1">
        <p className="text-[15px] font-semibold tracking-[-0.01em]">{name}</p>
        {listed ? <p className="mt-0.5 truncate text-[13px] text-muted">{[choose, pack, s.unit_price_label].filter(Boolean).join(", ") || s.title}</p> : <p className="mt-1 flex flex-wrap gap-1.5">
          {(differs.length ? differs : ["Check version"]).map((d) => <span key={d} className="rounded-[10px] bg-warn-subtle px-2 py-0.5 text-[12px] font-medium text-warn">{d}</span>)}
          {s.unit_price_label && <span className="py-0.5 text-[12px] text-muted">{s.unit_price_label}</span>}
        </p>}
        <div className="mt-1.5 flex flex-wrap gap-1.5 empty:hidden">{s.photo_match && <PhotoTick />}<VendorBadge report={vendors[storeKey(s)]} /></div>
      </div>
      <PriceLink url={dest.href} label={dest.label} name={name} price={priced ? s.listed_price : null} about={about} muted={!listed} />
      </div>
      <Offers offers={priced && offers ? { ...offers, url: dest.href || "" } : undefined} about={about} />
    </OfferRow>
  );
}
