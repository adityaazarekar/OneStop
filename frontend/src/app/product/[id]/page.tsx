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
import { StoreOffersPanel } from "@/components/StoreOffersPanel";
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
  const [pinHydrated, setPinHydrated] = useState<boolean>(false);
  const pinOk = /^[1-9]\d{5}$/.test(pincode);
  const [storeSort, setStoreSort] = useState<"cheapest" | "fastest">("cheapest");
  const [closestNotice, setClosestNotice] = useState<string | null>(null);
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

  // Sync pincode from ?pincode=, #pincode=, or localStorage BEFORE the first comparison stream runs.
  useEffect(() => {
    const fromQuery = new URLSearchParams(window.location.search).get("pincode");
    const fromHash = new URLSearchParams(window.location.hash.slice(1)).get("pincode");
    const saved = fromQuery || fromHash || localStorage.getItem("onestop_pincode") || "";
    if (/^[1-9]\d{5}$/.test(saved)) setPincode(saved);
    setPinHydrated(true);
  }, []);
  useEffect(() => {
    if (!pinOk) return;
    localStorage.setItem("onestop_pincode", pincode);
    const nextHash = `#pincode=${pincode}`;
    if (window.location.hash !== nextHash) {
      window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}${nextHash}`);
    }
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
    setClosestNotice(null);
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
            terminal_status: d.terminal_status,
            reason: d.reason,
            retryable: d.retryable,
            price: d.price,
            quick: d.stage === "qc_done",
          });
        }
      });

      on("store_quote", (d) => {
        const q = d.quote;
        if (!q) return;
        const rawP = Number(q.listed_price || 0);
        const cashP = rawP > 0 ? Math.round(rawP + (q.delivery_fee || 0)) : 0;
        const row: StoreRankingChoice = {
          retailer: q.retailer,
          store_name: retailerLabel(q.retailer),
          title: q.title || "",
          url: q.url,
          listed_price: rawP,
          mrp: q.mrp ?? null,
          checkout_cash_price: cashP,
          best_user_card_net_price: cashP,
          effective_price: cashP,
          in_stock: q.in_stock !== false,
          is_current_store: false,
          seller_name: q.seller_name || "Seller not stated",
          seller_type: q.seller_type || undefined,
          peace_of_mind_score: null,
          return_terms: "Not stated",
          warranty_terms: "Not stated",
          overall_score: 0,
          rank_badge: "Live",
          is_overall_winner: false,
          store_bucket: q.store_bucket || "unverified",
          variant_diff_badges: q.variant_diff_badges || [],
          variant_note: q.variant_note || null,
          eta_label: q.delivery_estimate || q.eta_label || (q.in_stock === false ? "Out of stock" : "Delivery not confirmed"),
          pincode_confirmed: Boolean(q.pincode_confirmed),
          is_grey_import: Boolean(q.is_grey_import),
          grey_import_reason: q.grey_import_reason || null,
          title_spec_conflict: Boolean(q.title_spec_conflict),
          price_unconfirmed: Boolean(q.price_unconfirmed),
          raw_bank_offers: q.raw_bank_offers || [],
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

      on("complete", (d) => {
        if (d?.closest_only_notice) setClosestNotice(d.closest_only_notice);
        finish("done");
      });

      es.onerror = () => {
        if (runId === runRef.current) finish("error");
      };
    } catch {
      if (runId === runRef.current) finish("error");
    }
  };

  // Compare across stores once both product AND saved/URL pincode are hydrated
  useEffect(() => {
    if (!product || !pinHydrated || autoRanRef.current === productId) return;
    autoRanRef.current = productId;
    try {
      const saved = sessionStorage.getItem(`onestop:load:${productId}`);
      setLoadInfo(saved ? JSON.parse(saved) : null);
    } catch {}
    handleStreamAllStores();
  }, [product, productId, pinHydrated]);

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

  const isConfirmedVariant = (s: StoreRankingChoice) =>
    (s.store_bucket === "exact_match" || s.store_bucket === "lesser_known_store") &&
    !s.is_grey_import &&
    !s.title_spec_conflict &&
    !s.price_unconfirmed;

  const exactRows = allStores.filter((s) => isConfirmedVariant(s) && s.in_stock !== false);
  const closeRows = allStores.filter((s) => !isConfirmedVariant(s) || s.in_stock === false);
  const exactBaseline = exactRows.reduce(
    (min, r) => (r.listed_price > 0 && r.listed_price < min ? r.listed_price : min),
    Infinity
  );

  const etaRank = (eta: string) => {
    const low = (eta || "").toLowerCase();
    const minM = low.match(/(\d+)\s*min/);
    if (minM) return Number(minM[1]) / 1440;
    const dayM = low.match(/in\s+(\d+)\s*day/);
    if (dayM) return Number(dayM[1]);
    if (low.includes("today")) return 0.5;
    if (low.includes("tomorrow")) return 1;
    if (low.includes("out of stock")) return 9999;
    return 100;
  };

  const sortStores = (list: StoreRankingChoice[]) =>
    [...list].sort((a, b) => {
      const aStock = a.in_stock !== false;
      const bStock = b.in_stock !== false;
      if (aStock !== bStock) return aStock ? -1 : 1;
      if (storeSort === "fastest") {
        const diff = etaRank(a.eta_label || "") - etaRank(b.eta_label || "");
        if (diff !== 0) return diff;
      }
      const ap = a.listed_price > 0 ? a.listed_price : 9e9;
      const bp = b.listed_price > 0 ? b.listed_price : 9e9;
      const aPen = (a.variant_diff_badges?.length || 0) + (a.is_grey_import ? 2 : 0);
      const bPen = (b.variant_diff_badges?.length || 0) + (b.is_grey_import ? 2 : 0);
      if (aStock && !isConfirmedVariant(a) && !isConfirmedVariant(b) && aPen !== bPen) return aPen - bPen;
      return ap - bp;
    });

  const sortedExact = sortStores(exactRows);
  const sortedClose = sortStores(closeRows);
  const failedProgress = storeProgress.filter(
    (s) => s.status === "blocked" || s.status === "timeout" || s.status === "no_price"
  );
  const cheapest = sortedExact.length > 0 ? sortedExact[0] : null;
  const verifiedCount = sortedExact.length;

  const specPills: string[] = [];
  if (product.variant_specs?.ram_gb) specPills.push(`${product.variant_specs.ram_gb}GB RAM`);
  if (product.variant_specs?.storage_gb) {
    const sg = Number(product.variant_specs.storage_gb);
    specPills.push(sg >= 1024 && sg % 1024 === 0 ? `${sg / 1024}TB` : `${sg}GB`);
  }
  if (product.variant_specs?.color) specPills.push(String(product.variant_specs.color));
  if (product.variant_specs?.size) specPills.push(String(product.variant_specs.size));
  const primaryDelivery =
    typeof product.variant_specs?.delivery_estimate === "string"
      ? product.variant_specs.delivery_estimate
      : null;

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
              <h1 className="text-[22px] sm:text-[26px] font-semibold text-text leading-tight">
                {product.model_name}
              </h1>
              {specPills.length > 0 && (
                <div className="flex flex-wrap gap-1.5 pt-0.5">
                  {specPills.map((pill) => (
                    <span
                      key={pill}
                      className="inline-flex items-center rounded-[6px] border border-border bg-surface-2 px-2 py-0.5 text-[11px] font-medium text-text"
                    >
                      {pill}
                    </span>
                  ))}
                </div>
              )}
              <div className="flex flex-wrap items-baseline gap-2.5 pt-0.5">
                <span className="font-mono text-[20px] font-semibold tabular-nums text-text">
                  {formatINR(todayPrice)}
                </span>
                {mrpPrice && mrpPrice > todayPrice && (
                  <span className="font-mono text-[13px] tabular-nums text-muted line-through">
                    {formatINR(mrpPrice)}
                  </span>
                )}
                <span className="text-[12px] text-muted">
                  {primaryDelivery
                    ? `${primaryDelivery}${pinOk ? ` · pincode ${pincode}` : ""}`
                    : pinOk
                      ? `Delivery date not confirmed for ${pincode}`
                      : "Set pincode for delivery estimate"}
                </span>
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

      {/* ── b. Actionable Recommendation Card ── */}
      <Card tone="accent" className="p-5 sm:p-6 space-y-4">
        <div className="flex flex-col sm:flex-row sm:items-start justify-between gap-4">
          <div className="space-y-2 min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <Badge tone="accent">OneStop recommendation</Badge>
              <Badge tone={verdict.tone}>{verdict.label}</Badge>
            </div>
            <p className="text-[15px] font-medium text-text leading-relaxed">
              {product.recommendation?.headline || verdictReason}
            </p>
            {product.recommendation?.arithmetic_line && (
              <div className="text-[12px] font-mono tabular-nums text-muted">
                {product.recommendation.arithmetic_line}
              </div>
            )}
          </div>

          <div className="sm:text-right flex-shrink-0 border-t sm:border-t-0 pt-3 sm:pt-0 border-border">
            <div className="text-[12px] text-muted">Effective price</div>
            <div className="font-mono text-[28px] font-semibold tabular-nums text-accent leading-tight">
              {formatINR(product.recommendation?.effective_price_inr || bestPriceValue)}
            </div>
            <div className="text-[12px] text-muted mt-0.5">
              on {product.recommendation?.best_store || bestStoreName}
            </div>
          </div>
        </div>

        {product.recommendation?.steps && product.recommendation.steps.length > 0 && (
          <ol className="list-decimal list-inside space-y-1 text-[13px] text-text border-t border-border/70 pt-3">
            {product.recommendation.steps.map((step, i) => (
              <li key={i} className="leading-relaxed">{step}</li>
            ))}
          </ol>
        )}

        {product.recommendation?.caveat && (
          <div className="text-[12px] text-muted">
            <span className="font-medium text-text">Watch out: </span>
            {product.recommendation.caveat}
          </div>
        )}

        {product.recommendation?.why_not_others && product.recommendation.why_not_others.length > 0 && (
          <details className="border-t border-border/70 pt-2.5 text-[12px]">
            <summary className="cursor-pointer font-medium text-text">
              Why not the others? ({product.recommendation.why_not_others.length})
            </summary>
            <ul className="mt-2 space-y-1 text-muted">
              {product.recommendation.why_not_others.map((w, idx) => (
                <li key={`${w.store}-${idx}`}>
                  <strong className="text-text">{w.store}:</strong> {w.reason}
                </li>
              ))}
            </ul>
          </details>
        )}

        <div className="pt-2 border-t border-border/70 flex flex-wrap items-center justify-between gap-2 text-[12px]">
          <div className="flex flex-wrap gap-1.5">
            {(product.recommendation?.follow_up_prompts || []).map((fp) => (
              <button
                key={fp.id}
                type="button"
                onClick={() => {
                  if (fp.id === "exchange") {
                    document.getElementById("exchange-calculator")?.scrollIntoView({ behavior: "smooth" });
                  } else if (fp.id === "sale") {
                    document.getElementById("price-history-card")?.scrollIntoView({ behavior: "smooth" });
                  } else {
                    document.getElementById("store-comparison-card")?.scrollIntoView({ behavior: "smooth" });
                  }
                }}
                className="rounded-full border border-border bg-surface px-3 py-1 text-[12px] font-medium text-text hover:bg-surface-2 transition-colors"
              >
                {fp.label}
              </button>
            ))}
          </div>
          {selectedIds.length === 0 && (
            <button
              type="button"
              onClick={openWallet}
              className="font-medium text-accent hover:underline min-h-[32px]"
            >
              Add my cards
            </button>
          )}
        </div>
      </Card>

      {/* ── c. Store Comparison ── */}
      <Card id="store-comparison-card" className="p-5 sm:p-6 space-y-4">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div>
            <h2 className="text-[20px] font-semibold text-text">Store comparison</h2>
            <p className="text-[13px] text-muted mt-0.5">
              {`${verifiedCount} exact in-stock store${verifiedCount === 1 ? "" : "s"}`}
              {sortedClose.length > 0 ? ` · ${sortedClose.length} close / other` : ""}
              {pinOk ? ` · pincode ${pincode}` : " · Set your pincode for delivery"}
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <Toggle
              ariaLabel="Sort stores"
              value={storeSort}
              onChange={(v) => setStoreSort(v as "cheapest" | "fastest")}
              options={[
                { value: "cheapest", label: "Cheapest" },
                { value: "fastest", label: "Fastest" },
              ]}
            />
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
              <span>{streamingStores ? "Checking..." : "Re-check"}</span>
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
          cheapest={cheapest ? { store: cheapest.store_name, price: cheapest.listed_price } : null}
          onRetry={handleStreamAllStores}
        />

        {/* Exact in-stock store rows */}
        <div className="divide-y divide-border rounded-[10px] border border-border bg-surface overflow-hidden">
          {sortedExact.map((s, idx) => {
            const isBest = idx === 0 && s.in_stock !== false;
            const trust = trustTone(s.peace_of_mind_score ?? null);
            const showStructuredPanel =
              (s.is_current_store || s.retailer === primaryListing.retailer) &&
              product.structured_offers;
            return (
              <div
                key={`exact-${s.url || s.retailer}`}
                className={`p-4 space-y-2 ${isBest ? "bg-accent-subtle/30" : ""}`}
              >
                <div className="flex items-start justify-between gap-3">
                  <div className="min-w-0 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-[14px] font-semibold text-text">
                        {s.store_name || retailerLabel(s.retailer)}
                      </span>
                      {isBest && <Badge tone="accent">Best verified</Badge>}
                      {s.is_current_store && <Badge tone="neutral">This page</Badge>}
                    </div>
                    <div className="flex flex-wrap items-center gap-2 text-[12px] text-muted">
                      <span>{s.seller_name || "Seller not stated"}</span>
                      <span>·</span>
                      <span>
                        {!pinOk
                          ? "Set pincode for delivery"
                          : s.is_current_store && primaryDelivery
                            ? primaryDelivery
                            : s.eta_label || `Delivery not confirmed for ${pincode}`}
                      </span>
                      <span>·</span>
                      <span>Trust: {trust.label}{s.peace_of_mind_score !== null ? ` (${s.peace_of_mind_score}/100)` : ""}</span>
                    </div>
                  </div>

                  <div className="flex-shrink-0 text-right">
                    {s.url ? (
                      <a
                        href={s.url}
                        target="_blank"
                        rel="noreferrer"
                        className="inline-flex items-center gap-1.5 rounded-[8px] bg-accent px-3 py-2 font-mono text-[14px] font-semibold tabular-nums text-accent-fg hover:bg-accent-hover whitespace-nowrap"
                      >
                        <span>{formatINR(s.listed_price)}</span>
                        <ExternalLink strokeWidth={1.75} className="w-3.5 h-3.5" />
                      </a>
                    ) : (
                      <span className="font-mono text-[15px] font-semibold tabular-nums text-text">
                        {formatINR(s.listed_price)}
                      </span>
                    )}
                  </div>
                </div>

                {showStructuredPanel && product.structured_offers && (
                  <StoreOffersPanel
                    bundle={product.structured_offers}
                    storeLabel={s.store_name || retailerLabel(s.retailer)}
                    defaultOpen={isBest}
                    onManageCards={openWallet}
                  />
                )}
              </div>
            );
          })}

          {streamingStores && sortedExact.length === 0 && (
            <div className="p-4 space-y-2">
              <Skeleton className="h-5 w-40" />
              <Skeleton className="h-4 w-64" />
            </div>
          )}
        </div>

        {/* Plain one-sentence explanation + INLINE close-variant matches */}
        {sortedClose.length > 0 && (
          <div className="space-y-2 pt-1">
            <div className="rounded-[8px] border border-border bg-surface-2/60 px-3.5 py-2.5 text-[13px] text-muted">
              {closestNotice ||
                "Searched top Indian stores — couldn't find another in-stock listing for this exact variant. These are the closest matches found:"}
            </div>

            <div className="divide-y divide-border rounded-[10px] border border-border bg-surface overflow-hidden">
              {sortedClose.map((s) => {
                const isOos = s.in_stock === false;
                const delta =
                  s.listed_price > 0 && Number.isFinite(exactBaseline)
                    ? Math.round(s.listed_price - exactBaseline)
                    : null;
                return (
                  <div
                    key={`close-${s.url || s.retailer}`}
                    className={`p-4 space-y-1.5 ${isOos ? "opacity-75 bg-surface-2/30" : ""}`}
                  >
                    <div className="flex items-start justify-between gap-3">
                      <div className="min-w-0 space-y-1.5">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="text-[14px] font-semibold text-text">
                            {s.store_name || retailerLabel(s.retailer)}
                          </span>
                          {isOos && <Badge tone="danger">Out of stock</Badge>}
                          {s.is_grey_import && <Badge tone="danger">Grey import risk</Badge>}
                          {s.title_spec_conflict && <Badge tone="warn">Conflicting details</Badge>}
                        </div>

                        {(s.variant_diff_badges || []).length > 0 && (
                          <div className="flex flex-wrap gap-1.5">
                            {(s.variant_diff_badges || []).slice(0, 4).map((chip) => (
                              <span
                                key={chip}
                                className="inline-flex items-center rounded-[6px] border border-warn/40 bg-warn-subtle px-2 py-0.5 text-[11px] font-medium text-warn"
                              >
                                {chip}
                              </span>
                            ))}
                          </div>
                        )}

                        {s.title && (
                          <div className="text-[12px] text-muted line-clamp-1">{s.title}</div>
                        )}
                      </div>

                      <div className="flex-shrink-0 text-right space-y-1">
                        {s.url ? (
                          <a
                            href={s.url}
                            target="_blank"
                            rel="noreferrer"
                            className="inline-flex items-center gap-1.5 rounded-[8px] border border-border bg-surface-2 px-3 py-1.5 font-mono text-[13px] font-semibold tabular-nums text-text hover:bg-surface whitespace-nowrap"
                          >
                            <span>
                              {s.listed_price > 0 && !s.price_unconfirmed
                                ? formatINR(s.listed_price)
                                : "View price"}
                            </span>
                            <ExternalLink strokeWidth={1.5} className="w-3.5 h-3.5 text-muted" />
                          </a>
                        ) : null}
                        {delta !== null && delta !== 0 && !s.price_unconfirmed && (
                          <div className="text-[11px] font-mono tabular-nums text-muted">
                            {delta > 0 ? `+${formatINR(delta)}` : formatINR(delta)} vs exact
                          </div>
                        )}
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        )}

        {/* Couldn't check stores (blocked/timeout/parse error) with retry */}
        {!streamingStores && failedProgress.length > 0 && (
          <div className="rounded-[8px] border border-border bg-surface-2/40 px-3.5 py-2.5 flex flex-wrap items-center justify-between gap-2 text-[12px] text-muted">
            <span>
              <strong className="text-text">Couldn&apos;t check:</strong>{" "}
              {failedProgress.map((f) => f.label).join(", ")} (anti-bot block or timeout).
            </span>
            <button
              type="button"
              onClick={handleStreamAllStores}
              className="font-medium text-accent hover:underline"
            >
              Retry
            </button>
          </div>
        )}

        {confirmLinks.length > 0 && (
          <ul className="mt-2 space-y-1 text-[13px] text-muted">
            {confirmLinks.map((c) => (
              <li key={c.url} className="flex justify-between gap-3">
                <span className="truncate">{c.store_name} · {c.title}</span>
                <a href={c.url} target="_blank" rel="noopener noreferrer" className="text-accent whitespace-nowrap">
                  Open to confirm
                </a>
              </li>
            ))}
          </ul>
        )}
      </Card>

      {/* ── d. Price History Chart ── */}
      <Card id="price-history-card" className="p-5 sm:p-6 space-y-4">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div>
            <h2 className="text-[20px] font-semibold text-text">Price history</h2>
            <p className="text-[13px] text-muted mt-0.5">
              {product.recommendation?.price_history_note || "Tracked from store checks over time"}
            </p>
            <div className="flex flex-wrap items-center gap-4 text-[13px] text-muted mt-1">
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

        <div id="exchange-calculator">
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
        </div>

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
