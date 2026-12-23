"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { AlertCircle, ArrowRight, Link2, Loader2 } from "lucide-react";
import { BrandMark } from "@/components/BrandMark";
import { useCardWallet } from "@/components/CardWalletProvider";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { Skeleton } from "@/components/ui/Skeleton";
import { analyzeUrl, fetchRecentProducts } from "@/lib/api";
import { RecentProduct } from "@/lib/types";
import { formatINR, retailerLabel } from "@/lib/utils";

function storeFromUrl(url: string): string {
  try {
    const host = new URL(url).hostname.replace(/^www\./, "");
    if (host.startsWith("amazon") || host.startsWith("amzn")) return "Amazon";
    if (host.startsWith("flipkart") || host.startsWith("fkrt")) return "Flipkart";
    return host;
  } catch {
    return "the store";
  }
}

export default function HomePage() {
  const router = useRouter();
  const { selectedIds } = useCardWallet();
  const [url, setUrl] = useState("");
  const [loading, setLoading] = useState(false);
  const [checkingStore, setCheckingStore] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [recentProducts, setRecentProducts] = useState<RecentProduct[]>([]);
  const [loadingRecent, setLoadingRecent] = useState(true);
  const [recentError, setRecentError] = useState(false);

  const loadRecent = async () => {
    setLoadingRecent(true);
    setRecentError(false);
    try {
      const prods = await fetchRecentProducts(12);
      setRecentProducts(prods);
    } catch {
      setRecentError(true);
    } finally {
      setLoadingRecent(false);
    }
  };

  useEffect(() => {
    loadRecent();
  }, []);

  const handleAnalyze = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!url.trim() || loading) return;

    setLoading(true);
    setError(null);

    try {
      const store = storeFromUrl(url.trim());
      setCheckingStore(store);
      const result = await analyzeUrl(url.trim(), selectedIds);
      router.push(`/product/${result.canonical_product_id}`);
    } catch (err: any) {
      setError(
        err?.message ||
          "Couldn't check that link right now. Try again or use the Chrome extension on the store page."
      );
      setLoading(false);
    }
  };

  return (
    <div className="space-y-14">
      <section className="ember rise -mx-4 -mt-6 rounded-b-[44px] px-5 pb-14 pt-16 text-center sm:mx-0 sm:mt-0 sm:rounded-[44px] sm:px-10 sm:pb-20 sm:pt-24">
        <h1 className="mx-auto max-w-[12ch] text-balance text-[46px] font-semibold leading-[1.02] tracking-[-0.045em] sm:text-[76px]">
          The best price, found.
        </h1>
        <p className="mx-auto mt-5 text-balance text-[17px] text-white/85">Paste a link. We check every store and every offer.</p>

        <form onSubmit={handleAnalyze} className="mx-auto mt-9 max-w-[580px]">
          <div className="flex items-center gap-2 rounded-full bg-white p-1.5 pl-5 text-[#111] shadow-popover transition-shadow focus-within:ring-4 focus-within:ring-white/30">
            <Link2 strokeWidth={1.75} className="h-5 w-5 shrink-0 text-[#6E6E73]" />
            <input
              type="url"
              required
              aria-label="Product link"
              value={url}
              onChange={(e) => setUrl(e.target.value)}
              placeholder="Paste a product link"
              className="min-h-[48px] min-w-0 flex-1 bg-transparent text-[16px] outline-none placeholder:text-[#6E6E73]"
            />
            <button type="submit" disabled={loading} aria-label="Find the best price" className="press flex h-12 w-12 shrink-0 items-center justify-center rounded-full bg-[#111] text-white">
              {loading ? <Loader2 className="h-5 w-5 animate-spin" /> : <ArrowRight className="h-5 w-5" />}
            </button>
          </div>
          <p role="status" className="mt-4 min-h-[20px] text-[14px] text-white/85">{loading && `Opening ${checkingStore || "the store"}`}</p>
        </form>
      </section>

      {error && (
        <div role="alert" className="rise mx-auto flex max-w-[580px] items-start gap-2.5 rounded-[20px] bg-danger-subtle px-5 py-4 text-[14px] text-danger">
          <AlertCircle strokeWidth={1.75} className="mt-0.5 h-4 w-4 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      <section className="space-y-3">
        <h2 className="text-[22px] font-semibold tracking-[-0.02em]">Recent</h2>
        <Card className="overflow-hidden">
          {loadingRecent ? (
            <div className="space-y-5 p-5">{[1, 2, 3, 4].map((n) => <Skeleton key={n} className="h-9 w-full" />)}</div>
          ) : recentError ? (
            <div className="flex items-center justify-between gap-3 p-5 text-[14px] text-muted">
              Couldn&apos;t load recent products.
              <Button variant="outline" size="sm" onClick={loadRecent}>Try again</Button>
            </div>
          ) : recentProducts.length === 0 ? (
            <p className="p-8 text-center text-[14px] text-muted">Products you check appear here.</p>
          ) : (
            <ul>
              {recentProducts.map((item, i) => (
                <li key={item.id} className="rise border-t border-border first:border-t-0" style={{ "--i": i } as React.CSSProperties}>
                  <Link href={`/product/${item.id}`} className="flex min-h-[68px] items-center gap-3.5 px-4 py-3 transition-colors duration-300 hover:bg-surface-2/60 sm:px-5">
                    {typeof item.variant_specs?.image_url === "string" ? (
                      <img src={item.variant_specs.image_url} alt="" loading="lazy" className="h-11 w-11 shrink-0 rounded-[13px] bg-white object-contain p-1 ring-1 ring-border/70" />
                    ) : (
                      <BrandMark name={retailerLabel(item.retailers?.[0] || "Store")} size="lg" />
                    )}
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-[15px] font-medium tracking-[-0.01em]">{item.model_name}</span>
                      <span className="block text-[13px] text-muted">
                        {item.in_stock ? (item.retailers?.length > 1 ? `${item.retailers.length} stores` : retailerLabel(item.retailers?.[0] || "Store")) : "Out of stock"}
                      </span>
                    </span>
                    <span className="money shrink-0 text-[16px] font-semibold tracking-[-0.01em]">{item.lowest_price ? formatINR(item.lowest_price) : ""}</span>
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </Card>
      </section>
    </div>
  );
}
