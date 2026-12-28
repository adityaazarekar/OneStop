"use client";

import { useState } from "react";
import { ArrowUpRight, Building2, CalendarClock, Check, ChevronDown, ChevronRight, Copy, CreditCard, Gift, LucideIcon, Smartphone, Ticket, WalletCards } from "lucide-react";
import { BrandMark } from "@/components/BrandMark";
import { useCardWallet } from "@/components/CardWalletProvider";
import { Sheet } from "@/components/ui/Sheet";
import { EmiPlan, StoreOfferSummary, WayToPay } from "@/lib/types";
import { formatINR } from "@/lib/utils";

const onCard = (type: string) => (w: WayToPay) => w.kind === "card" && w.card_types.includes(type);

/** One section per way to pay. An offer for credit and debit cards shows in both. */
const SECTIONS: Array<{ title: string; icon: LucideIcon; has: (w: WayToPay) => boolean }> = [
  { title: "Gift card", icon: Gift, has: (w) => w.kind === "gift_card" },
  { title: "Credit card", icon: CreditCard, has: (w) => onCard("credit_card")(w) || (w.kind === "card" && !w.card_types.length) },
  { title: "Debit card", icon: WalletCards, has: onCard("debit_card") },
  { title: "UPI and wallets", icon: Smartphone, has: (w) => w.kind === "upi" || w.kind === "wallet" },
  { title: "Net banking", icon: Building2, has: (w) => w.kind === "net_banking" },
  { title: "Coupon", icon: Ticket, has: (w) => w.kind === "coupon" },
];

/** The most money any online offer takes off at this store. */
export const mostSaved = (s?: StoreOfferSummary) =>
  Math.max(0, ...(s?.ways_to_pay.ways || []).filter((w) => !w.in_store).map((w) => w.saving));

export const shortLabel = (label: string) =>
  label.replace(/\s*\(exact list[^)]*\)/i, "").replace(/ gift card from .*/i, "").replace(/\bcards\b/i, "card").replace(/^All bank/i, "Any bank");

