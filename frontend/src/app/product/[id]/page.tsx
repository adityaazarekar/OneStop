"use client";

import { use, useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { AlertCircle, ArrowUpRight, MapPin, Package } from "lucide-react";
import dynamic from "next/dynamic";
import { BrandMark } from "@/components/BrandMark";
import { useCardWallet } from "@/components/CardWalletProvider";
import { CompareProgress, ComparePhase, StoreProgress } from "@/components/CompareProgress";
import { deliveryMinutes, isAlsoSold, isExact, isTwin, OtherRow, PriceLink, storeName, StoreRow } from "@/components/StoreRow";
import { onGoogle, storeDestination } from "@/lib/storeDestination";
import { shortLabel } from "@/components/WaysToPay";
import { hasSeller, sellerKey, storeKey, useVendorReports, vendorRisk } from "@/components/VendorCheck";
import { BuyerReviews, VerdictCard } from "@/components/Verdict";
import { Accordion } from "@/components/ui/Accordion";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { Skeleton } from "@/components/ui/Skeleton";
import { Toggle } from "@/components/ui/Toggle";
import {
  API_BASE,
  compareExchange,
  compareOffers,
  fetchProductDetails,
  fetchOpinions,
  fetchProductHistory,
  fetchReviews,
  startCompareAllStores,
} from "@/lib/api";
import {
  ExchangeComparisonResponse,
  PriceHistoryResponse,
  ProductDetails,
  ProductOpinions,
  ProductStudy,
  QuickCommerceQuote,
  StoreOfferSummary,
  StoreRankingChoice,
  StoreRankingResult,
} from "@/lib/types";
import { formatINR, retailerLabel } from "@/lib/utils";

// The chart draws on a canvas and is far down the page
/** Stores that refuse servers. OneStop never contacts them: these are links for the shopper to open. */
const OFFERS_KEPT_MS = 3 * 86_400_000; // bank offers seen on a shop page are not shown after three days
const BIG_STORES = ["amazon.in", "flipkart.com", "croma.com", "reliancedigital.in", "vijaysales.com", "tatacliq.com", "jiomart.com", "myntra.com", "ajio.com", "nykaa.com"];
const QUICK_APPS = [
  ["Blinkit", "https://blinkit.com/s/?q="],
  ["Zepto", "https://www.zepto.com/search?query="],
  ["Instamart", "https://www.swiggy.com/instamart/search?query="],
  ["BigBasket", "https://www.bigbasket.com/ps/?q="],
];
const PriceChart = dynamic(() => import("@/components/PriceChart").then((m) => m.PriceChart), { ssr: false });

interface PageProps {
  params: Promise<{ id: string }>;
}

export default function ProductDecisionPage({ params }: PageProps) {
  const resolvedParams = use(params);
  const productId = resolvedParams.id;
  const {
    selectedIds,
    redemptionPref,
    inrPerMile,
    isPrimeMember,
    openWallet,
  } = useCardWallet();

  const [product, setProduct] = useState<ProductDetails | null>(null);
  const [history, setHistory] = useState<PriceHistoryResponse | null>(null);
  const [historyDays, setHistoryDays] = useState<number>(90);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(false);

  const [ranking, setRanking] = useState<StoreRankingResult | null>(null);
  const [sortBy, setSortBy] = useState<"price" | "speed">("price");

  const [pincode, setPincode] = useState<string>("");
  const [pinHydrated, setPinHydrated] = useState<boolean>(false);
  const pinOk = /^[1-9]\d{5}$/.test(pincode);
  const [storePhase, setStorePhase] = useState<ComparePhase>("idle");
  const [storeProgress, setStoreProgress] = useState<StoreProgress[]>([]);
  const [liveStores, setLiveStores] = useState<StoreRankingChoice[]>([]);
  const [confirmLinks, setConfirmLinks] = useState<{ store_name: string; url: string; title: string }[]>([]);
  const [elapsedMs, setElapsedMs] = useState(0);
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
      const prod = await fetchProductDetails(productId);
      setProduct(prod);
      if (prod && prod.listings.length > 0) {
        const lowest = Math.min(...prod.listings.map((l) => l.current_listed_price || 999999));
        setNewDevicePrice(lowest);
      }
    } catch {
      setLoadError(true);
    } finally {
      setLoading(false);
    }
  }, [productId]);

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  useEffect(() => {
    let cancelled = false;
    fetchProductHistory(productId, historyDays).then((h) => {
      if (!cancelled) setHistory(h);
    });
    return () => {
      cancelled = true;
    };
  }, [productId, historyDays]);

  const handleStreamAllStores = async (fresh = false) => {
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
    setStoreProgress([]);
    setConfirmLinks([]);
    setLiveStores([]);
    setQuickCommerceQuotes([]);

    const finish = (phase: ComparePhase) => {
      setElapsedMs(performance.now() - startedRef.current);
      setStorePhase(phase);
      if (phase !== "late") esRef.current?.close();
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
        selectedIds,
        fresh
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
        if (d.stage === "results_ready") finish("late");
        if (d.stage === "stores_found") {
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
          store_name: q.merchant || retailerLabel(q.retailer),
          title: q.title || "",
          url: q.url,
          listed_price: rawP,
          mrp: q.mrp ?? null,
          checkout_cash_price: cashP,
          best_user_card_net_price: cashP,
          effective_price: cashP,
          in_stock: q.in_stock !== false,
          stock_confirmed: q.stock_confirmed !== false,
          stock_note: q.stock_note || null,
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
          price_source: q.price_source || null,
          unit_price_label: q.unit_price_label || null,
          raw_bank_offers: q.raw_bank_offers || [],
          image_url: q.image_url || null,
          photo_match: (q.match_reasons || []).includes("photo_match"),
        };
        // One row per store: a better page of the same store replaces the first one found
        setLiveStores((prev) => [...prev.filter((s) => s.url !== row.url && s.retailer !== row.retailer), row]);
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

  // Compare across stores once both product AND saved/URL pincode are hydrated
  useEffect(() => {
    if (!product || !pinHydrated || autoRanRef.current === productId) return;
    autoRanRef.current = productId;
    handleStreamAllStores(true);
  }, [product, productId, pinHydrated]);

  // Back/forward cache restores the mounted page without rerunning the initial search.
  useEffect(() => {
    const onShow = (event: PageTransitionEvent) => {
      if (event.persisted && product && pinHydrated) handleStreamAllStores(true);
    };
    window.addEventListener("pageshow", onShow);
    return () => window.removeEventListener("pageshow", onShow);
  }, [product, pinHydrated, pincode, selectedIds]);

  // Re-check when the delivery pincode changes
  useEffect(() => {
    if (!pinOk || lastPinRef.current === null || pincode === lastPinRef.current) return;
    const t = setTimeout(() => handleStreamAllStores(), 700);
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

  // The opened page first, then live results. A live check of the opened store itself is fresher, so it replaces that row.
  const allStores = useMemo<StoreRankingChoice[]>(() => {
    if (!product) return [];
    const base: StoreRankingChoice[] = product.ranked_store_choices?.length
      ? [...product.ranked_store_choices]
      : product.listings.map((l, idx) => ({
          retailer: l.retailer,
          store_name: retailerLabel(l.retailer),
          url: l.listing_url,
          listed_price: l.current_listed_price || l.listed_price,
          effective_price: l.current_listed_price || l.listed_price,
          in_stock: l.in_stock,
          is_current_store: idx === 0,
          seller_name: l.seller_name || "",
          peace_of_mind_score: l.trust_score ?? null,
          return_terms: "",
          warranty_terms: "",
          overall_score: 0,
          rank_badge: "",
          is_overall_winner: false,
          // Only the page the user opened is this product for certain
          store_bucket: idx === 0 && (l.match_confidence ?? 0) >= 1 ? "exact_match" : "unverified",
        }));
    const live = liveStores.map((q) => ({ ...q, store_name: (!onGoogle(q.url) && storeProgress.find((p) => !p.quick && p.domain.includes(".") && q.url.includes(p.domain))?.label) || q.store_name }));
    // A price far below what several shops ask for the same item was misread (a phone at ₹249): never call it the best
    const asked = live.filter((q) => isExact(q) && q.listed_price > 0).map((q) => q.listed_price).sort((a, b) => a - b);
    const usual = asked.length >= 2 ? asked[Math.floor(asked.length / 2)] : 0;
    base.forEach((b, i) => {
      if (usual && b.listed_price > 0 && b.listed_price < usual * 0.4) base[i] = { ...b, price_unconfirmed: true, store_bucket: "unverified", variant_diff_badges: ["Price not confirmed on this page"] };
    });
    const same = (a: StoreRankingChoice, b: StoreRankingChoice) => a.url === b.url || a.retailer === b.retailer || storeName(a) === storeName(b);
    // Today's result replaces a saved one. The page the user opened gives way only to a confirmed exact match.
    return [
      ...base.filter((b) => !live.some((q) => same(q, b) && (isExact(q) || !b.is_current_store))),
      ...live.filter((q) => isExact(q) || !base.some((b) => b.is_current_store && same(q, b))),
    ];
  }, [product, liveStores, storeProgress]);

  const compared = storePhase === "done" || storePhase === "late";
  const vendors = useVendorReports(
    useMemo(() => (compared ? allStores.filter((s) => s.in_stock !== false && s.listed_price > 0)
      .sort((a, b) => Number(isExact(b)) - Number(isExact(a)) || Number(isAlsoSold(b)) - Number(isAlsoSold(a)) || a.listed_price - b.listed_price) : []), [allStores, compared]),
    product?.brand || ""
  );
  const [opinions, setOpinions] = useState<ProductOpinions | null>(null);
  const grocery = !!product?.variant_specs?.volume || !!product?.variant_specs?.is_quick_commerce;
  useEffect(() => {
    if (!product?.model_name || !compared || grocery) return;
    let gone = false;
    fetchOpinions(product.model_name, product.brand || "").then((o) => !gone && setOpinions(o), () => {});
    return () => { gone = true; };
  }, [product?.model_name, product?.brand, compared, grocery]);

  // Reviews come from the pages of shops with this very product; a near model has its own
  const [study, setStudy] = useState<ProductStudy | null>(null);
  const reviewPages = JSON.stringify(
    allStores.filter((s) => (isExact(s) || isAlsoSold(s)) && !onGoogle(s.url) && /^https:/.test(s.url || "")).slice(0, 20).map((s) => ({ store: storeName(s), url: s.url }))
  );
  useEffect(() => {
    if (!product?.model_name || !compared || reviewPages === "[]") return;
    let gone = false;
    fetchReviews(product.model_name, String(product.variant_specs?.size || ""), JSON.parse(reviewPages)).then((r) => !gone && setStudy(r), () => {});
    return () => { gone = true; };
  }, [product?.model_name, product?.variant_specs?.size, compared, reviewPages]);

  const pageOffers = product?.variant_specs?.raw_bank_offers;
  const pageOffersStore = product?.variant_specs?.page_offers_store;
  const offersByStore = (product?.variant_specs?.offers_by_store || {}) as Record<string, { at: string; texts: string[] }>;
  const seenOffers = (store: string) => {
    const kept = offersByStore[store];
    if (kept) return Date.now() - new Date(kept.at).getTime() < OFFERS_KEPT_MS ? kept.texts : [];
    return store === pageOffersStore && Array.isArray(pageOffers) ? pageOffers.map(String) : [];
  };
  const offerInputs = JSON.stringify(
    allStores
      .filter((s) => s.in_stock !== false && s.listed_price > 0 && (!s.price_unconfirmed || s.price_source === "google"))
      .sort((a, b) => Number(isExact(b)) - Number(isExact(a)) || Number(isAlsoSold(b)) - Number(isAlsoSold(a)))
      .slice(0, 40)
      .map((s) => ({
        store: s.retailer,
        url: onGoogle(s.url) ? "" : s.url || "", // Google's own panel is no shop page to read offers from
        sticker_price_inr: s.listed_price,
        raw_offer_texts: s.raw_bank_offers?.length ? s.raw_bank_offers : seenOffers(s.retailer),
      }))
  );

  // Work out every way to pay at each store on the page
  useEffect(() => {
    if (!product || offerInputs === "[]") return;
    let cancelled = false;
    // Stores arrive one by one: wait a moment so several share one request
    const t = setTimeout(() => {
      compareOffers({
        stores: JSON.parse(offerInputs),
        brand: product.brand || null,
        category: product.category || null,
        sku: product.mpn_or_ean || null,
        title: product.model_name || null,
        user_card_ids: selectedIds,
        redemption_pref: redemptionPref,
        inr_per_mile: inrPerMile,
        is_prime_member: isPrimeMember,
      })
        .then((res) => {
          if (!cancelled) setRanking(res);
        })
        .catch(() => {
          // The store prices still show without offers
        });
    }, 400);
    return () => {
      cancelled = true;
      clearTimeout(t);
    };
  }, [product, offerInputs, selectedIds, redemptionPref, inrPerMile, isPrimeMember]);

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
        <Skeleton className="h-36 w-full rounded-[24px]" />
        <Skeleton className="h-64 w-full rounded-[24px]" />
        <Skeleton className="h-64 w-full rounded-[24px]" />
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
              ? "OneStop is not answering. Try again in a moment."
              : "We have no record of it. Paste its link on the home page."}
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

  const bought = (l: { current_listed_price?: number; listed_price?: number }) => l.current_listed_price || l.listed_price || 0;
  const opened = [...(product.listings || [])]
    .filter((l) => bought(l) > 0)
    .sort((a, b) => Number((b.match_confidence ?? 0) >= 1) - Number((a.match_confidence ?? 0) >= 1) || bought(a) - bought(b))[0];
  const openedStore = opened ? retailerLabel(opened.retailer) : "the store";
  const readTime = opened?.last_checked_at ? new Date(opened.last_checked_at.replace(" ", "T")) : null;
  const readAt = readTime?.toLocaleString("en-IN", { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
  const isOld = !!readTime && Date.now() - readTime.getTime() > 6 * 3600_000;
  const specs = product.variant_specs || {};
  const food = specs.consumable;
  const gb = (v: unknown) => (Number(v) >= 1024 && Number(v) % 1024 === 0 ? `${Number(v) / 1024} TB` : `${v} GB`);
  const specChips = [
    !food && specs.color,
    food?.flavour && `Flavour · ${food.flavour}`,
    food?.contents && `Combo · ${food.contents}`,
    food?.pack,
    food?.count && (food.count === 1 || !food.pack) && `Pack of ${food.count}`,
    food?.unresolved?.includes("flavour") && "Flavour unconfirmed",
    food?.unresolved?.some((key: string) => key !== "flavour") && "Pack details unconfirmed",
    specs.ram_gb && `${gb(specs.ram_gb)} RAM`,
    specs.storage_gb && `${gb(specs.storage_gb)} storage`,
    !food && specs.size && !/\d\s*[GT]B/i.test(String(specs.size)) && `Size ${specs.size}`,
  ].filter(Boolean) as string[];
  const imageUrl = specs.image_url || liveStores.find((s) => isExact(s) && s.image_url?.startsWith("https://"))?.image_url;

  const summaries = new Map<string, StoreOfferSummary>();
  (ranking?.ranked_stores || []).forEach((u) => summaries.set(u.url || u.store, u));
  const offersOf = (s: StoreRankingChoice) => {
    const u = summaries.get(onGoogle(s.url) ? s.retailer : s.url || s.retailer);
    // A summary worked out for an older price of this store is not reused
    return u && Math.abs(u.sticker_price_inr - s.listed_price) < 1 ? u : undefined;
  };
  const finalOf = (s: StoreRankingChoice) => offersOf(s)?.ways_to_pay.best.final ?? s.listed_price;

  const exact = allStores.filter((s) => isExact(s) && s.in_stock !== false);
  const sortedExact = [...exact].sort(
    // The cheapest shop wins only among shops that nothing serious speaks against
    (a, b) => Number(b.stock_confirmed !== false) - Number(a.stock_confirmed !== false) || vendorRisk(a, vendors) - vendorRisk(b, vendors) || finalOf(a) - finalOf(b)
  );
  const unavailable = allStores.filter((s) => isExact(s) && s.in_stock === false);
  const others = allStores.filter((s) => !isExact(s));
  const doubts = (s: StoreRankingChoice) => (s.variant_diff_badges || []).length + (s.is_grey_import ? 5 : 0);
  const listed = others.filter(isAlsoSold).sort((a, b) => (a.listed_price || Infinity) - (b.listed_price || Infinity));
  const twins = others.filter(isTwin).sort((a, b) => Number(a.in_stock === false) - Number(b.in_stock === false) || a.listed_price - b.listed_price);
  const near = others
    .filter((s) => !s.is_long_tail && !isAlsoSold(s) && !isTwin(s) && s.listed_price > 0)
    .sort((a, b) => Number(a.in_stock === false) - Number(b.in_stock === false) || doubts(a) - doubts(b) || a.listed_price - b.listed_price);
  const unverified = others.filter((s) => s.is_long_tail && !isAlsoSold(s) && !isTwin(s));
  const failed = storeProgress.filter((s) => ["blocked", "timeout", "no_price"].includes(s.status));
  // A big store we could not read may well be cheaper: name it, and do not call the pick the best price
  const missed = storePhase === "done" || storePhase === "error"
    ? failed.filter((s) => BIG_STORES.includes(s.domain) && s.terminal_status !== "NOT_DELIVERABLE_TO_PINCODE" && !allStores.some((x) => isExact(x) && (x.url || "").includes(s.domain))) : [];
  const missedText = missed.map((s) => s.label).join(", ").replace(/, ([^,]*)$/, " and $1");

  const pick = sortedExact[0];
  const destination = (s: StoreRankingChoice) => storeDestination(s.url, storeName(s), s.title, vendors[storeKey(s)]?.domain);
  const pickLink = pick && destination(pick);
  const best = pick && offersOf(pick)?.ways_to_pay.best;
  const betterWith = pick && offersOf(pick)?.ways_to_pay.better_with;
  const pickName = pick && storeName(pick);
  const runnerUp = sortedExact.slice(1).find((s) => s.stock_confirmed !== false);
  const lead = pick && runnerUp ? finalOf(runnerUp) - finalOf(pick) : 0;
  const searching = storePhase === "running";

  // The one thing to know about the pick. A warning goes before a reason to buy.
  const seller = pick && vendorRisk(pick, vendors) === 1 ? vendors[sellerKey(pick)] : undefined;
  const cheaper = pick && sortedExact.find((s) => finalOf(s) < finalOf(pick) && vendorRisk(s, vendors) > vendorRisk(pick, vendors));
  const elsewhere = pick && [...listed, ...near.filter((s) => s.store_bucket === "unverified" && s.in_stock !== false && !s.is_grey_import && !s.title_spec_conflict && (s.variant_diff_badges || []).every((b) => /not (stated|confirmed)/i.test(b)))].filter((s) => s.listed_price > 0 && vendorRisk(s, vendors) === 0 && finalOf(s) < finalOf(pick)).sort((a, b) => finalOf(a) - finalOf(b))[0];
  const pickSeller = pick && hasSeller(pick) ? vendors[sellerKey(pick)] : undefined;
  const alternative = pick && vendorRisk(pick, vendors) > 0
    ? sortedExact.filter((s) => s !== pick && vendorRisk(s, vendors) === 0 && vendors[storeKey(s)]).sort((a, b) => finalOf(a) - finalOf(b))[0] : undefined;
  const extra = pick && alternative ? finalOf(alternative) - finalOf(pick) : 0;
  const note = !pick ? ""
    : seller ? `Check the seller first: ${seller.bad[0] || seller.headline}`
    : vendorRisk(pick, vendors) >= 2 ? `${vendors[storeKey(pick)].headline}: read about this shop before you pay`
    : cheaper ? `${formatINR(finalOf(pick) - finalOf(cheaper))} less at ${storeName(cheaper)}, a shop to check first`
    : pick.stock_confirmed === false ? "Check stock before you pay"
    : elsewhere ? `${elsewhere.price_source === "google" ? "About " : ""}${formatINR(finalOf(pick) - finalOf(elsewhere))} less at ${storeName(elsewhere)}, if it has yours`
    : pick.is_current_store && isOld ? `Price read ${readAt}`
    : pinOk && !pick.pincode_confirmed ? `Check delivery to ${pincode}`
    : lead > 0 && runnerUp ? `${formatINR(lead)} less than ${storeName(runnerUp)}${best?.saving ? ", with offers" : ""}`
    : !searching && failed.length > 0 ? `${failed.length} ${failed.length === 1 ? "store" : "stores"} could not be checked`
    : "";

  const inStock = sortedExact.filter((s) => s.stock_confirmed !== false);
  const cheapest = Math.min(...inStock.map((s) => s.listed_price));
  const tied = inStock.filter((s) => s.listed_price === cheapest).length > 1;
  const fastest = Math.min(...inStock.map(deliveryMinutes));
  const badgesOf = (s: StoreRankingChoice) =>
    inStock.length < 2 || !inStock.includes(s) ? [] : ([
      s.listed_price === cheapest && !tied && "Cheapest",
      s === pick && (tied || s.listed_price > cheapest) && lead > 0 && "Best deal",
      deliveryMinutes(s) === fastest && fastest < Infinity && inStock.some((x) => deliveryMinutes(x) > fastest) && "Fastest",
    ].filter(Boolean) as string[]);
  const shownStores = sortBy === "speed" ? [...sortedExact].sort((a, b) => deliveryMinutes(a) - deliveryMinutes(b)) : sortedExact;
  const minutes = quickCommerceQuotes.filter((q) => !allStores.some((s) => storeName(s).toLowerCase() === q.app_name.toLowerCase()));

  // Delivery apps we have no page for, when this is something they sell
  const found = new Set([openedStore, ...allStores.map(storeName)].map((n) => n.toLowerCase()));
  const apps = storePhase === "done" && (specs.volume || listed.length) ? QUICK_APPS.filter(([name]) => !found.has(name.toLowerCase())) : [];

  const chartPoints = (history?.observations || []).map((pt) => ({
    date: new Date(pt.observed_at),
    price: pt.listed_price,
    store: retailerLabel(pt.retailer),
  }));
  const lowest = chartPoints.reduce((m, p) => Math.min(m, p.price), Infinity);
  const timing = product.buy_wait && ["BUY_NOW", "WAIT", "OVERPRICED"].includes(product.buy_wait.verdict) ? product.buy_wait : null;

  return (
    <div className="space-y-8 sm:space-y-10">
      <header className="rise flex items-center gap-4 sm:gap-6">
        <div className={`flex h-24 w-24 shrink-0 items-center justify-center overflow-hidden rounded-[24px] shadow-card ring-1 ring-border/70 sm:h-32 sm:w-32 ${imageUrl ? "bg-white" : "bg-surface"}`}>
          {imageUrl ? <img src={imageUrl} alt="" className="h-full w-full object-contain p-3" /> : <Package strokeWidth={1.25} className="h-8 w-8 text-muted" />}
        </div>
        <div className="min-w-0 flex-1">
          <h1 title={product.model_name} className="line-clamp-2 text-[20px] font-semibold leading-tight tracking-[-0.02em] sm:text-[28px]">{product.model_name}</h1>
          <div className="mt-3 flex flex-wrap items-center gap-1.5 text-[13px]">
            {specChips.map((c) => <span key={c} className="rounded-full bg-surface-2 px-2.5 py-1 font-medium">{c}</span>)}
            <label className="inline-flex items-center gap-1 rounded-full bg-surface pl-2.5 shadow-card ring-1 ring-border/70 focus-within:ring-2 focus-within:ring-text">
              <MapPin strokeWidth={1.75} className="h-3.5 w-3.5 text-muted" />
              <input
                type="text"
                inputMode="numeric"
                maxLength={6}
                aria-label={pinOk ? "Delivery pincode" : "Set your pincode"}
                value={pincode}
                onChange={(e) => setPincode(e.target.value.replace(/\D/g, ""))}
                placeholder="Set your pincode"
                className={`${pincode ? "money w-[72px]" : "w-[132px]"} min-h-[36px] bg-transparent text-[14px] font-medium outline-none placeholder:text-muted`}
              />
            </label>
          </div>
        </div>
      </header>

      <section aria-live="polite" className="ember rise rounded-[32px] p-6 sm:p-9" style={{ "--i": 1 } as React.CSSProperties}>
        {pick && pickName ? (
          <div className="flex flex-col gap-7 sm:flex-row sm:items-end sm:justify-between">
            <div className="min-w-0">
              <p className="flex items-center gap-2.5 text-[15px] font-medium text-white/85">
                <BrandMark key={pick.url} name={pickName} url={pick.url} size="sm" /> {searching || storePhase === "late" ? "Best so far" : missed.length || storePhase === "error" ? "Lowest price we found" : "Best price"} on {pickName}
              </p>
              <p key={pick.listed_price} className="money rise mt-3 text-[46px] font-semibold leading-none tracking-[-0.04em] sm:text-[64px]">{formatINR(pick.listed_price)}</p>
              {best && best.saving > 0 && (
                <p className="rise mt-4 inline-flex max-w-full items-center rounded-full bg-white px-3.5 py-1.5 text-[14px] font-semibold text-[#111]">
                  <span className="money shrink-0 text-[#0A7A45]">{formatINR(best.saving)} {best.back_later >= best.saving ? "back" : "off"}</span>
                  <span className="truncate">&nbsp;with {best.kind === "gift_card" ? `a ${best.site} gift card` : shortLabel(best.label)}</span>
                </p>
              )}
              {note && <p className="mt-3 text-[14px] text-white/80">{note}</p>}
              {missedText && (
                <p className="mt-2 text-[14px] text-white/80">
                  We could not check {missedText}.{" "}
                  <button type="button" onClick={() => handleStreamAllStores(true)} className="min-h-[36px] font-semibold text-white underline underline-offset-4">Check again</button>
                </p>
              )}
            </div>
            <div className="flex shrink-0 flex-col items-stretch gap-2 sm:items-end">
              {pickLink?.href ? <a href={pickLink.href} target="_blank" rel="noreferrer" className="press inline-flex min-h-[54px] items-center justify-center gap-1.5 rounded-full bg-white px-7 text-[16px] font-semibold text-[#111]">
                {pickLink.label ? `${pickLink.label} · ${pickName}` : `Continue to ${pickName}`} <ArrowUpRight className="h-4 w-4" />
              </a> : <span>Store link unavailable</span>}
              {betterWith && (
                <button type="button" onClick={openWallet} className="min-h-[36px] text-[13px] font-medium text-white/85 hover:text-white">
                  Have {shortLabel(betterWith.label)}? <span className="money">{formatINR(betterWith.saving)}</span> {betterWith.back_later >= betterWith.saving ? "back" : "off"}
                </button>
              )}
            </div>
          </div>
        ) : (
          <div className="flex min-h-[132px] flex-col justify-end">
            <h2 className="text-[30px] font-semibold leading-[1.1] tracking-[-0.03em] sm:text-[40px]">
              {searching || storePhase === "idle" ? "Finding your best price" : unavailable.length > 0 ? "Out of stock everywhere" : "No exact match yet"}
            </h2>
            {!searching && storePhase !== "idle" && listed.length + twins.length + near.length > 0 && <p className="mt-2 text-[15px] text-white/80">{listed.length ? "Stores that list it are below." : "Close matches are below."}</p>}
          </div>
        )}
      </section>

      {(searching || storePhase === "late") && (
        <div role="status" className="flex min-h-[80px] items-center justify-center">
          <span className="relative isolate flex h-16 w-52 items-center justify-center rounded-full p-[2px] text-xl font-semibold tracking-tight text-white"
            >
            <span aria-hidden="true" className="search-ring absolute inset-0 -z-10 rounded-full" />
            <span className="flex h-full w-full items-center justify-center rounded-full bg-[#09080f]">
              Searching
            </span>
          </span>
        </div>
      )}

      {pick && compared && (
        <VerdictCard product={study} seller={pickSeller} shop={vendors[storeKey(pick)]} shopName={storeName(pick)}
          safer={alternative && destination(alternative).href ? { name: storeName(alternative), more: extra > 0 ? `${formatINR(extra)} more` : "at no extra cost", url: destination(alternative).href! } : null} />
      )}

      <section className="space-y-3">
        <div className="flex min-h-[44px] flex-wrap items-center justify-between gap-2">
          <h2 className="text-[22px] font-semibold tracking-[-0.02em]">
            {sortedExact.length > 0 ? `${sortedExact.length} ${sortedExact.length === 1 ? "store" : "stores"}` : "Stores"}
          </h2>
          {sortedExact.length > 1 && (
            <Toggle ariaLabel="Sort stores" value={sortBy} onChange={setSortBy} options={[{ value: "price", label: "Cheapest" }, { value: "speed", label: "Fastest" }]} />
          )}
        </div>
        <CompareProgress phase={storePhase} stores={storeProgress} elapsedMs={elapsedMs} onRetry={() => handleStreamAllStores(true)} />
        {sortedExact.length + unavailable.length > 0 && (
          <Card className="overflow-hidden">
            {[...shownStores, ...unavailable].map((s, i) => (
              <StoreRow key={s.url || s.retailer} store={s} offers={offersOf(s)} badges={badgesOf(s)} isPick={s === pick} pincode={pinOk ? pincode : ""} i={i} vendors={vendors} />
            ))}
          </Card>
        )}
        {confirmLinks.length > 0 && (
          <p className="px-1 text-[13px] text-muted">
            Open to check:{" "}
            {confirmLinks.map((c, i) => (
              <span key={c.url}>
                {i > 0 && ", "}
                <a href={storeDestination(c.url, c.store_name, c.title).href} target="_blank" rel="noreferrer" className="font-semibold text-text hover:underline">{c.store_name}</a>
              </span>
            ))}
          </p>
        )}
      </section>

      {listed.length > 0 && (
        <section className="space-y-3">
          <div>
            <h2 className="text-[22px] font-semibold tracking-[-0.02em]">Also sold here</h2>
            <p className="text-[14px] text-muted">Every other shop we found for it. Prices marked ~ are from Google.</p>
          </div>
          <Card className="overflow-hidden">{listed.filter((s) => s.listed_price > 0).map((s) => <OtherRow key={s.url || s.retailer} store={s} vendors={vendors} offers={offersOf(s)} />)}</Card>
          {listed.some((s) => !s.listed_price) && (
            <p className="px-1 text-[13px] text-muted">
              Price shown only in the shop:{" "}
              {listed.filter((s) => !s.listed_price).map((s, i) => (
                <span key={s.url}>{i > 0 && ", "}<a href={destination(s).href} target="_blank" rel="noreferrer" className="font-semibold text-text hover:underline">{storeName(s)}</a></span>
              ))}
            </p>
          )}
        </section>
      )}

      {apps.length > 0 && <p className="px-1 text-[13px] leading-relaxed text-muted">
        Look yourself on{" "}
        {apps.map(([name, search], i) => (
          <span key={name}>
            {i > 0 && ", "}
            <a href={search + encodeURIComponent(product.model_name.split(/[(,|]/)[0].trim())} target="_blank" rel="noreferrer" className="font-semibold text-text hover:underline">{name}</a>
          </span>
        ))}
      </p>}

      {minutes.length > 0 && (
        <section className="space-y-3">
          <h2 className="text-[22px] font-semibold tracking-[-0.02em]">In minutes</h2>
          <Card className="overflow-hidden">
            {minutes.map((q) => (
              <div key={q.platform} className="flex items-center gap-3.5 border-t border-border px-4 py-3.5 first:border-t-0 sm:px-5">
                <BrandMark name={q.app_name} url={q.url} size="lg" />
                <div className="min-w-0 flex-1">
                  <p className="text-[16px] font-semibold tracking-[-0.01em]">{q.app_name}</p>
                  <p className="truncate text-[13px] text-muted">{[q.pack_size, q.unit_price_label, q.eta_minutes_label].filter(Boolean).join(", ")}</p>
                </div>
                <PriceLink url={storeDestination(q.url, q.app_name, product.model_name).href} name={q.app_name} price={q.selling_price} />
              </div>
            ))}
          </Card>
        </section>
      )}

      {twins.length > 0 && (
        <section className="space-y-3">
          <div>
            <h2 className="text-[22px] font-semibold tracking-[-0.02em]">Closest model</h2>
            <p className="text-[14px] text-muted">Only the end of the model number differs. Compare the specifications first.</p>
          </div>
          <Card className="overflow-hidden">{twins.map((s) => <OtherRow key={s.url || s.retailer} store={s} vendors={vendors} offers={offersOf(s)} />)}</Card>
        </section>
      )}

      {near.length > 0 && (
        <section className="space-y-3">
          <h2 className="text-[22px] font-semibold tracking-[-0.02em]">Check before you buy</h2>
          <Card className="overflow-hidden">{near.map((s) => <OtherRow key={s.url || s.retailer} store={s} vendors={vendors} offers={offersOf(s)} />)}</Card>
        </section>
      )}
      {unverified.length > 0 && (
        <details>
          <summary className="inline-flex min-h-[36px] cursor-pointer items-center text-[14px] font-semibold text-muted hover:text-text">
            {unverified.length} smaller {unverified.length === 1 ? "shop" : "shops"}, not verified
          </summary>
          <Card className="mt-2 overflow-hidden">{unverified.map((s) => <OtherRow key={s.url || s.retailer} store={s} vendors={vendors} offers={offersOf(s)} />)}</Card>
        </details>
      )}

      <BuyerReviews study={study} forum={opinions} />

      {new Set(chartPoints.map((p) => p.date.toDateString())).size > 1 && (
        <section className="space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h2 className="text-[22px] font-semibold tracking-[-0.02em]">{timing ? { BUY_NOW: "Good time to buy", WAIT: "Better to wait", OVERPRICED: "Priced high today" }[timing.verdict as "BUY_NOW"] : "Price history"}</h2>
              <p className="text-[14px] text-muted">Lowest seen: <span className="money font-semibold text-text">{formatINR(lowest)}</span></p>
            </div>
            <Toggle ariaLabel="Price history range" value={historyDays} onChange={setHistoryDays} options={[{ value: 30, label: "1 mo" }, { value: 90, label: "3 mo" }, { value: 3650, label: "All" }]} />
          </div>
          <Card className="overflow-hidden"><PriceChart key={historyDays} points={chartPoints} /></Card>
        </section>
      )}

      <div className="space-y-2.5">
        <Accordion title="Exchanging an old device" summary="Store offer or sell it yourself?">
          <div className="space-y-4">
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              {([
                ["New device price (₹)", newDevicePrice, setNewDevicePrice],
                ["Store exchange offer (₹)", marketplaceQuote, setMarketplaceQuote],
                ["Offer from a buyback site (₹)", externalQuote, setExternalQuote],
              ] as const).map(([label, value, set]) => (
                <label key={label} className="text-[13px] text-text">
                  {label}
                  <input type="number" min="0" value={value || ""} onChange={(e) => set(Number(e.target.value))} className="money mt-1 min-h-[44px] w-full rounded-[10px] border border-border bg-surface px-3 text-[15px] text-text" />
                </label>
              ))}
            </div>
            <Button variant="outline" onClick={handleExchangeCompare} disabled={exchangeLoading || !marketplaceQuote || !externalQuote}>
              {exchangeLoading ? "Working it out…" : "Compare"}
            </Button>
            {exchangeResult && <p className="max-w-[65ch] text-[14px] leading-relaxed text-text">{exchangeResult.reasoning}</p>}
          </div>
        </Accordion>
      </div>
    </div>
  );
}
