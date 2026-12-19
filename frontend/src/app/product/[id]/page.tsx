"use client";

import { useEffect, useState, use, useCallback, useRef } from "react";
import Link from "next/link";
import {
  AlertCircle,
  ArrowLeft,
  ExternalLink,
  Package,
  RefreshCw,
} from "lucide-react";
import {
  CartesianGrid,
  Line,
  LineChart,
  ReferenceDot,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { useCardWallet } from "@/components/CardWalletProvider";
import { CashVsPointsSection } from "@/components/CashVsPointsSection";
import { CompareProgress, ComparePhase, StoreProgress } from "@/components/CompareProgress";
import { Accordion } from "@/components/ui/Accordion";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { Skeleton } from "@/components/ui/Skeleton";
import { TableWrapper, Td, Th } from "@/components/ui/Table";
import { Toggle } from "@/components/ui/Toggle";
import {
  API_BASE,
  compareExchange,
  fetchProductDetails,
  fetchProductHistory,
  recalculateEffectivePrice,
  startCompareAllStores,
} from "@/lib/api";
import {
  ExchangeComparisonResponse,
  PriceHistoryResponse,
  ProductDetails,
  QuickCommerceQuote,
  StoreRankingChoice,
} from "@/lib/types";
import { formatINR, retailerLabel, trustTone, verdictInfo } from "@/lib/utils";

interface PageProps {
  params: Promise<{ id: string }>;
}

function firstSentence(text: string | null | undefined): string {
  if (!text) return "";
  const clean = text.trim();
  const idx = clean.search(/[.!?](\s|$)/);
  return idx > 0 ? clean.slice(0, idx + 1) : clean;
}

export default function ProductDecisionPage({ params }: PageProps) {
  const resolvedParams = use(params);
  const productId = resolvedParams.id;
  const { selectedIds, openWallet } = useCardWallet();

  const [product, setProduct] = useState<ProductDetails | null>(null);
  const [history, setHistory] = useState<PriceHistoryResponse | null>(null);
  const [historyDays, setHistoryDays] = useState<number>(90);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(false);

  const [effectiveData, setEffectiveData] = useState<any>(null);
  const [refreshingTerms, setRefreshingTerms] = useState(false);

  const [pincode, setPincode] = useState<string>("");
  const pinOk = /^[1-9]\d{5}$/.test(pincode);
  const [storePhase, setStorePhase] = useState<ComparePhase>("idle");
  const [searchMessage, setSearchMessage] = useState<string>("");
  const [storesListed, setStoresListed] = useState(false);
  const [storeProgress, setStoreProgress] = useState<StoreProgress[]>([]);
  const [liveStores, setLiveStores] = useState<StoreRankingChoice[]>([]);
  const [confirmLinks, setConfirmLinks] = useState<{ store_name: string; url: string; title: string }[]>([]);
  const [elapsedMs, setElapsedMs] = useState(0);
  const [loadInfo, setLoadInfo] = useState<{ elapsedMs: number } | null>(null);
  const streamingStores = storePhase === "running";
  const esRef = useRef<EventSource | null>(null);
  const runRef = useRef(0);
  const startedRef = useRef(0);
  const lastPinRef = useRef<string | null>(null);

  // The pincode the user typed, from the extension's link or saved in this browser. Never a default.
  useEffect(() => {
    const fromLink = new URLSearchParams(window.location.hash.slice(1)).get("pincode");
    const saved = fromLink || localStorage.getItem("onestop_pincode") || "";
    if (/^[1-9]\d{5}$/.test(saved)) setPincode(saved);
  }, []);
  useEffect(() => {
    if (pinOk) localStorage.setItem("onestop_pincode", pincode);
  }, [pincode, pinOk]);
  const autoRanRef = useRef<string | null>(null);
  const [quickCommerceQuotes, setQuickCommerceQuotes] = useState<QuickCommerceQuote[]>([]);

  const [newDevicePrice, setNewDevicePrice] = useState<number>(0);
  const [marketplaceQuote, setMarketplaceQuote] = useState<number>(0);
  const [externalQuote, setExternalQuote] = useState<number>(0);
  const [exchangeResult, setExchangeResult] = useState<ExchangeComparisonResponse | null>(null);
  const [exchangeLoading, setExchangeLoading] = useState(false);

  const loadAll = useCallback(async () => {
    setLoading(true);
    setLoadError(false);
    try {
      const [prod, hist] = await Promise.all([
        fetchProductDetails(productId, selectedIds),
        fetchProductHistory(productId, historyDays),
      ]);
      setProduct(prod);
      setHistory(hist);
      if (prod && prod.listings.length > 0) {
        const lowest = Math.min(...prod.listings.map((l) => l.current_listed_price || 999999));
        setNewDevicePrice(lowest);
      }
    } catch {
      setLoadError(true);
    } finally {
      setLoading(false);
    }
  }, [productId, historyDays]);

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  useEffect(() => {
    if (!product || !product.listings || product.listings.length === 0) return;
    const cheapestListing = product.listings.reduce((prev, curr) =>
      (curr.current_listed_price || 999999) < (prev.current_listed_price || 999999) ? curr : prev
    );
    if (!cheapestListing.current_listed_price) return;

    Promise.all([
      recalculateEffectivePrice(
        cheapestListing.current_listed_price,
        selectedIds,
        cheapestListing.retailer,
        0,
        0,
        cheapestListing.bank_offers || []
      ),
      fetchProductDetails(productId, selectedIds),
    ])
      .then(([eff, refreshed]) => {
        setEffectiveData(eff);
        if (refreshed) {
          setProduct((prev) =>
            prev
              ? {
                  ...prev,
                  cash_vs_points: refreshed.cash_vs_points,
                  ranked_store_choices: refreshed.ranked_store_choices,
                  stacked_offers: refreshed.stacked_offers,
                }
              : prev
          );
        }
      })
      .catch(() => {});
  }, [selectedIds, productId]);

  const handleRefreshLiveTerms = async () => {
    setRefreshingTerms(true);
    try {
      const updated = await fetchProductDetails(productId, selectedIds, true);
      if (updated) setProduct(updated);
    } finally {
      setRefreshingTerms(false);
    }
  };

  const handleStreamAllStores = async () => {
    if (!product) return;
    const primaryListing = product.listings?.[0];
    const cleanPin = pinOk ? pincode : "";

    // A newer run makes any earlier stream irrelevant
    const runId = ++runRef.current;
    esRef.current?.close();
    lastPinRef.current = cleanPin;
    startedRef.current = performance.now();
    setElapsedMs(0);
    setStorePhase("running");
    setSearchMessage("");
    setStoresListed(false);
    setStoreProgress([]);
    setConfirmLinks([]);
      setLiveStores([]);
    setQuickCommerceQuotes([]);

    const finish = (phase: ComparePhase) => {
      setElapsedMs(performance.now() - startedRef.current);
      setStorePhase(phase);
      esRef.current?.close();
    };

    const upsert = (next: StoreProgress) =>
      setStoreProgress((prev) => {
        const i = prev.findIndex((s) => s.domain === next.domain && !!s.quick === !!next.quick);
        if (i === -1) return [...prev, next];
        const copy = [...prev];
        copy[i] = { ...copy[i], ...next };
        return copy;
      });

    const brand = (product.brand || "").trim();
    const model = (product.model_name || "").trim();
    const title =
      brand && !model.toLowerCase().startsWith(brand.toLowerCase()) ? `${brand} ${model}` : model;

    try {
      const job = await startCompareAllStores(
        {
          retailer: primaryListing?.retailer || "store",
          url: primaryListing?.listing_url || "",
          title,
          brand: product.brand,
          listed_price: primaryListing?.current_listed_price,
          variant_specs: product.variant_specs || {},
          pincode: cleanPin || null,
        },
        cleanPin,
        selectedIds
      );
      if (runId !== runRef.current) return;

      const es = new EventSource(`${API_BASE}/stream-compare/${encodeURIComponent(job.job_id)}`);
      esRef.current = es;

      const on = (name: string, handle: (d: any) => void) =>
        es.addEventListener(name, (ev) => {
          if (runId !== runRef.current) return;
          try {
            handle(JSON.parse((ev as MessageEvent).data));
          } catch {}
        });

      on("progress", (d) => {
        if (d.stage === "searching") setSearchMessage(d.message);
        if (d.stage === "stores_found") {
          setStoresListed(true);
          d.stores.forEach((s: { domain: string; label: string }) =>
            upsert({ domain: s.domain, label: s.label, status: "queued" })
          );
        }
        if (d.stage === "confirm_link") {
          setConfirmLinks((prev) => (prev.some((x) => x.url === d.url) ? prev : [...prev, d]));
        }
        if (d.stage === "store_checking" || d.stage === "qc_checking") {
          upsert({ domain: d.domain, label: d.label, status: "checking", quick: d.stage === "qc_checking" });
        }
        if (d.stage === "store_done" || d.stage === "qc_done") {
          upsert({
            domain: d.domain,
            label: d.label,
            status: d.status,
            price: d.price,
            quick: d.stage === "qc_done",
          });
        }
      });

      on("store_quote", (d) => {
        const q = d.quote;
        if (!q) return;
        const cashP = Math.round((q.listed_price || 0) + (q.delivery_fee || 0));
        const row: StoreRankingChoice = {
          retailer: q.retailer,
          store_name: retailerLabel(q.retailer),
          url: q.url,
          listed_price: q.listed_price,
          checkout_cash_price: cashP,
          best_user_card_net_price: cashP,
          effective_price: cashP,
          in_stock: q.in_stock !== false,
          is_current_store: false,
          seller_name: q.seller_name || "Seller not stated",
          peace_of_mind_score: null,
          return_terms: "Not stated",
          warranty_terms: "Not stated",
          overall_score: 0,
          rank_badge: "Live",
          is_overall_winner: false,
          store_bucket: q.store_bucket || "unverified",
          variant_diff_badges: q.variant_diff_badges || [],
          variant_note: q.variant_note || null,
          eta_label: q.eta_label || (q.in_stock === false ? "Out of stock" : "Delivery not stated"),
        };
        setLiveStores((prev) => (prev.some((s) => s.url === row.url) ? prev : [...prev, row]));
      });

      on("quick_commerce_quote", (d) => {
        const qc = d.quote as QuickCommerceQuote;
        if (!qc) return;
        setQuickCommerceQuotes((prev) =>
          prev.some((x) => x.platform === qc.platform) ? prev : [...prev, qc]
        );
      });

      on("complete", () => finish("done"));

      es.onerror = () => {
        if (runId === runRef.current) finish("error");
      };
    } catch {
      if (runId === runRef.current) finish("error");
    }
  };

  // Compare across stores as soon as the product is on screen; no click needed
  useEffect(() => {
    if (!product || autoRanRef.current === productId) return;
    autoRanRef.current = productId;
    try {
      const saved = sessionStorage.getItem(`onestop:load:${productId}`);
      setLoadInfo(saved ? JSON.parse(saved) : null);
    } catch {}
    handleStreamAllStores();
  }, [product, productId]);

  // Re-check when the delivery pincode changes
  useEffect(() => {
    if (!pinOk || lastPinRef.current === null || pincode === lastPinRef.current) return;
    const t = setTimeout(handleStreamAllStores, 700);
    return () => clearTimeout(t);
  }, [pincode]);

  useEffect(() => {
    if (!streamingStores) return;
    const t = setInterval(() => setElapsedMs(performance.now() - startedRef.current), 100);
    return () => clearInterval(t);
  }, [streamingStores]);

  useEffect(
    () => () => {
      runRef.current++;
      autoRanRef.current = null;
      esRef.current?.close();
    },
    [productId]
  );

  const handleExchangeCompare = async () => {
    if (!newDevicePrice) return;
    setExchangeLoading(true);
    try {
      const res = await compareExchange(newDevicePrice, marketplaceQuote, externalQuote);
      setExchangeResult(res);
    } catch {
      // ignore
    } finally {
      setExchangeLoading(false);
    }
  };

  // ── Loading Skeleton ──
  if (loading) {
    return (
      <div className="space-y-6">
        <div className="space-y-2">
          <Skeleton className="h-4 w-24" />
          <Skeleton className="h-8 w-2/3" />
          <Skeleton className="h-5 w-48" />
        </div>
        <Skeleton className="h-36 w-full rounded-[12px]" />
        <Skeleton className="h-64 w-full rounded-[12px]" />
        <Skeleton className="h-64 w-full rounded-[12px]" />
      </div>
    );
  }

  // ── Error / Not Found State ──
  if (loadError || !product) {
    return (
      <Card className="p-8 text-center space-y-4 max-w-md mx-auto mt-10">
        <AlertCircle strokeWidth={1.5} className="w-6 h-6 text-danger mx-auto" />
        <div className="space-y-1">
          <h1 className="text-[20px] font-semibold text-text">Couldn&apos;t load this product.</h1>
          <p className="text-[13px] text-muted">
            {loadError
              ? "There was a problem reaching the backend."
              : "This product could not be found in the database."}
          </p>
        </div>
        <div className="flex items-center justify-center gap-3">
          <Button variant="outline" onClick={loadAll}>
            Retry
          </Button>
          <Link href="/">
            <Button>Back to Home</Button>
          </Link>
        </div>
      </Card>
    );
  }

  const primaryListing =
    product.listings && product.listings.length > 0
      ? product.listings.reduce((prev, curr) =>
          (curr.current_listed_price || 999999) < (prev.current_listed_price || 999999) ? curr : prev
        )
      : {
          retailer: "store",
          listing_url: "",
          listed_price: 0,
          current_listed_price: 0,
          current_mrp: null,
          in_stock: false,
          seller_name: null,
          trust_score: null,
        };

  const todayPrice = primaryListing.current_listed_price || primaryListing.listed_price || 0;
  const mrpPrice = primaryListing.current_mrp;
  const imageUrl =
    typeof product.variant_specs?.image_url === "string"
      ? product.variant_specs.image_url
      : null;

  // ── Verdict computation ──
  const verdict = verdictInfo(product.buy_wait?.verdict || "FAIR_PRICE");
  const bestCard = effectiveData?.best_card;
  const bestPriceValue =
    product.llm_summary?.final_net_price ||
    product.cash_vs_points?.best_user_card_net_price_cash ||
    bestCard?.effective_price ||
    todayPrice;
  const bestStoreName =
    product.llm_summary?.best_store
      ? retailerLabel(product.llm_summary.best_store)
      : retailerLabel(primaryListing.retailer);
  const verdictReason =
    firstSentence(product.buy_wait?.reasoning) ||
    firstSentence(product.llm_summary?.why_this_wins) ||
    "Current price is within the normal range for this product.";

  // ── Store Comparison rows (merged online + quick-commerce) ──
  const baseStores: StoreRankingChoice[] =
    product.ranked_store_choices && product.ranked_store_choices.length > 0
      ? product.ranked_store_choices
      : product.listings.map((l, idx) => ({
          retailer: l.retailer,
          store_name: retailerLabel(l.retailer),
          url: l.listing_url,
          listed_price: l.current_listed_price || l.listed_price,
          checkout_cash_price: l.current_listed_price || l.listed_price,
          best_user_card_net_price: l.current_listed_price || l.listed_price,
          effective_price: l.current_listed_price || l.listed_price,
          in_stock: l.in_stock,
          is_current_store: idx === 0,
          seller_name: l.seller_name || "Seller not stated",
          peace_of_mind_score: l.trust_score ?? null,
          return_terms: "Not stated",
          warranty_terms: "Not stated",
          overall_score: 0,
          rank_badge: "",
          is_overall_winner: false,
          // Only the page the user opened is this product for certain
          store_bucket: idx === 0 && (l.match_confidence ?? 0) >= 1 ? "exact_match" : "unverified",
          eta_label: "Delivery not stated",
        }));

  // Quotes arriving from the live stream are kept apart so a card-wallet refresh cannot wipe them
  const allStores: StoreRankingChoice[] = [
    ...baseStores,
    ...liveStores
      .filter((q) => !baseStores.some((b) => b.url === q.url || b.retailer === q.retailer))
      .map((q) => ({
        ...q,
        store_name: storeProgress.find((p) => !p.quick && q.url.includes(p.domain))?.label || q.store_name,
      })),
  ];

  type UnifiedRow = {
    key: string;
    store: string;
    subtext: string;
    price: number;
    delivery: string;
    trustScore: number | null;
    inStock: boolean;
    isBest: boolean;
    isQuick: boolean;
    variantNote: string | null;
    url: string;
  };

  // Only confirmed exact variants are compared. The same model in another finish is shown beside them with a
  // label but cannot be best; everything else is listed apart.
  const isConfirmedVariant = (s: StoreRankingChoice) =>
    s.store_bucket === "exact_match" || s.store_bucket === "lesser_known_store";
  const otherVariantStores = allStores.filter((s) => !isConfirmedVariant(s) && !s.variant_note);

  const unifiedRows: UnifiedRow[] = [
    ...allStores
      .filter((s) => isConfirmedVariant(s) || s.variant_note)
      .map((s) => {
        const price = s.best_user_card_net_price ?? s.effective_price ?? s.listed_price;
        const eta = s.eta_label || (s.in_stock === false ? "Out of stock" : "Delivery not stated");
        return {
          key: `store-${s.url || s.retailer}`,
          store: s.store_name || retailerLabel(s.retailer),
          subtext: s.seller_name || "Seller not stated",
          price,
          delivery: !pinOk ? "Set your pincode" : s.in_stock === false ? "Out of stock" : eta,
          trustScore: s.peace_of_mind_score ?? null,
          inStock: s.in_stock !== false,
          isBest: false,
          isQuick: false,
          variantNote: isConfirmedVariant(s) ? null : s.variant_note || null,
          url: s.url,
        };
      }),
    ...quickCommerceQuotes.map((qc, idx) => ({
      key: `qc-${qc.platform}-${idx}`,
      store: qc.app_name,
      subtext: "Quick delivery app · variant not checked",
      price: qc.total_payable_inr,
      delivery: !pinOk ? "Set your pincode" : qc.in_stock ? qc.eta_minutes_label : "Out of stock",
      trustScore: null,
      inStock: qc.in_stock,
      isBest: false,
      isQuick: true,
      variantNote: null,
      url: qc.url,
    })),
  ].sort((a, b) => {
    if (a.inStock !== b.inStock) return a.inStock ? -1 : 1;
    if (!a.variantNote !== !b.variantNote) return a.variantNote ? 1 : -1;
    return a.price - b.price;
  });

  // Quick-commerce rows have not passed the variant check, so they never win
  const cheapest = unifiedRows.find((r) => r.inStock && !r.isQuick && !r.variantNote);
  if (cheapest) cheapest.isBest = true;
  const verifiedCount = unifiedRows.filter((r) => !r.isQuick && !r.variantNote).length;

  // ── Chart Data ──
  const chartPoints = (history?.observations || []).map((pt, idx) => ({
    idx,
    time: new Date(pt.observed_at).toLocaleDateString("en-IN", {
      month: "short",
      day: "numeric",
    }),
    price: pt.listed_price,
    retailer: retailerLabel(pt.retailer),
  }));

  const minPoint =
    chartPoints.length > 0
      ? chartPoints.reduce((min, p) => (p.price < min.price ? p : min), chartPoints[0])
      : null;
  const lastPoint = chartPoints.length > 0 ? chartPoints[chartPoints.length - 1] : null;

  // ── Accordion Summaries ──
  const offerCount = product.stacked_offers?.steps?.length || 0;
  const offersSummary =
    offerCount > 0 && product.stacked_offers
      ? `${offerCount} step${offerCount > 1 ? "s" : ""} · Save ${formatINR(product.stacked_offers.total_savings)}`
      : "No extra coupon or bank stack applied";

  const topSeller = product.seller_report?.sellers?.[0];
  const sellerScore = topSeller?.peace_of_mind_score ?? primaryListing.trust_score ?? null;
  const sellerTrustInfo = trustTone(sellerScore);
  const sellerSummary = `Seller trust: ${sellerTrustInfo.label}${sellerScore === null ? "" : ` · ${sellerScore}/100`}${
    topSeller?.seller_name || primaryListing.seller_name
      ? ` · ${topSeller?.seller_name || primaryListing.seller_name}`
      : ""
  }`;

  const warrantySummary =
    baseStores[0]?.warranty_terms && baseStores[0].warranty_terms !== "Not stated"
      ? `${baseStores[0].warranty_terms} · ${baseStores[0].return_terms}`
      : "Warranty not stated · Save your invoice in Vault";

  return (
    <div className="space-y-6">
      {/* ── a. Product Header ── */}
      <header className="space-y-4">
        <Link
          href="/"
          className="inline-flex items-center gap-1.5 text-[13px] font-medium text-muted hover:text-text transition-colors duration-150 min-h-[36px]"
        >
          <ArrowLeft strokeWidth={1.5} className="w-4 h-4" />
          <span>Home</span>
        </Link>

        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
          <div className="flex items-start gap-4 min-w-0">
            <div className="w-14 h-14 rounded-[8px] border border-border bg-surface-2 flex items-center justify-center flex-shrink-0 overflow-hidden">
              {imageUrl ? (
                <img
                  src={imageUrl}
                  alt={product.model_name}
                  className="w-full h-full object-contain p-1"
                />
              ) : (
                <Package strokeWidth={1.5} className="w-5 h-5 text-muted" />
              )}
            </div>

            <div className="min-w-0 space-y-1">
              <div className="text-[12px] text-muted">
                {product.brand} · {retailerLabel(primaryListing.retailer)}
                {!primaryListing.in_stock && " · Out of stock"}
              </div>
              <h1 className="text-[22px] sm:text-[28px] font-semibold text-text leading-tight">
                {product.model_name}
              </h1>
              <div className="flex items-baseline gap-2.5 pt-0.5">
                <span className="font-mono text-[20px] font-semibold tabular-nums text-text">
                  {formatINR(todayPrice)}
                </span>
                {mrpPrice && mrpPrice > todayPrice && (
                  <span className="font-mono text-[13px] tabular-nums text-muted line-through">
                    {formatINR(mrpPrice)}
                  </span>
                )}
                <span className="text-[12px] text-muted">price today</span>
              </div>
            </div>
          </div>

          {primaryListing.listing_url && (
            <a
              href={primaryListing.listing_url}
              target="_blank"
              rel="noreferrer"
              className="self-start sm:self-center flex-shrink-0"
            >
              <Button>
                <span>Open on {retailerLabel(primaryListing.retailer)}</span>
                <ExternalLink strokeWidth={1.5} className="w-4 h-4" />
              </Button>
            </a>
          )}
        </div>
      </header>

      {/* ── b. Verdict Card (primary visual anchor) ── */}
      <Card tone="accent" className="p-5 sm:p-6 space-y-3">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
          <div className="space-y-2 min-w-0">
            <Badge tone={verdict.tone}>{verdict.label}</Badge>
            <p className="text-[15px] text-text leading-relaxed">{verdictReason}</p>
          </div>

          <div className="sm:text-right flex-shrink-0 border-t sm:border-t-0 pt-3 sm:pt-0 border-border">
            <div className="text-[12px] text-muted">Best price</div>
            <div className="font-mono text-[28px] font-semibold tabular-nums text-accent leading-tight">
              {formatINR(bestPriceValue)}
            </div>
            <div className="text-[12px] text-muted mt-0.5">on {bestStoreName}</div>
          </div>
        </div>

        {selectedIds.length === 0 && (
          <div className="pt-2 border-t border-border flex flex-wrap items-center justify-between gap-2 text-[13px]">
            <span className="text-muted">No cards selected — add yours to see card savings.</span>
            <button
              type="button"
              onClick={openWallet}
              className="font-medium text-accent hover:underline min-h-[36px]"
            >
              Choose cards
            </button>
          </div>
        )}
      </Card>

      {/* ── c. Store Comparison ── */}
      <Card className="p-5 sm:p-6 space-y-4">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div>
            <h2 className="text-[20px] font-semibold text-text">Store comparison</h2>
            <p className="text-[13px] text-muted mt-0.5">
              {`${verifiedCount} verified price${verifiedCount === 1 ? "" : "s"}`}
              {!pinOk && " · Set your pincode for delivery and quick delivery apps"}
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <input
              type="text"
              aria-label="Delivery pincode"
              maxLength={6}
              value={pincode}
              onChange={(e) => setPincode(e.target.value.replace(/\D/g, ""))}
              className="w-20 min-h-[40px] px-2.5 rounded-[8px] border border-border bg-surface text-center font-mono text-[13px] tabular-nums text-text focus:border-accent focus:outline-none"
              placeholder="Pincode"
            />

            <Button
              variant="outline"
              size="sm"
              onClick={handleStreamAllStores}
              disabled={streamingStores}
            >
              <RefreshCw
                strokeWidth={1.5}
                className={`w-3.5 h-3.5 ${streamingStores ? "animate-spin" : ""}`}
              />
              <span>{streamingStores ? "Checking..." : "Re-check stores"}</span>
            </Button>
          </div>
        </div>

        <CompareProgress
          phase={storePhase}
          loaded={{ store: retailerLabel(primaryListing.retailer), elapsedMs: loadInfo?.elapsedMs ?? null }}
          searchMessage={searchMessage}
          storesListed={storesListed}
          stores={storeProgress}
          elapsedMs={elapsedMs}
          cheapest={cheapest ? { store: cheapest.store, price: cheapest.price } : null}
        />

        {unifiedRows.length === 0 && !streamingStores ? (
          <p className="text-[13px] text-muted py-4">
            No store listings found. Try Re-check stores.
          </p>
        ) : (
          <>
            {/* Desktop Table */}
            <div className="hidden md:block">
              <TableWrapper>
                <thead>
                  <tr>
                    <Th>Store</Th>
                    <Th>Price</Th>
                    <Th>Delivery</Th>
                    <Th>Trust</Th>
                    <Th className="text-right">Link</Th>
                  </tr>
                </thead>
                <tbody>
                  {unifiedRows.map((row) => {
                    const trust = trustTone(row.trustScore);
                    return (
                      <tr
                        key={row.key}
                        className={`animate-fade-in-up transition-colors duration-500 ${
                          row.isBest ? "bg-accent-subtle/40" : "hover:bg-surface-2/40"
                        }`}
                      >
                        <Td>
                          <div className="flex items-center gap-2">
                            <span className="font-medium text-text">{row.store}</span>
                            {row.isBest && <Badge tone="accent">Best</Badge>}
                            {row.isQuick && <Badge tone="neutral">Quick</Badge>}
                          </div>
                          <div className="text-[12px] text-muted">{row.subtext}</div>
                          {row.variantNote && <div className="text-[12px] text-warn">{row.variantNote}</div>}
                        </Td>
                        <Td className="font-mono font-medium tabular-nums text-text">
                          {formatINR(row.price)}
                        </Td>
                        <Td className={row.inStock ? "text-text" : "text-danger"}>
                          {row.delivery}
                        </Td>
                        <Td>
                          <span
                            title={row.trustScore === null ? "No seller data" : `Seller trust score: ${row.trustScore}/100`}
                            className="inline-flex items-center gap-1.5 text-[13px]"
                          >
                            <Badge tone={trust.tone}>{trust.label}</Badge>
                            {row.trustScore !== null && (
                              <span className="font-mono text-[12px] text-muted tabular-nums">
                                {row.trustScore}/100
                              </span>
                            )}
                          </span>
                        </Td>
                        <Td className="text-right">
                          {row.url && (
                            <a
                              href={row.url}
                              target="_blank"
                              rel="noreferrer"
                              className="inline-flex items-center gap-1 text-[13px] font-medium text-accent hover:underline"
                            >
                              <span>Open</span>
                              <ExternalLink strokeWidth={1.5} className="w-3.5 h-3.5" />
                            </a>
                          )}
                        </Td>
                      </tr>
                    );
                  })}

                </tbody>
              </TableWrapper>
            </div>

            {/* Mobile Stacked Rows (375px safe) */}
            <div className="md:hidden divide-y divide-border border-t border-border">
              {unifiedRows.map((row) => {
                const trust = trustTone(row.trustScore);
                return (
                  <div
                    key={row.key}
                    className={`py-3.5 space-y-2 animate-fade-in-up transition-colors duration-500 ${row.isBest ? "bg-accent-subtle/30 -mx-5 px-5" : ""}`}
                  >
                    <div className="flex items-start justify-between gap-3">
                      <div className="min-w-0">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="text-[14px] font-medium text-text">{row.store}</span>
                          {row.isBest && <Badge tone="accent">Best</Badge>}
                          {row.isQuick && <Badge tone="neutral">Quick</Badge>}
                        </div>
                        <div className="text-[12px] text-muted truncate">{row.subtext}</div>
                        {row.variantNote && <div className="text-[12px] text-warn">{row.variantNote}</div>}
                      </div>
                      <div className="font-mono text-[15px] font-semibold tabular-nums text-text flex-shrink-0">
                        {formatINR(row.price)}
                      </div>
                    </div>

                    <div className="flex items-center justify-between gap-2 text-[12px]">
                      <div className="flex items-center gap-2 text-muted">
                        <span className={row.inStock ? "" : "text-danger"}>{row.delivery}</span>
                        <span>·</span>
                        <span>
                          Trust: {trust.label}{row.trustScore === null ? "" : ` (${row.trustScore}/100)`}
                        </span>
                      </div>
                      {row.url && (
                        <a
                          href={row.url}
                          target="_blank"
                          rel="noreferrer"
                          className="min-h-[44px] px-2 inline-flex items-center gap-1 font-medium text-accent"
                        >
                          <span>Open</span>
                          <ExternalLink strokeWidth={1.5} className="w-3.5 h-3.5" />
                        </a>
                      )}
                    </div>
                  </div>
                );
              })}

            </div>
          </>
        )}

        {confirmLinks.length > 0 && (
          <ul className="mt-3 space-y-1 text-[13px] text-muted">
            {confirmLinks.map((c) => (
              <li key={c.url} className="flex justify-between gap-3">
                <span className="truncate">{c.store_name} · {c.title}</span>
                <a href={c.url} target="_blank" rel="noopener noreferrer" className="text-accent">
                  Open to confirm
                </a>
              </li>
            ))}
          </ul>
        )}
        {otherVariantStores.length > 0 && (
          <details className="border-t border-border pt-3">
            <summary className="cursor-pointer text-[13px] font-medium text-muted">
              {`${otherVariantStores.length} listing${otherVariantStores.length === 1 ? "" : "s"} not compared: different variant or variant not confirmed`}
            </summary>
            <ul className="mt-2 divide-y divide-border">
              {otherVariantStores.map((s) => (
                <li key={`other-${s.url || s.retailer}`} className="py-2.5 flex items-start justify-between gap-3">
                  <div className="min-w-0 space-y-1">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="text-[13px] font-medium text-text">{s.store_name || retailerLabel(s.retailer)}</span>
                      <Badge tone="neutral">
                        {s.store_bucket === "variant_mismatch" ? "Different variant" : "Needs review"}
                      </Badge>
                    </div>
                    {(s.variant_diff_badges || []).length > 0 && (
                      <div className="text-[12px] text-muted">{(s.variant_diff_badges || []).slice(0, 3).join(" · ")}</div>
                    )}
                  </div>
                  <div className="flex items-center gap-2 flex-shrink-0">
                    <span className="font-mono text-[13px] tabular-nums text-muted">{formatINR(s.listed_price)}</span>
                    {s.url && (
                      <a href={s.url} target="_blank" rel="noreferrer" className="min-h-[44px] px-2 inline-flex items-center text-accent" aria-label={`Open ${s.store_name}`}>
                        <ExternalLink strokeWidth={1.5} className="w-3.5 h-3.5" />
                      </a>
                    )}
                  </div>
                </li>
              ))}
            </ul>
          </details>
        )}
      </Card>

      {/* ── d. Price History Chart ── */}
      <Card className="p-5 sm:p-6 space-y-4">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div>
            <h2 className="text-[20px] font-semibold text-text">Price history</h2>
            <div className="flex flex-wrap items-center gap-4 text-[13px] text-muted mt-0.5">
              {minPoint && (
                <span>
                  Low:{" "}
                  <strong className="font-mono font-medium tabular-nums text-text">
                    {formatINR(minPoint.price)}
                  </strong>
                </span>
              )}
              {lastPoint && (
                <span>
                  Current:{" "}
                  <strong className="font-mono font-medium tabular-nums text-accent">
                    {formatINR(lastPoint.price)}
                  </strong>
                </span>
              )}
              {!minPoint && <span>Tracked from store checks over time</span>}
            </div>
          </div>

          <Toggle
            ariaLabel="Price history range"
            value={historyDays}
            onChange={setHistoryDays}
            options={[
              { value: 30, label: "30d" },
              { value: 90, label: "90d" },
              { value: 3650, label: "All" },
            ]}
          />
        </div>

        {chartPoints.length > 0 ? (
          <div className="h-56 w-full pt-2">
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={chartPoints} margin={{ top: 10, right: 12, left: 0, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="var(--border)" vertical={false} />
                <XAxis
                  dataKey="time"
                  stroke="var(--muted)"
                  fontSize={12}
                  tickLine={false}
                  axisLine={{ stroke: "var(--border)" }}
                />
                <YAxis
                  stroke="var(--muted)"
                  fontSize={12}
                  tickLine={false}
                  axisLine={false}
                  tickFormatter={(val) => `₹${Math.round(val / 1000)}k`}
                />
                <Tooltip
                  content={({ active, payload }) => {
                    if (active && payload && payload.length) {
                      const d = payload[0].payload;
                      return (
                        <div className="rounded-[8px] border border-border bg-surface px-3 py-2 shadow-popover text-[12px] space-y-0.5">
                          <div className="text-muted">
                            {d.time} · {d.retailer}
                          </div>
                          <div className="font-mono text-[14px] font-semibold tabular-nums text-text">
                            {formatINR(d.price)}
                          </div>
                        </div>
                      );
                    }
                    return null;
                  }}
                />
                <Line
                  type="monotone"
                  dataKey="price"
                  stroke="var(--accent)"
                  strokeWidth={2}
                  dot={false}
                  activeDot={{ r: 4, fill: "var(--accent)", stroke: "var(--surface)", strokeWidth: 2 }}
                />
                {minPoint && (
                  <ReferenceDot
                    x={minPoint.time}
                    y={minPoint.price}
                    r={4}
                    fill="var(--surface)"
                    stroke="var(--accent)"
                    strokeWidth={2}
                  />
                )}
                {lastPoint && (
                  <ReferenceDot
                    x={lastPoint.time}
                    y={lastPoint.price}
                    r={4}
                    fill="var(--accent)"
                    stroke="var(--surface)"
                    strokeWidth={2}
                  />
                )}
              </LineChart>
            </ResponsiveContainer>
          </div>
        ) : (
          <div className="rounded-[8px] border border-border bg-surface-2/60 p-8 text-center">
            <p className="text-[13px] text-muted">
              Not enough price points yet. Prices are recorded each time this product is checked.
            </p>
          </div>
        )}
      </Card>

      {/* ── e. Your Best Way to Pay ── */}
      {product.cash_vs_points && (
        <CashVsPointsSection
          report={product.cash_vs_points}
          retailerLabel={retailerLabel(primaryListing.retailer)}
          refreshingTerms={refreshingTerms}
          onRefreshLiveTerms={handleRefreshLiveTerms}
          onChooseCards={openWallet}
        />
      )}

      {/* ── f. Collapsed Accordions (closed by default with 1-line summary) ── */}
      <div className="space-y-2.5">
        <Accordion title="Offers & card breakdown" summary={offersSummary}>
          {product.stacked_offers && product.stacked_offers.steps.length > 0 ? (
            <div className="space-y-4">
              <div className="divide-y divide-border text-[13px]">
                {product.stacked_offers.steps.map((st, idx) => {
                  const isFee = st.verification_status === "fee";
                  return (
                    <div key={idx} className="py-2.5 flex items-center justify-between gap-4">
                      <div>
                        <div className="font-medium text-text">{st.step_name}</div>
                        <div className="text-[12px] text-muted">{st.description}</div>
                      </div>
                      <div className="text-right font-mono tabular-nums flex-shrink-0">
                        <div className={isFee ? "text-danger" : "text-accent"}>
                          {isFee ? "+" : "-"}
                          {formatINR(st.amount_deducted)}
                        </div>
                        <div className="text-[12px] text-muted">{formatINR(st.running_price)}</div>
                      </div>
                    </div>
                  );
                })}
              </div>

              {product.stacked_offers.alternative_paths?.length > 0 && (
                <div className="pt-2 border-t border-border space-y-2">
                  <div className="text-[12px] font-medium text-muted">Other card options</div>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                    {product.stacked_offers.alternative_paths.map((ap, idx) => (
                      <div
                        key={idx}
                        className="rounded-[8px] border border-border bg-surface-2/50 p-3 text-[13px] space-y-1"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-medium text-text">{ap.title}</span>
                          <span className="font-mono text-accent tabular-nums">
                            Save {formatINR(ap.potential_savings)}
                          </span>
                        </div>
                        <div className="text-[12px] text-muted">{ap.eligibility}</div>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>
          ) : (
            <p className="text-[13px] text-muted">
              No active bank or coupon stack found for this listing.
            </p>
          )}
        </Accordion>

        <Accordion title="Seller trust" summary={sellerSummary}>
          {product.seller_report && product.seller_report.sellers.length > 0 ? (
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              {product.seller_report.sellers.map((s, idx) => {
                const st = trustTone(s.peace_of_mind_score);
                return (
                  <div
                    key={idx}
                    className="rounded-[8px] border border-border bg-surface-2/40 p-3.5 space-y-2"
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div>
                        <div className="text-[14px] font-medium text-text">{s.seller_name}</div>
                        <div className="text-[12px] text-muted">
                          {s.fulfillment_type || "Direct"} · {s.return_policy}
                        </div>
                      </div>
                      <Badge tone={st.tone}>
                        {st.label}{s.peace_of_mind_score === null ? "" : ` · ${s.peace_of_mind_score}/100`}
                      </Badge>
                    </div>
                    {s.pros.length > 0 && (
                      <ul className="text-[12px] text-muted space-y-0.5">
                        {s.pros.slice(0, 2).map((p, pIdx) => (
                          <li key={pIdx}>+ {p}</li>
                        ))}
                      </ul>
                    )}
                    {s.cons.length > 0 && (
                      <ul className="text-[12px] text-danger space-y-0.5">
                        {s.cons.slice(0, 2).map((c, cIdx) => (
                          <li key={cIdx}>- {c}</li>
                        ))}
                      </ul>
                    )}
                  </div>
                );
              })}
            </div>
          ) : (
            <p className="text-[13px] text-muted">
              Primary seller: {primaryListing.seller_name || "not stated"}.
            </p>
          )}
        </Accordion>

        <Accordion
          title="Exchange value"
          summary="Compare store trade-in against external buyback quotes"
        >
          <div className="space-y-4">
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
              <div>
                <label className="block text-[12px] text-muted mb-1">New device price (₹)</label>
                <input
                  type="number"
                  value={newDevicePrice}
                  onChange={(e) => setNewDevicePrice(Number(e.target.value))}
                  className="w-full min-h-[44px] px-3 rounded-[8px] border border-border bg-surface font-mono text-[14px] tabular-nums text-text focus:border-accent focus:outline-none"
                />
              </div>
              <div>
                <label className="block text-[12px] text-muted mb-1">Store exchange quote (₹)</label>
                <input
                  type="number"
                  value={marketplaceQuote || ""}
                  onChange={(e) => setMarketplaceQuote(Number(e.target.value))}
                  className="w-full min-h-[44px] px-3 rounded-[8px] border border-border bg-surface font-mono text-[14px] tabular-nums text-text focus:border-accent focus:outline-none"
                />
              </div>
              <div>
                <label className="block text-[12px] text-muted mb-1">External buyback quote (₹)</label>
                <input
                  type="number"
                  value={externalQuote || ""}
                  onChange={(e) => setExternalQuote(Number(e.target.value))}
                  className="w-full min-h-[44px] px-3 rounded-[8px] border border-border bg-surface font-mono text-[14px] tabular-nums text-text focus:border-accent focus:outline-none"
                />
              </div>
            </div>

            <Button variant="outline" onClick={handleExchangeCompare} disabled={exchangeLoading || !marketplaceQuote || !externalQuote}>
              {exchangeLoading ? "Calculating..." : "Compare trade-in options"}
            </Button>

            {exchangeResult && (
              <div className="rounded-[8px] border border-border bg-surface-2/50 p-4 space-y-3 text-[13px]">
                <p className="text-text">{exchangeResult.reasoning}</p>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <div className="rounded-[8px] border border-border bg-surface p-3 space-y-1">
                    <div className="font-medium text-text">Store exchange</div>
                    <div className="text-[12px] text-muted">
                      Haircut: -{exchangeResult.marketplace_option.haircut_pct}%
                    </div>
                    <div className="font-mono font-semibold tabular-nums text-text">
                      Net upgrade: {formatINR(exchangeResult.marketplace_option.effective_upgrade_cost)}
                    </div>
                  </div>
                  <div className="rounded-[8px] border border-border bg-surface p-3 space-y-1">
                    <div className="font-medium text-text">External buyback</div>
                    <div className="text-[12px] text-muted">
                      Haircut: -{exchangeResult.external_option.haircut_pct}%
                    </div>
                    <div className="font-mono font-semibold tabular-nums text-accent">
                      Net upgrade: {formatINR(exchangeResult.external_option.effective_upgrade_cost)}
                    </div>
                  </div>
                </div>
              </div>
            )}
          </div>
        </Accordion>

        <Accordion title="Warranty" summary={warrantySummary}>
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 text-[13px]">
            <div className="space-y-1 text-muted">
              <p className="text-text font-medium">{warrantySummary}</p>
              <p>Upload your PDF tax invoice after buying to track expiry dates automatically.</p>
            </div>
            <Link href="/vault" className="flex-shrink-0">
              <Button variant="outline" size="sm">
                Open Vault
              </Button>
            </Link>
          </div>
        </Accordion>
      </div>
    </div>
  );
}