const day = (iso: string) => {
  const d = new Date(iso);
  return isNaN(d.getTime()) ? "" : d.toLocaleString("en-IN", { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
};

const TILE = "press flex min-h-[112px] flex-col rounded-[20px] text-left shadow-card";
const PLAIN = "bg-surface ring-1 ring-border/70";
const TOP = "bg-mark ring-2 ring-save";

/** The same link on every tile: the store, or the site that sells the gift card. */
function Go({ href, label }: { href: string; label: string }) {
  if (!href) return null;
  return (
    <a href={href} target="_blank" rel="noreferrer" className="inline-flex min-h-[38px] shrink-0 items-center gap-0.5 font-semibold text-text">
      {label} <ArrowUpRight className="h-3.5 w-3.5" />
    </a>
  );
}

function Tag({ children, strong }: { children: React.ReactNode; strong?: boolean }) {
  return <span className={strong ? "font-semibold text-save" : ""}>{children}</span>;
}

function OfferTile({ way, top, best, storeUrl, onOpen }: { way: WayToPay; top: boolean; best: boolean; storeUrl: string; onOpen: () => void }) {
  const gift = way.kind === "gift_card";
  const points = !way.saving && way.points;
  const code = way.kind === "coupon" ? /\bcode[:\s"']+([A-Z0-9]{4,20})\b/i.exec(way.offer_text)?.[1]?.toUpperCase() : undefined;
  const [copied, setCopied] = useState(false);
  return (
    <div className={`${TILE} ${top ? TOP : PLAIN}`}>
      <button type="button" onClick={onOpen} className="flex flex-1 items-start gap-3 rounded-[20px] p-4 text-left">
        <BrandMark name={gift ? way.site : way.label} />
        <span className="min-w-0 flex-1">
          <span className={`money block text-[17px] font-semibold leading-tight tracking-[-0.01em] ${points ? "text-text" : "text-save"}`}>
            {points ? way.points : `${formatINR(way.saving)} ${way.back_later >= way.saving && way.back_later > 0 ? "back" : "off"}`}
          </span>
          <span className="mt-1 line-clamp-2 block text-[13px] leading-snug text-muted">
            {gift ? `${way.percent_off}% off on ${way.site}` : shortLabel(way.label)}
          </span>
        </span>
        <ChevronRight className="mt-0.5 h-4 w-4 shrink-0 text-muted" />
      </button>
      <div className="mx-4 flex min-h-[38px] items-center justify-between gap-2 border-t border-border text-[12px] text-muted">
        {way.in_store ? <span className="font-semibold text-warn">In store only</span>
          : top ? <Tag strong>{way.usable ? "Lowest price here" : "Lowest price, with this card"}</Tag>
          : best ? <Tag strong>Best for you</Tag>
          : points ? <Tag>{way.points_value > 0 ? `Worth about ${formatINR(way.points_value)}` : "Reward points"}</Tag>
          : way.back_later > 0 && way.back_later < way.saving ? <Tag>{formatINR(way.back_later)} of it comes later</Tag>
          : way.back_later > 0 ? <Tag>{way.back_when ? `Paid ${way.back_when.replace(/^[A-Z]/, (c) => c.toLowerCase())}` : "Paid later"}</Tag>
          : way.usable && way.kind === "card" ? <Tag>Your card</Tag>
          : <Tag>Off at checkout</Tag>}
        <span className="flex items-center gap-2">
        {code && (
          <button type="button" className="inline-flex items-center gap-1 rounded-[8px] border border-dashed border-muted/60 px-2 py-1 font-semibold text-text"
            onClick={() => navigator.clipboard.writeText(code).then(() => { setCopied(true); setTimeout(() => setCopied(false), 1600); })}>
            {copied ? "Copied" : code} {copied ? <Check className="h-3 w-3" /> : <Copy className="h-3 w-3" />}
          </button>
        )}
        <Go href={gift ? way.terms_url || storeUrl : storeUrl} label={gift ? "Buy" : "Open"} />
        </span>
      </div>
    </div>
  );
}

function EmiTile({ plan: e, storeUrl }: { plan: EmiPlan; storeUrl: string }) {
  const extra = e.extra_cost || 0;
  return (
    <div className={`${TILE} ${PLAIN}`}>
      <div className="flex flex-1 items-start gap-3 p-4">
        <BrandMark name={e.label} />
        <div className="min-w-0">
          <p className={`money text-[17px] font-semibold leading-tight tracking-[-0.01em] ${e.monthly ? "text-text" : "text-save"}`}>
            {e.monthly ? <>{formatINR(e.monthly)}<span className="text-[13px] font-normal text-muted"> a month</span></> : `${formatINR(e.discount)} off`}
          </p>
          <p className="mt-1 line-clamp-2 text-[13px] leading-snug text-muted">{shortLabel(e.label).replace(/ credit card$/i, "")}{e.months ? `, ${e.months}${e.total ? "" : "+"} months` : ""}</p>
        </div>
      </div>
      <div className="mx-4 flex min-h-[38px] items-center justify-between gap-2 border-t border-border text-[12px] text-muted">
        <span>{!e.total ? "Before bank interest" : Math.abs(extra) < 10 ? <Tag strong>No extra cost</Tag> : extra < 0 ? <Tag strong>{formatINR(-extra)} less in total</Tag> : `${formatINR(extra)} extra in total`}</span>
        <Go href={storeUrl} label="Open" />
      </div>
    </div>
  );
}

function Line({ label, value, tone = "" }: { label: string; value: string; tone?: string }) {
  return (
    <div className="flex items-baseline justify-between gap-4 py-3 text-[15px]">
      <dt className="text-muted">{label}</dt>
      <dd className={`money whitespace-nowrap font-semibold ${tone}`}>{value}</dd>
    </div>
  );
}

/** The whole offer: what it does to the bill, how to use it, and its terms. */
function OfferDetails({ way, price, store, storeUrl }: { way: WayToPay; price: number; store: string; storeUrl: string }) {
  const gift = way.kind === "gift_card";
  const samePage = way.terms_url.split("?")[0] === storeUrl.split("?")[0];
  const links = [
    way.card_url && { href: way.card_url, label: "Official card terms" },
    way.terms_url && !samePage && { href: way.terms_url, label: gift ? `Terms on ${way.site}` : "Offer terms" },
  ].filter(Boolean) as Array<{ href: string; label: string }>;
  const now = price + way.fee - way.pay_now;
  return (
    <div className="space-y-5">
      <dl className="divide-y divide-border rounded-[20px] bg-bg px-4">
        <Line label="Price" value={formatINR(price)} />
        {now > 0 && <Line label={gift ? "Saved on gift card" : "Discount"} value={`−${formatINR(now)}`} tone="text-save" />}
        {way.fee > 0 && <Line label={way.fee_label} value={`+${formatINR(way.fee)}`} />}
        <Line label="You pay" value={formatINR(way.pay_now)} />
        {way.back_later > 0 && <Line label={way.back_form ? `Back as ${way.back_form}` : "Back later"} value={`−${formatINR(way.back_later)}`} tone="text-save" />}
      </dl>
      <ol className="space-y-3 text-[15px] leading-snug">
        {way.steps.map((s, i) => (
          <li key={s} className="flex gap-3">
            <span className="money flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-surface-2 text-[12px] font-semibold">{i + 1}</span>
            <span className="pt-0.5">{s}</span>
          </li>
        ))}
      </ol>
      {way.points_note && <p className="text-[14px] text-muted">{way.points_note}</p>}
      <details className="group border-t border-border pt-3 text-[14px]">
        <summary className="flex min-h-[36px] cursor-pointer items-center justify-between font-semibold">Conditions <ChevronDown className="h-4 w-4 text-muted transition-transform duration-300 group-open:rotate-180" /></summary>
        <ul className="list-disc space-y-1.5 pb-1 pl-5 text-muted">{way.conditions.map((c) => <li key={c}>{c}</li>)}</ul>
        {way.offer_text && <p className="mt-2 text-muted">“{way.offer_text}”</p>}
        {day(way.checked_at) && <p className="mt-2 text-muted">Checked {day(way.checked_at)}</p>}
        {links.length > 0 && (
          <p className="mt-1 flex flex-wrap gap-x-4">
            {links.map((l) => <Go key={l.href} {...l} />)}
          </p>
        )}
      </details>
      {(storeUrl || (gift && way.terms_url)) && <a href={gift ? way.terms_url || storeUrl : storeUrl} target="_blank" rel="noreferrer" className="press flex min-h-[52px] items-center justify-center gap-1.5 rounded-full bg-accent text-[16px] font-semibold text-accent-fg">
        {gift ? `Buy on ${way.site}` : `Go to ${store}`} <ArrowUpRight className="h-4 w-4" />
      </a>}
    </div>
  );
}

export function WaysToPay({ summary }: { summary: StoreOfferSummary }) {
  const [open, setOpen] = useState<WayToPay | null>(null);
  const [shown, setShown] = useState(false);
  const { openWallet, selectedIds } = useCardWallet();
  const w = summary.ways_to_pay;
  const isBest = (x: WayToPay) => w.best.saving > 0 && x.kind === w.best.kind && x.label === w.best.label;
  const offers = w.ways.filter((x) => x.saving > 0 || x.points)
    .sort((a, b) => Number(a.in_store) - Number(b.in_store) || a.final - b.final || Number(b.usable) - Number(a.usable) || b.points_value - a.points_value);
  const top = offers.find((x) => !x.in_store && x.saving > 0);
  // The section with the lowest total comes first
  const sections = SECTIONS.map((s) => ({ ...s, ways: offers.filter(s.has) })).filter((s) => s.ways.length)
    .sort((a, b) => offers.indexOf(a.ways[0]) - offers.indexOf(b.ways[0]));
  const blocked = summary.offer_status === "OFFERS_BLOCKED";
  return (
    <div className="space-y-5">
      {sections.map(({ title, icon: Icon, ways }, i) => (
        <section key={title} className="rise" style={{ "--i": i } as React.CSSProperties}>
          <div className="mb-1.5 flex items-center justify-between">
            <h3 className="flex items-center gap-2 text-[15px] font-semibold"><Icon strokeWidth={1.75} className="h-4 w-4 text-muted" />{title}</h3>
            {title === "Credit card" && (
              <button type="button" onClick={openWallet} className="min-h-[32px] text-[13px] font-semibold text-muted hover:text-text">
                {selectedIds.length ? `My cards (${selectedIds.length})` : "Add my cards"}
              </button>
            )}
          </div>
          <div className="shelf">{ways.map((x) => <OfferTile key={`${x.kind}-${x.label}`} way={x} top={x === top} best={isBest(x)} storeUrl={summary.url} onOpen={() => { setOpen(x); setShown(true); }} />)}</div>
        </section>
      ))}
      {w.emi.length > 0 && (
        <section className="rise" style={{ "--i": sections.length } as React.CSSProperties}>
          <h3 className="mb-1.5 flex items-center gap-2 text-[15px] font-semibold"><CalendarClock strokeWidth={1.75} className="h-4 w-4 text-muted" />EMI</h3>
          <div className="shelf">{w.emi.map((e, i) => <EmiTile key={`${e.label}-${i}`} plan={e} storeUrl={summary.url} />)}</div>
        </section>
      )}
      {(blocked || (!sections.length && !w.emi.length)) && (
        <p className="text-[14px] text-muted">{blocked ? `Couldn't read ${summary.store_display}'s bank offers. See its payment page.` : "No offers on this item today."}</p>
      )}
      {w.not_counted.length > 0 && (
        <details className="text-[13px]">
          <summary className="inline-flex min-h-[32px] cursor-pointer items-center font-semibold text-muted hover:text-text">{w.not_counted.length} more with unclear terms</summary>
          <ul className="space-y-2 pt-1 text-muted">
            {w.not_counted.map((n) => (
              <li key={n.title + n.reason}>
                {n.terms_url ? <a href={n.terms_url} target="_blank" rel="noreferrer" className="font-medium text-text hover:underline">{n.title}</a> : <span className="font-medium text-text">{n.title}</span>}. {n.reason}
              </li>
            ))}
          </ul>
        </details>
      )}
      <Sheet open={shown} onClose={() => setShown(false)}
        title={open?.saving ? `${formatINR(open.saving)} ${open.back_later >= open.saving ? "back" : "off"}` : open?.points || ""}
        description={open ? (open.kind === "gift_card" ? `${open.percent_off}% off on ${open.site}` : shortLabel(open.label)) : ""}>
        {open && <OfferDetails way={open} price={w.price} store={summary.store_display} storeUrl={summary.url} />}
      </Sheet>
    </div>
  );
}
