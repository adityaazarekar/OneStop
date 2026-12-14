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
  if (message.type === "ONESTOP_SAVINGS") {
    fetchSavings(message.body).then(sendResponse);
    return true;
  }
  if (message.type === "ONESTOP_ANALYZE_TAB") {
    analyzeActiveTab().then(sendResponse);
    return true;
  }
});

// Savings from approved offer rules. The wallet holds bank and product names, never card numbers.
async function fetchSavings(body) {
  try {
    const resp = await fetch(`${API_BASE}/savings`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(15000),
    });
    const data = await resp.json().catch(() => ({}));
    if (resp.ok) return { success: true, result: data };
    return { success: false, error: typeof data.detail === "string" ? data.detail : `Backend returned ${resp.status}` };
  } catch (err) {
    return { success: false, error: "Savings unavailable: is the OneStop backend running?" };
  }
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
    const result = { success: true, analysis, payload, competitor_quotes: [] };
    if (tabId) chrome.tabs.sendMessage(tabId, { type: "ONESTOP_RESULT", data: result, requestUrl });
    return result;
  } catch (err) {
    const isTimeout = err.name === "TimeoutError" || err.name === "AbortError" || /timed out|abort/i.test(err.message || "");
    const errorMsg = isTimeout
      ? "Backend took too long—try again or check uvicorn logs."
      : err.message || "Network error — is OneStop backend running on localhost:8000?";
    const result = { success: false, error: errorMsg, payload };
    if (tabId) chrome.tabs.sendMessage(tabId, { type: "ONESTOP_RESULT", data: result, requestUrl });
    return result;
  }
}

// Stage 2: backend store discovery
async function handleStageTwoCompare(payload, tabId, requestUrl) {
  try {
    let discoveredQuotes = [];
    let confirmLinks = [];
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
    const result = { success: true, quotes: mergedQuotes, confirm_links: confirmLinks, analysis: updatedAnalysis };
    if (tabId) chrome.tabs.sendMessage(tabId, { type: "ONESTOP_COMPETITOR_RESULTS", data: result, requestUrl });
    return result;
  } catch (err) {
    const isTimeout = err.name === "TimeoutError" || err.name === "AbortError" || /timed out|abort/i.test(err.message || "");
    const errorMsg = isTimeout
      ? "Backend took too long—try again or check uvicorn logs."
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
