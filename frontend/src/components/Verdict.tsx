"use client";

import { ArrowUpRight, CircleAlert, Minus, Plus, ShieldAlert } from "lucide-react";
import { Voices } from "@/components/VendorCheck";
import { Card } from "@/components/ui/Card";
import { ProductOpinions, ProductStudy, ReviewPoint, VendorReport } from "@/lib/types";

/** Product 40, seller 35, shop 25. One bad part cannot hide behind the others: the total stays close to the weakest. */
export function dealScore(product?: ProductStudy | null, seller?: VendorReport, shop?: VendorReport): number | null {
  const parts = [[product?.score, 0.4], [seller?.score, 0.35], [shop?.score, 0.25]].filter((p): p is [number, number] => p[0] != null);
  if (parts.length < 2) return null;
  const mean = parts.reduce((t, [v, w]) => t + v * w, 0) / parts.reduce((t, [, w]) => t + w, 0);
  return Math.round(Math.min(mean, Math.min(...parts.map(([v]) => v)) + 25));
}

const tone = (v: number) => (v >= 60 ? "bg-save" : v >= 45 ? "bg-warn" : "bg-danger");
const many = (n: number) => n.toLocaleString("en-IN");

/** The answer in one card: is the product good, is this seller safe, is the shop reliable, and what to do. */
export function VerdictCard({ product, seller, shop, shopName, safer }: {
  product: ProductStudy | null; seller?: VendorReport; shop?: VendorReport; shopName: string;
  /** The cheapest shop with a better record, and what it costs more */
  safer?: { name: string; more: string; url: string } | null;
}) {
  const total = dealScore(product, seller, shop);
  const risky = seller?.verdict === "careful" || shop?.verdict === "careful";
  if (total == null && !risky) return null;
  const t = total ?? 0;
  const title = risky ? "Good price, risky seller" : t >= 75 ? "A safe buy" : t >= 60 ? "A reasonable buy" : t >= 45 ? "Check before you pay" : "Better look elsewhere";
  const praised = product?.good[0]?.topic, faulted = product?.bad.find((p) => p.topic !== praised)?.topic;
  const lines = [
    product?.score != null && `Product: at least ${product.happy}% of ${many(product.count)} buyers are happy with it.${praised ? ` They like the ${praised}.` : ""}${faulted ? ` The main complaint is ${faulted}.` : ""}`,
    seller && `Seller: ${seller.feedback?.percent != null ? `${seller.feedback.percent}% of ${many(seller.feedback.count)} buyers rated ${seller.name} positive in the last year` : seller.bad[0] || seller.good[0] || `we found too little about ${seller.name} to judge it`}.`,
    shop && `Shop: ${shopName}, ${shop.headline.toLowerCase()}.`,
  ].filter(Boolean) as string[];
  const rows: Array<[string, number | null | undefined]> = [["Product", product?.score], ["Seller", seller?.score], ["Shop", shop?.score]];
  return (
    <Card className="rise p-5 sm:p-6">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h2 className="text-[22px] font-semibold tracking-[-0.02em]">{title}</h2>
          <p className="mt-0.5 text-[13px] text-muted">Our verdict on this offer</p>
        </div>
        {total != null && <p className="money whitespace-nowrap text-[34px] font-semibold leading-none tracking-[-0.03em]">{total}<span className="text-[14px] font-normal text-muted"> of 100</span></p>}
      </div>
      <dl className="mt-5 grid gap-x-6 gap-y-3 sm:grid-cols-3">
        {rows.map(([name, v]) => (
          <div key={name}>
            <div className="flex items-baseline justify-between text-[13px]"><dt className="text-muted">{name}</dt><dd className="money font-semibold">{v ?? "Not enough data"}</dd></div>
            <div className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-surface-3">{v != null && <span className={`block h-full rounded-full ${tone(v)}`} style={{ width: `${v}%` }} />}</div>
          </div>
        ))}
      </dl>
      <ul className="mt-5 space-y-1.5 text-[14px] leading-snug">{lines.map((l) => <li key={l}>{l}</li>)}</ul>
      {risky && (
        <p className="mt-4 flex gap-2.5 rounded-[16px] bg-warn-subtle p-3.5 text-[14px] leading-snug">
          <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-warn" />
          <span>
            {safer ? <>Safer: <a href={safer.url} target="_blank" rel="noreferrer" className="font-semibold underline underline-offset-2">{safer.name}</a>, {safer.more}. </> : `On ${shopName}, look for another seller of the same item. `}
            If you still buy here, pay by card and film the box as you open it.
          </span>
        </p>
      )}
    </Card>
  );
}

