import {
  AnalysisResponse,
  CreditCard,
  ExchangeComparisonResponse,
  PriceHistoryResponse,
  ProductDetails,
  ProductOpinions,
  ProductStudy,
  RecentProduct,
  RedemptionPreference,
  StoreRankingResult,
  VaultItem,
  VendorReport,
} from "./types";

export const API_BASE = process.env.NEXT_PUBLIC_API_BASE || "http://localhost:8000/api/v1";

export async function startCompareAllStores(
  payload: Record<string, any>,
  pincode = "",
  userCardIds: string[] = [],
  fresh = false
): Promise<{ job_id: string; pincode: string | null }> {
  const res = await fetch(`${API_BASE}/compare-all-stores`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      payload,
      pincode: pincode || null,
      user_card_ids: userCardIds,
      fresh,
    }),
  });
  if (!res.ok) throw new Error("Failed to start store comparison stream");
  return res.json();
}

export async function compareOffers(params: {
  stores: Array<{
    store: string;
    url: string;
    sticker_price_inr: number;
    raw_offer_texts?: string[];
    seller_name?: string | null;
    delivery_estimate?: string | null;
  }>;
  brand?: string | null;
  category?: string | null;
  sku?: string | null;
  title?: string | null;
  user_card_ids: string[];
  redemption_pref: RedemptionPreference;
  inr_per_mile?: number | null;
  is_prime_member?: boolean | null;
  sort_by?: "effective" | "sticker";
  allow_live_fetch?: boolean;
}): Promise<StoreRankingResult> {
  const res = await fetch(`${API_BASE}/compare-offers`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(params),
  });
  if (!res.ok) throw new Error("Failed to compare universal offers");
  return res.json();
}

async function post<T>(path: string, body: object): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  if (!res.ok) throw new Error(`${path}: ${res.status}`);
  return res.json();
}

export const checkVendor = (v: { name: string; url?: string; kind: "store" | "seller"; brand?: string; market?: string; stars?: number }) => post<VendorReport>("/vendors/check", v);

export const fetchReviews = (title: string, size: string, pages: Array<{ store: string; url: string }>) => post<ProductStudy>("/products/reviews", { title, size, pages });

export const fetchOpinions = (title: string, brand: string) => post<ProductOpinions>("/products/opinions", { title, brand });

export async function fetchCards(): Promise<CreditCard[]> {
  try {
    const res = await fetch(`${API_BASE}/cards`, { cache: "no-store" });
    if (!res.ok) throw new Error("Failed to load cards");
    return res.json();
  } catch (err) {
    console.warn("Could not fetch cards:", err);
    return [];
  }
}

export async function fetchRecentProducts(limit = 12): Promise<RecentProduct[]> {
  try {
    const res = await fetch(`${API_BASE}/products/recent?limit=${limit}`, {
      cache: "no-store",
    });
    if (!res.ok) throw new Error("Failed to load recent products");
    return res.json();
  } catch (err) {
    console.warn("Could not fetch recent products:", err);
    return [];
  }
}

export async function fetchProductDetails(
  id: string,
  cardIds: string[] = [],
  liveTerms = false
): Promise<ProductDetails | null> {
  try {
    const params = new URLSearchParams();
    cardIds.forEach((cid) => params.append("card_ids", cid));
    if (liveTerms) params.set("live_terms", "true");
    const qs = params.toString();
    const res = await fetch(`${API_BASE}/products/${id}${qs ? `?${qs}` : ""}`, { cache: "no-store" });
    if (!res.ok) return null;
    return res.json();
  } catch (err) {
    console.warn(`Could not fetch product ${id}:`, err);
    return null;
  }
}

export async function fetchProductHistory(
  id: string,
  days = 90
): Promise<PriceHistoryResponse | null> {
  try {
    const res = await fetch(`${API_BASE}/products/${id}/history?days=${days}`, {
      cache: "no-store",
    });
    if (!res.ok) return null;
    return res.json();
  } catch (err) {
    console.warn(`Could not fetch history for ${id}:`, err);
    return null;
  }
}

export async function analyzeUrl(
  url: string,
  cardIds: string[] = []
): Promise<AnalysisResponse> {
  const queryParams = cardIds.map((id) => `card_ids=${encodeURIComponent(id)}`).join("&");
  const fullUrl = `${API_BASE}/analyze-url?url=${encodeURIComponent(url)}${
    queryParams ? `&${queryParams}` : ""
  }`;

  const res = await fetch(fullUrl, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
  });

  if (!res.ok) {
    const errorData = await res.json().catch(() => ({}));
    throw new Error(
      errorData.detail ||
        "Live fetch failed. The retailer may block server IPs. Please use the OneStop Chrome Extension."
    );
  }
  return res.json();
}

export async function compareExchange(
  newDevicePrice: number,
  marketplaceQuote: number,
  externalQuote: number
): Promise<ExchangeComparisonResponse> {
  const res = await fetch(
    `${API_BASE}/compare-exchange?new_device_price=${newDevicePrice}&marketplace_exchange_quote=${marketplaceQuote}&external_buyback_quote=${externalQuote}`,
    { method: "POST" }
  );
  if (!res.ok) throw new Error("Failed to compare exchange options");
  return res.json();
}

export async function uploadInvoice(
  file: File,
  userEmail: string
): Promise<VaultItem> {
  const formData = new FormData();
  formData.append("file", file);

  const res = await fetch(
    `${API_BASE}/vault/upload-invoice?user_email=${encodeURIComponent(userEmail)}`,
    {
      method: "POST",
      body: formData,
    }
  );

  if (!res.ok) {
    const errorData = await res.json().catch(() => ({}));
    throw new Error(errorData.detail || "Invoice upload failed");
  }
  return res.json();
}

export async function fetchVaultItems(userEmail: string): Promise<VaultItem[]> {
  try {
    const res = await fetch(
      `${API_BASE}/vault/items?user_email=${encodeURIComponent(userEmail)}`,
      { cache: "no-store" }
    );
    if (!res.ok) return [];
    return res.json();
  } catch (err) {
    console.warn("Could not fetch vault items:", err);
    return [];
  }
}
