/**
 * OneStop Background Service Worker (Manifest V3)
 *
 * - Stage 1 (auto on product page load): sends the open tab's DOM payload to `/analyze-client-payload`.
 * - Stage 2 ("Compare across stores" click): `/discover-stores`, then `/analyze-client-payload` again.
 */

const API_BASE = "http://localhost:8000/api/v1";
// ── Message Handlers ─────────────────────────

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (message.type === "ONESTOP_PAYLOAD") {
    handleStageOnePayload(message.payload, sender.tab?.id, message.requestUrl).then(sendResponse);
    return true;
  }
  if (message.type === "ONESTOP_COMPARE_CROSS_STORE") {
    handleStageTwoCompare(message.payload, sender.tab?.id, message.requestUrl).then(sendResponse);
    return true;
  }
  if (message.type === "ONESTOP_ANALYZE_TAB") {
    analyzeActiveTab().then(sendResponse);
    return true;
  }
});

// The same offer maths as the web app, so both show the same price for the same store and cards.
async function rankStores(analysis, payload) {
  const priced = (analysis?.ranked_store_choices || []).filter(
    (s) => s.in_stock !== false && s.listed_price > 0 && (!s.price_unconfirmed || s.price_source === "google")
  );
  if (!priced.length) return null;
  try {
    const w = await chrome.storage.local.get(["userCardIds", "isPrime"]);
    const resp = await fetch(`${API_BASE}/compare-offers`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        stores: priced.slice(0, 40).map((s) => ({
          store: s.retailer,
          url: /\/\/(www\.)?google\./.test(s.url || "") ? "" : s.url || "", // Google's own panel is no shop page
          sticker_price_inr: s.listed_price,
          raw_offer_texts: s.raw_bank_offers?.length ? s.raw_bank_offers : s.is_current_store ? payload.raw_bank_offers || [] : [],
        })),
        brand: payload.brand || null,
        category: payload.category || null,
        title: payload.title || null,
        user_card_ids: w.userCardIds || [],
        is_prime_member: w.isPrime ?? null,
      }),
      signal: AbortSignal.timeout(20000),
    });
    return resp.ok ? await resp.json() : null;
  } catch (_) {
    return null; // store prices still show
  }
}

// What buyers say on the shop pages that were read, the open page included. Costs no request to any store.
async function readReviews(analysis, payload) {
  const pages = (analysis?.ranked_store_choices || [])
    .filter((s) => s.is_current_store || ["exact_match", "lesser_known_store"].includes(s.store_bucket))
    .map((s) => ({ store: s.store_name, url: s.is_current_store ? payload.url : s.url || "" }))
    .filter((p) => /^https:/.test(p.url))
    .slice(0, 12);
  if (!pages.length) return null;
  try {
    const r = await fetch(`${API_BASE}/products/reviews`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title: payload.title, size: String(payload.variant_specs?.size || ""), pages }),
      signal: AbortSignal.timeout(20000),
    });
    return r.ok ? await r.json() : null;
  } catch (_) {
    return null;
  }
}

// Background check of each shop and marketplace seller with this product. A check that fails is left out.
async function checkVendors(analysis, payload) {
  const stores = (analysis?.ranked_store_choices || [])
    .filter((s) => ["exact_match", "lesser_known_store"].includes(s.store_bucket) && s.in_stock !== false && s.listed_price > 0)
    .slice(0, 8);
  const asks = new Map();
  for (const s of stores) {
    asks.set(`store:${s.store_name}`, { name: s.store_name, url: s.url || "", kind: "store" });
    if (s.seller_name && !/not stated|direct merchant|unknown/i.test(s.seller_name)) {
      asks.set(`seller:${s.seller_name}`, { name: s.seller_name, kind: "seller", market: s.retailer, ...(s.is_current_store && payload.seller_rating ? { stars: payload.seller_rating } : {}) });
    }
  }
  const reports = {};
  await Promise.all([...asks].map(async ([key, ask]) => {
    try {
      const r = await fetch(`${API_BASE}/vendors/check`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...ask, brand: payload.brand || "" }),
        signal: AbortSignal.timeout(25000),
      });
      if (r.ok) reports[key] = await r.json();
    } catch (_) {}
  }));
  return reports;
}