function Points({ title, points, bad }: { title: string; points: ReviewPoint[]; bad?: boolean }) {
  if (!points.length) return null;
  const Icon = bad ? Minus : Plus;
  return (
    <div>
      <h3 className="mb-2.5 text-[15px] font-semibold">{title}</h3>
      <ul className="space-y-3">
        {points.map((p) => (
          <li key={p.topic + p.quote} className="flex gap-2.5 text-[14px] leading-snug">
            <Icon className={`mt-0.5 h-4 w-4 shrink-0 ${bad ? "text-danger" : "text-save"}`} />
            <div className="min-w-0">
              <p><span className="inline-block font-semibold first-letter:uppercase">{p.topic}</span>{p.count > 1 && <span className="text-muted"> in {p.count} reviews</span>}</p>
              <p className="text-muted">“{p.quote}”{" "}
                <a href={p.url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-0.5 whitespace-nowrap font-medium hover:text-text">{p.store}{p.stars ? `, ${p.stars}★` : ""} <ArrowUpRight className="h-3 w-3" /></a>
              </p>
            </div>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** What buyers say: ratings per shop, themes with real quotes, and anything that makes the rating less believable. */
export function BuyerReviews({ study: s, forum }: { study: ProductStudy | null; forum: ProductOpinions | null }) {
  const posts = forum?.voices || [];
  if ((!s || (!s.count && !s.read)) && !posts.length) return null;
  const warnings = [...(s?.doubts || []), ...(s?.notes || [])];
  return (
    <section className="space-y-3">
      <div>
        <h2 className="text-[22px] font-semibold tracking-[-0.02em]">What buyers say</h2>
        {s && s.count > 0 && (
          <p className="text-[14px] text-muted">
            <span className="money font-semibold text-text">{s.stars}</span> of 5 from {many(s.count)} ratings{s.read > 0 ? `, ${s.read} reviews read word for word` : ""}{s.score != null ? `. ${s.label}` : ""}
          </p>
        )}
      </div>
      <Card className="space-y-6 p-5 sm:p-6">
        {s && s.stores.length > 0 && (
          <ul className="flex flex-wrap gap-2">
            {s.stores.map((x) => (
              <li key={x.url}>
                <a href={x.url} target="_blank" rel="noreferrer" className="inline-flex min-h-[36px] items-center gap-1.5 rounded-full bg-surface-2 px-3.5 text-[13px]">
                  {x.store} <span className="money font-semibold">{x.stars}★</span> <span className="text-muted">{many(x.count)}</span>
                </a>
              </li>
            ))}
          </ul>
        )}
        {warnings.length > 0 && (
          <ul className="space-y-1.5 rounded-[16px] bg-warn-subtle p-3.5 text-[14px] leading-snug">
            {warnings.map((w) => <li key={w} className="flex gap-2.5"><CircleAlert className="mt-0.5 h-4 w-4 shrink-0 text-warn" />{w}</li>)}
          </ul>
        )}
        {s && !s.good.length && !s.bad.length && !!s.excerpts?.length && (
          <ul className="grid gap-3 sm:grid-cols-2">
            {s.excerpts.map((p) => (
              <li key={p.quote} className="rounded-xl bg-surface p-4 text-sm">
                <blockquote>“{p.quote}”</blockquote>
                <a href={p.url} target="_blank" rel="noopener noreferrer" className="mt-2 block font-semibold text-muted underline">
                  {p.store}{p.stars ? ` · ${p.stars}/5` : ""}
                </a>
              </li>
            ))}
          </ul>
        )}
        {s && !!s.topics?.length && (
          <div className="flex flex-wrap gap-2">
            {s.topics.slice(0, 8).map((t) => (
              <span key={t.name} className="rounded-full bg-surface px-3 py-1 text-sm">{t.name} · {t.count} reviews</span>
            ))}
          </div>
        )}
        {s && (s.good.length > 0 || s.bad.length > 0) && (
          <div className="grid gap-6 sm:grid-cols-2">
            <Points title="They like" points={s.good} />
            <Points title="They complain about" points={s.bad} bad />
          </div>
        )}
        {s && <Points title="Trouble with the order" points={s.seller_trouble} bad />}
        {posts.length > 0 && (
          <div>
            <h3 className="mb-2.5 text-[15px] font-semibold">On forums</h3>
            <Voices voices={posts} />
          </div>
        )}
      </Card>
    </section>
  );
}