// Stage 1: Auto analysis (Zero extra store requests)
async function handleStageOnePayload(payload, tabId, requestUrl) {
  try {
    if (!payload || !payload.listed_price || payload.listed_price <= 0) {
      return { success: false, error: "No valid product price detected on this page." };
    }
    const storage = await chrome.storage.local.get(["userCardIds"]);
    const userCardIds = storage.userCardIds || [];

    const resp = await fetch(`${API_BASE}/analyze-client-payload`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        payload,
        competitor_quotes: [],
        user_card_ids: userCardIds,
      }),
      signal: AbortSignal.timeout(45000),
    });

    if (!resp.ok) {
      const errText = await resp.text().catch(() => "Unknown error");
      const result = { success: false, error: `Backend returned ${resp.status}: ${errText.substring(0, 200)}`, payload };
      if (tabId) chrome.tabs.sendMessage(tabId, { type: "ONESTOP_RESULT", data: result, requestUrl });
      return result;
    }

    const analysis = await resp.json();
    analysis.ranking = await rankStores(analysis, payload);
    const result = { success: true, analysis, payload, competitor_quotes: [] };
    if (tabId) {
      chrome.tabs.sendMessage(tabId, { type: "ONESTOP_RESULT", data: result, requestUrl });
      analysis.reviews = await readReviews(analysis, payload);
      if (analysis.reviews?.count) chrome.tabs.sendMessage(tabId, { type: "ONESTOP_RESULT", data: result, requestUrl });
    }
    return result;
  } catch (err) {
    const isTimeout = err.name === "TimeoutError" || err.name === "AbortError" || /timed out|abort/i.test(err.message || "");
    const errorMsg = isTimeout
      ? "OneStop took too long. Try again."
      : err.message || "Could not reach OneStop. Is the app running on this computer?";
    const result = { success: false, error: errorMsg, payload };
    if (tabId) chrome.tabs.sendMessage(tabId, { type: "ONESTOP_RESULT", data: result, requestUrl });
    return result;
  }
}

const BIG_STORES = ["amazon.in", "flipkart.com", "croma.com", "reliancedigital.in", "vijaysales.com", "tatacliq.com", "jiomart.com", "myntra.com", "ajio.com", "nykaa.com"];

// Stage 2: backend store discovery
async function handleStageTwoCompare(payload, tabId, requestUrl) {
  try {
    let discoveredQuotes = [];
    let confirmLinks = [];
    let missed = []; // big stores that could not be read, so the panel does not claim a best price
    // 1. Primary: Backend SearXNG + 3-Tier Scrapling + RapidFuzz discovery
    try {
      const discResp = await fetch(`${API_BASE}/discover-stores`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ payload, max_stores: 8 }),
        signal: AbortSignal.timeout(45000),
      });
      if (discResp.ok) {
        const discData = await discResp.json();
        discoveredQuotes = discData.quotes || [];
        confirmLinks = discData.confirm_links || [];
        missed = (discData.store_statuses || [])
          .filter((s) => ["BLOCKED", "TIMEOUT", "PARSE_ERROR"].includes(s.status) && BIG_STORES.includes(s.domain))
          .map((s) => s.store_name);
      }
    } catch (discErr) {
      console.warn("[OneStop] Backend discover-stores unavailable, unavailable:", discErr.message);
    }

    // Deduplicate by URL
    const seenUrls = new Set();
    const mergedQuotes = [];
    for (const q of discoveredQuotes) {
      const key = (q.url || q.retailer || "").toLowerCase();
      if (!key || seenUrls.has(key)) continue;
      seenUrls.add(key);
      mergedQuotes.push(q);
    }

    const storage = await chrome.storage.local.get(["userCardIds"]);
    const userCardIds = storage.userCardIds || [];
    const validQuotes = mergedQuotes.filter((q) => !q.paused && q.listed_price && q.listed_price > 0);

    const resp = await fetch(`${API_BASE}/analyze-client-payload`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        payload,
        competitor_quotes: validQuotes,
        user_card_ids: userCardIds,
      }),
      signal: AbortSignal.timeout(45000),
    });

    const updatedAnalysis = resp.ok ? await resp.json() : null;
    if (updatedAnalysis) updatedAnalysis.ranking = await rankStores(updatedAnalysis, payload);
    const result = { success: true, quotes: mergedQuotes, confirm_links: confirmLinks, missed, analysis: updatedAnalysis };
    if (tabId) chrome.tabs.sendMessage(tabId, { type: "ONESTOP_COMPETITOR_RESULTS", data: result, requestUrl });
    if (updatedAnalysis && tabId) {  // prices are on screen already; the shops' background follows
      [updatedAnalysis.vendors, updatedAnalysis.reviews] = await Promise.all([checkVendors(updatedAnalysis, payload), readReviews(updatedAnalysis, payload)]);
      chrome.tabs.sendMessage(tabId, { type: "ONESTOP_COMPETITOR_RESULTS", data: result, requestUrl });
    }
    return result;
  } catch (err) {
    const isTimeout = err.name === "TimeoutError" || err.name === "AbortError" || /timed out|abort/i.test(err.message || "");
    const errorMsg = isTimeout
      ? "OneStop took too long. Try again."
      : err.message || "Could not compare across stores";
    const result = { success: false, error: errorMsg, quotes: [] };
    if (tabId) chrome.tabs.sendMessage(tabId, { type: "ONESTOP_COMPETITOR_RESULTS", data: result, requestUrl });
    return result;
  }
}

// Popup universal trigger
async function analyzeActiveTab() {
  try {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (!tab?.id) return { success: false, error: "No active tab" };

    await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      files: ["dom_extractor.js"],
    });

    const results = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: () => (typeof window.OneStopExtractDOM === "function" ? window.OneStopExtractDOM() : null),
    });

    const payload = results && results[0] && results[0].result;
    if (!payload) return { success: false, error: "Could not extract product data from this page." };
    if (!payload.listed_price || payload.listed_price <= 0) {
      return { success: false, error: "No valid product price detected on this page." };
    }
    return handleStageOnePayload(payload, tab.id, tab.url);
  } catch (err) {
    return { success: false, error: err.message };
  }
}
