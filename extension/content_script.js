/**
 * OneStop Content Script (Manifest V3 — Universal All-Rounder)
 *
 * 1. Zero-network `isProductPage()` heuristic: activates ONLY on genuine e-commerce
 *    product pages across any store (Amazon, Flipkart, Myntra, Ajio, Nykaa, Croma,
 *    Reliance Digital, Vijay Sales, Tata CLiQ, JioMart, Shopify/WooCommerce D2C),
 *    never on Google, YouTube, Gmail, Reddit, news, or search/category pages.
 * 2. SPA Route Watcher (`pushState`/`replaceState`/`popstate` + debounced MutationObserver)
 *    with up to 2.5s hydration wait and stale-response cancellation.
 * 3. Unclipped closed Shadow DOM Drawer with strict Payable Today vs. Post-Purchase
 *    Points transparency, All-Stores comparison ("Compare All Stores"), Seller Forensics,
 *    AI Executive Summary, and XSS-safe HTML escaping.
 */
(function () {
  "use strict";

  if (window.__OneStopContentLoaded) return;
  window.__OneStopContentLoaded = true;

  // On our own web app: share one card list and pincode between the app and the extension. The newer card list wins.
  if (["localhost:3000", "127.0.0.1:3000"].includes(window.location.host)) {
    const read = (key, empty) => {
      try {
        return JSON.parse(localStorage.getItem(key)) ?? empty;
      } catch (_) {
        return empty;
      }
    };
    const share = () => {
      const pin = localStorage.getItem("onestop_pincode");
      chrome.storage.local.set({
        userCardIds: read("onestop_user_card_ids", []),
        userCardIdsAt: read("onestop_cards_at", 0),
        isPrime: read("onestop_is_prime", null),
        ...(/^[1-9]\d{5}$/.test(pin || "") ? { onestop_pincode: pin } : {}),
      });
    };
    chrome.storage.local.get(["userCardIds", "userCardIdsAt"], (res) => {
      const neverPicked = localStorage.getItem("onestop_user_card_ids") === null && res.userCardIds?.length;
      if (neverPicked || (res.userCardIdsAt || 0) > read("onestop_cards_at", 0)) {
        localStorage.setItem("onestop_user_card_ids", JSON.stringify(res.userCardIds || []));
        localStorage.setItem("onestop_cards_at", String(res.userCardIdsAt || Date.now()));
        window.dispatchEvent(new Event("onestop:cards"));
      }
      share();
    });
    document.addEventListener("visibilitychange", share);
    window.addEventListener("pagehide", share);
    return;
  }

  const BLACKLISTED_HOSTS = [
    "google.com", "google.co.in", "youtube.com", "youtu.be", "mail.google.com",
    "docs.google.com", "drive.google.com", "calendar.google.com", "meet.google.com",
    "reddit.com", "twitter.com", "x.com", "facebook.com", "instagram.com",
    "linkedin.com", "whatsapp.com", "web.whatsapp.com", "telegram.org",
    "wikipedia.org", "github.com", "gitlab.com", "stackoverflow.com",
    "ndtv.com", "timesofindia.indiatimes.com", "hindustantimes.com",
    "indianexpress.com", "bbc.com", "cnn.com", "netflix.com", "hotstar.com",
    "primevideo.com", "spotify.com", "chatgpt.com", "claude.ai", "gemini.google.com",
  ];

  const NON_PRODUCT_PATHS = [
    "/cart", "/checkout", "/orders", "/my-orders", "/account", "/myaccount",
    "/login", "/signin", "/signup", "/register", "/search", "/s?", "/s/",
    "/all-categories", "/wishlist", "/bag", "/smart-wagon", "/help", "/support",
  ];

  const RETAILER_LABELS = {
    amazon_in: "Amazon.in",
    flipkart: "Flipkart",
    croma: "Croma",
    reliance_digital: "Reliance Digital",
    vijaysales: "Vijay Sales",
    tatacliq: "Tata CLiQ",
    jiomart: "JioMart",
    myntra: "Myntra",
    ajio: "Ajio",
    nykaa: "Nykaa",
    meesho: "Meesho",
    snapdeal: "Snapdeal",
    pepperfry: "Pepperfry",
    lenskart: "Lenskart",
    boat: "boAt Official",
    lg_official: "LG India Official",
    samsung_official: "Samsung India Official",
    apple_official: "Apple Store India",
    sony_official: "Sony India Official",
    nike_official: "Nike India Official",
    adidas_official: "Adidas India Official",
  };

  // ── Safe Escaping & Formatting ───────────

  function esc(val) {
    return String(val == null ? "" : val)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function safeHref(url) {
    if (!url || typeof url !== "string") return "";
    const trimmed = url.trim();
    return /^https?:\/\//i.test(trimmed) ? esc(trimmed) : "";
  }

  function fmt(n) {
    if (n == null || isNaN(Number(n))) return "N/A";
    return "₹" + Number(n).toLocaleString("en-IN", { maximumFractionDigits: 0 });
  }

  function retailerLabel(r) {
    const words = (r || "Store").replace(/_(com|in|net|store)$/i, "").replace(/_/g, " ");
    return RETAILER_LABELS[r] || words.replace(/\b\w/g, (c) => c.toUpperCase());
  }

  // ── Zero-Network Product Page Detector ───

  function hasJsonLdProduct() {
    const scripts = document.querySelectorAll('script[type="application/ld+json"]');
    for (let i = 0; i < scripts.length; i++) {
      const txt = scripts[i].textContent || "";
      if (/"@type"\s*:\s*(?:"Product"|\[[^\]]*"Product")/i.test(txt)) {
        return true;
      }
    }
    return false;
  }

  function isProductPage() {
    const host = (window.location.hostname || "").toLowerCase();
    const port = window.location.port || "";
    const pathAndQuery = (window.location.pathname + window.location.search).toLowerCase();

    // Never activate on OneStop's own dashboard or non-shopping hosts
    if ((host === "localhost" || host === "127.0.0.1") && (port === "3000" || port === "8000" || port === "8080")) {
      return false;
    }
    if (BLACKLISTED_HOSTS.some((b) => host === b || host.endsWith("." + b))) {
      return false;
    }
    if (NON_PRODUCT_PATHS.some((p) => pathAndQuery.includes(p))) {
      return false;
    }
    // Root homepage without product slug
    if (window.location.pathname === "/" || window.location.pathname === "") {
      return false;
    }

    // Signal 1: JSON-LD @type: Product
    if (hasJsonLdProduct()) return true;

    // Signal 2: OpenGraph / product price meta
    const ogType = (document.querySelector('meta[property="og:type"]')?.getAttribute("content") || "").toLowerCase();
    if (ogType === "product" || ogType === "og:product" || document.querySelector('meta[property="product:price:amount"]')) {
      return true;
    }

    // Signal 3: Visible Buy Now / Add to Cart / Add to Bag button + visible ₹/Rs price
    const btns = document.querySelectorAll("button, input[type='submit'], a[role='button']");
    let hasBuyButton = false;
    for (let i = 0; i < Math.min(btns.length, 120); i++) {
      const t = (btns[i].textContent || btns[i].value || "").trim();
      if (/^(add\s+to\s+(cart|bag)|buy\s+now|shop\s+now)$/i.test(t) || /add\s+to\s+(cart|bag)|buy\s+now/i.test(t)) {
        if (t.length < 36) {
          hasBuyButton = true;
          break;
        }
      }
    }
    const bodyHead = (document.body?.innerText || "").substring(0, 8000);
    const hasPrice = /(?:₹|Rs\.?|INR)\s*[\d,]{2,}/i.test(bodyHead);
    if (hasBuyButton && hasPrice) return true;

    // Signal 4: Known product URL patterns combined with a price
    if (/\/(?:dp|gp\/product|p|product|products|pd|item)\/|\/\d{5,12}\/buy/i.test(window.location.pathname) && hasPrice) {
      return true;
    }

    return false;
  }

  // ── Shadow DOM Host (lazy-shown only on product pages) ──

  let currentPayload = null;
  let currentAnalysis = null;
  let competitorQuotes = null;
  let confirmLinks = [];
  let missedStores = [];
  let isComparing = false;
  let streamProgressMsg = "";
  let userPincode = "";
  let activeUrl = "";
  let activeRequestId = 0;
  let host = null;
  let shadow = null;
  let pill = null;
  let drawer = null;

  try {
    if (typeof chrome !== "undefined" && chrome.storage && chrome.storage.local) {
      chrome.storage.local.get(["onestop_pincode"], (res) => {
        if (res && res.onestop_pincode && /^\d{6}$/.test(String(res.onestop_pincode))) {
          userPincode = String(res.onestop_pincode);
        }
      });
    }
  } catch (_) {}

  const pincodeNote = () => window.OneStopPincode.note(userPincode, currentPayload?.page_pincode);

  // Updates in place: redrawing on the input's change event would swallow a click on Compare
  function showPincode() {
    const note = shadow.getElementById("osPincodeNote");
    if (note) note.textContent = pincodeNote();
    const link = shadow.querySelector(".os-dashboard-link");
    if (link) link.href = link.href.split("#")[0] + (userPincode ? `#pincode=${userPincode}` : "");
  }

  function ensureWidget() {
    if (host) return;

    host = document.createElement("div");
    host.id = "onestop-root";
    host.style.cssText =
      "all:initial;position:fixed;bottom:20px;right:20px;z-index:2147483647;pointer-events:none;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;display:none;";
    document.body.appendChild(host);

    shadow = host.attachShadow({ mode: "closed" });

    const style = document.createElement("style");
    style.textContent = `
      :host {
        --bg: #F5F5F7;
        --surface: #FFFFFF;
        --surface-2: #F0F0F3;
        --border: #E6E6EA;
        --text: #1D1D1F;
        --muted: #66666C;
        --accent: #1D1D1F;
        --accent-hover: #3A3A3E;
        --accent-subtle: #ECECEF;
        --accent-fg: #FFFFFF;
        --save: #0A7A45;
        --mark: #E4F5EB;
        --mark-fg: #0A6B3D;
        --warn: #8F5200;
        --danger: #C0281F;
        --danger-subtle: #FDECEA;
        --ease: cubic-bezier(0.22, 1, 0.36, 1);
        all: initial;
        font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "Segoe UI Variable", "Segoe UI", sans-serif;
        color: var(--text);
      }
      @media (prefers-color-scheme: dark) {
        :host {
          --bg: #0B0B0C;
          --surface: #161618;
          --surface-2: #1F1F22;
          --border: #29292D;
          --text: #F5F5F7;
          --muted: #A1A1A8;
          --accent: #F5F5F7;
          --accent-hover: #FFFFFF;
          --accent-subtle: #242428;
          --accent-fg: #111113;
          --save: #4ADE93;
          --mark: #12301F;
          --mark-fg: #6EE7A8;
          --warn: #F0B65A;
          --danger: #FF8A80;
          --danger-subtle: #371A19;
        }
      }
      * { box-sizing: border-box; margin: 0; padding: 0; }
      :focus-visible { outline: 2px solid var(--text); outline-offset: 2px; }

      .os-wrapper { display: flex; flex-direction: column-reverse; align-items: flex-end; gap: 12px; max-height: calc(100vh - 32px); pointer-events: none; }
      .os-pill {
        pointer-events: auto; flex-shrink: 0; min-height: 48px; padding: 0 20px; border: 0; border-radius: 999px;
        background: #121214; color: #FFFFFF; font: inherit; font-size: 15px; font-weight: 600; letter-spacing: -0.01em; white-space: nowrap;
        font-variant-numeric: tabular-nums; cursor: pointer; box-shadow: 0 10px 32px rgba(0, 0, 0, 0.24); transition: transform 350ms var(--ease);
      }
      .os-pill:hover { transform: translateY(-2px); }
      .os-pill:active { transform: scale(0.97); }
      .os-pill.os-loading .os-pill-text { animation: os-pulse 1.4s ease-in-out infinite alternate; }
      @keyframes os-pulse { to { opacity: 0.55; } }

      .os-drawer {
        pointer-events: auto; display: none; flex-direction: column; width: 400px; max-width: calc(100vw - 24px); max-height: calc(100vh - 96px);
        background: var(--bg); color: var(--text); border-radius: 28px; box-shadow: 0 24px 80px rgba(0, 0, 0, 0.26); font-size: 14px; overflow: hidden;
      }
      .os-drawer.os-open { display: flex; animation: os-rise 450ms var(--ease); }
      @keyframes os-rise { from { opacity: 0; transform: translateY(16px) scale(0.98); filter: blur(6px); } }

      .os-header { display: flex; justify-content: space-between; align-items: center; padding: 14px 12px 10px 20px; font-size: 16px; letter-spacing: -0.02em; flex-shrink: 0; }
      .os-close { width: 36px; height: 36px; border: 0; border-radius: 50%; background: var(--surface-2); color: var(--muted); font-size: 18px; line-height: 1; cursor: pointer; }
      .os-close:hover { color: var(--text); }
      .os-body { flex: 1 1 auto; min-height: 0; overflow-y: auto; overflow-x: hidden; padding: 0 12px 12px; line-height: 1.4; overflow-wrap: anywhere; }

      .os-hero { position: relative; isolation: isolate; overflow: hidden; padding: 20px; border-radius: 22px; background: #121214; color: #FFFFFF; }
      .os-hero::before {
        content: ""; position: absolute; z-index: -1; inset: -40%; filter: blur(26px);
        background: radial-gradient(38% 44% at 72% 26%, rgba(255, 112, 60, 0.8), transparent 70%), radial-gradient(34% 40% at 90% 60%, rgba(226, 88, 150, 0.55), transparent 70%);
      }
      .os-hero p { font-size: 14px; color: rgba(255, 255, 255, 0.86); }
      .os-hero h2 { margin: 6px 0 0; font-size: 26px; font-weight: 600; letter-spacing: -0.03em; line-height: 1.1; }
      .os-price { margin-top: 6px; font-size: 40px; font-weight: 600; letter-spacing: -0.04em; line-height: 1; font-variant-numeric: tabular-nums; }
      .os-off { display: inline-block; margin-top: 12px; padding: 6px 12px; border-radius: 999px; background: #FFFFFF; color: #111111; font-size: 13px; font-weight: 600; }
      .os-off b { color: #0A7A45; }
      .os-hero .os-tip { margin-top: 10px; font-size: 13px; }
      .os-btn {
        display: flex; align-items: center; justify-content: center; width: 100%; min-height: 48px; margin-top: 16px; padding: 0 16px; border: 0; border-radius: 999px;
        background: #FFFFFF; color: #111111; font: inherit; font-size: 15px; font-weight: 600; text-decoration: none; cursor: pointer; transition: transform 350ms var(--ease);
      }
      .os-btn:hover { transform: translateY(-1px); }
      .os-btn:active { transform: scale(0.98); }
      .os-btn:disabled { opacity: 0.7; cursor: default; transform: none; }
      .os-quiet { min-height: 40px; margin-top: 10px; background: var(--surface-2); color: var(--text); font-size: 14px; }

      .os-row { display: flex; justify-content: space-between; align-items: center; gap: 12px; padding: 18px 8px 10px; }
      h3 { font-size: 17px; font-weight: 600; letter-spacing: -0.02em; }
      .os-pin { display: flex; align-items: center; gap: 6px; font-size: 13px; color: var(--muted); }
      .os-pin input { width: 74px; min-height: 36px; padding: 0 12px; border: 1px solid var(--border); border-radius: 999px; background: var(--surface); color: var(--text); font: inherit; font-variant-numeric: tabular-nums; }
      .os-note { padding: 0 8px 10px; font-size: 13px; color: var(--muted); }
      .os-note:empty { display: none; }

      .os-list { overflow: hidden; border-radius: 22px; background: var(--surface); box-shadow: 0 0 0 1px var(--border); }
      .os-store + .os-store { border-top: 1px solid var(--border); }
      .os-top { display: flex; align-items: center; gap: 12px; padding: 14px; }
      .os-name { flex: 1; min-width: 0; }
      .os-name b { font-size: 15px; font-weight: 600; letter-spacing: -0.01em; }
      small { display: block; margin-top: 1px; font-size: 13px; color: var(--muted); }
      small.os-bad { color: var(--danger); }
      small.os-warn { color: var(--warn); }
      .os-vendor > summary { min-height: 30px; padding: 4px 0; cursor: pointer; }
      .os-vendor ul { margin: 0 0 6px; padding-left: 18px; }
      .os-mark { margin-left: 4px; padding: 2px 8px; border-radius: 999px; background: var(--mark); color: var(--mark-fg); font-size: 11px; font-weight: 600; white-space: nowrap; }
      .os-go { flex-shrink: 0; min-height: 40px; display: inline-flex; align-items: center; padding: 0 14px; border-radius: 999px; background: var(--surface-2); color: var(--text); font-size: 15px; font-weight: 600; font-variant-numeric: tabular-nums; text-decoration: none; white-space: nowrap; }
      .os-go.os-pick { background: var(--accent); color: var(--accent-fg); }
      .os-go.os-dim { color: var(--muted); }

      summary { list-style: none; cursor: pointer; }
      summary::-webkit-details-marker { display: none; }
      summary::after { content: ""; display: inline-block; width: 6px; height: 6px; margin: 0 4px 3px 8px; border: solid currentColor; border-width: 0 1.5px 1.5px 0; transform: rotate(45deg); transition: transform 300ms var(--ease); }
      details[open] > summary::after { transform: translateY(3px) rotate(225deg); }
      .os-save > summary { padding: 0 14px 14px; color: var(--save); font-size: 14px; font-weight: 600; }
      .os-offers { padding: 4px 12px 12px; background: var(--bg); }
      .os-offers h4 { padding: 12px 4px 6px; font-size: 13px; font-weight: 600; }
      .os-way { border-radius: 16px; background: var(--surface); box-shadow: 0 0 0 1px var(--border); }
      .os-way + .os-way, .os-all { margin-top: 8px; }
      .os-all > summary { min-height: 36px; padding: 8px 12px; color: var(--muted); font-size: 13px; font-weight: 600; cursor: pointer; }
      .os-way > summary { display: flex; align-items: center; min-height: 58px; padding: 10px 12px; }
      .os-way > summary > span { flex: 1; min-width: 0; }
      .os-way.os-best { background: var(--mark); box-shadow: 0 0 0 2px var(--save); }
      .os-best .os-tag { color: var(--save); font-weight: 600; }
      .os-way b { color: var(--save); font-size: 15px; font-weight: 600; font-variant-numeric: tabular-nums; }
      .os-way b.os-plain { color: var(--text); }
      .os-tag { flex: none !important; max-width: 45%; font-size: 12px; color: var(--muted); text-align: right; }
      .os-more { padding: 0 12px 12px; font-size: 13px; color: var(--muted); }
      .os-more ol { padding-left: 18px; color: var(--text); }
      .os-more p { margin-top: 6px; }
      .os-link { display: inline-block; margin: 8px 14px 0 0; color: var(--text); font-weight: 600; }

      .os-dashboard-link { flex-shrink: 0; padding: 14px; border-top: 1px solid var(--border); color: var(--text); font-size: 14px; font-weight: 600; text-align: center; text-decoration: none; }
      .os-dashboard-link:hover { background: var(--surface-2); }
      @media (prefers-reduced-motion: reduce) { * , *::after { transition: none !important; animation: none !important; } }
    `;
    shadow.appendChild(style);

    const wrapper = document.createElement("div");
    wrapper.className = "os-wrapper";
    wrapper.innerHTML = `
      <button type="button" class="os-pill os-loading" id="osPill">
        <span class="os-pill-text">OneStop is checking…</span>
      </button>
      <div class="os-drawer" id="osDrawer"></div>
    `;
    shadow.appendChild(wrapper);

    pill = shadow.getElementById("osPill");
    drawer = shadow.getElementById("osDrawer");

    pill.addEventListener("click", () => {
      drawer.classList.toggle("os-open");
    });
  }

  function hideWidget() {
    if (host) host.style.display = "none";
    if (drawer) drawer.classList.remove("os-open");
  }

  function showWidgetLoading() {
    ensureWidget();
    host.style.display = "block";
    pill.classList.add("os-loading");
    pill.querySelector(".os-pill-text").textContent = "OneStop is checking…";
  }

  // ── What we found, in the order a shopper asks ──

  const storeOf = (s) => RETAILER_LABELS[s.retailer] || s.store_name || retailerLabel(s.retailer);
  // Same rule as the web app's StoreRow.isExact
  const isExact = (s) =>
    (s.store_bucket === "exact_match" || s.store_bucket === "lesser_known_store") &&
    !s.is_grey_import && !s.title_spec_conflict && !s.price_unconfirmed && s.listed_price > 0;
  const terms = (url, text) =>
    safeHref(url) ? `<a href="${safeHref(url)}" target="_blank" rel="noopener noreferrer" class="os-link">${text}</a>` : "";

  // Same sections and wording as the web app's WaysToPay
  const onCard = (type) => (w) => w.kind === "card" && w.card_types.includes(type);
  const SECTIONS = [
    ["Gift card", (w) => w.kind === "gift_card"],
    ["Credit card", (w) => onCard("credit_card")(w) || (w.kind === "card" && !w.card_types.length)],
    ["Debit card", onCard("debit_card")],
    ["UPI and wallets", (w) => w.kind === "upi" || w.kind === "wallet"],
    ["Net banking", (w) => w.kind === "net_banking"],
    ["Coupon", (w) => w.kind === "coupon"],
  ];
  const saves = (w) => w.saving <= 0 && w.points ? w.points : `${fmt(w.saving)} ${w.back_later > 0 && w.back_later >= w.saving ? "back" : "off"}`;
  const payName = (w) => (w.kind === "gift_card" ? `${w.percent_off}% gift card, ${w.site}` : w.label.replace(/\s*\(exact list[^)]*\)/i, ""));

  function wayHtml(w, top, storeUrl, storeName) {
    const gift = w.kind === "gift_card";
    const tag = w.in_store ? "In store only" : w === top ? "Lowest price" : w.saving <= 0 ? `Worth about ${fmt(w.points_value)}` : w.back_later >= w.saving ? "Paid later" : w.back_later > 0 ? `${fmt(w.back_later)} later` : "";
    return `
      <details class="os-way${w === top ? " os-best" : ""}">
        <summary><span><b>${saves(w)}</b><small>${esc(payName(w))}</small></span><span class="os-tag">${tag}</span></summary>
        <div class="os-more">
          <ol>${w.steps.map((s) => `<li>${esc(s)}</li>`).join("")}</ol>
          ${w.conditions.length ? `<p>${w.conditions.map(esc).join(". ")}.</p>` : ""}
          ${gift ? terms(w.terms_url, `Buy on ${esc(w.site)}`) : terms(storeUrl, `Go to ${esc(storeName)}`)}
          ${terms(w.card_url, "Official card terms")}
          ${gift || (w.terms_url || "").split("?")[0] === (storeUrl || "").split("?")[0] ? "" : terms(w.terms_url, "Offer terms")}
        </div>
      </details>`;
  }

  function offersHtml(offers, open) {
    const w = offers?.ways_to_pay;
    const ways = (w?.ways || []).filter((x) => x.saving > 0 || x.points)
      .sort((a, b) => Number(a.in_store) - Number(b.in_store) || a.final - b.final || Number(b.usable) - Number(a.usable) || b.points_value - a.points_value);
    const top = ways.find((x) => !x.in_store && x.saving > 0);
    if (!ways.length && !w?.emi.length) return "";
    const most = Math.max(0, ...ways.filter((x) => !x.in_store).map((x) => x.saving));
    const groups = SECTIONS.map(([title, has]) => [title, ways.filter(has)]).filter(([, list]) => list.length)
      .sort((a, b) => ways.indexOf(a[1][0]) - ways.indexOf(b[1][0]));
    const emi = w.emi.slice(0, 3).map((e) => `
      <div class="os-way"><div class="os-top"><span class="os-name"><b class="os-plain">${e.monthly ? `${fmt(e.monthly)} a month` : `${fmt(e.discount)} off`}</b><small>${esc(e.label)}${e.months ? `, ${e.months} months` : ""}</small></span></div></div>`).join("");
    const rows = (list) => list.map((x) => wayHtml(x, top, offers.url, offers.store_display)).join("");
    return `
      <details class="os-save" ${open ? "open" : ""}>
        <summary>${most > 0 ? `Save up to ${fmt(most)} with offers` : "EMI plans"}</summary>
        <div class="os-offers">
          ${groups.map(([title, list]) => `<h4>${title}</h4>${rows(list.slice(0, 3))}${list.length > 3 ? `<details class="os-all"><summary>${list.length - 3} more</summary>${rows(list.slice(3))}</details>` : ""}`).join("")}
          ${emi ? `<h4>EMI</h4>${emi}` : ""}
        </div>
      </details>`;
  }

  // Short wording for a difference, as in the web app's StoreRow.shortDifference
  const shortDifference = (badge) =>
    badge
      .replace(/^(.+?) not confirmed(?: on this page)?(?: \(.*\))?$/i, (_, what) => `Check ${what.toLowerCase().replace(/\bram\b/, "RAM")}`)
      .replace(/^(.+?): (.+?) \(you picked (.+)\)$/i, "$1 $2, not $3")
      .replace(/^(.+?): (.+?) \(not stated on your page\)$/i, "$1 $2")
      .replace(/^Different model:.*/i, "Different model")
      .replace(/^Imported version.*/i, "Imported version")
      .replace(/^The store does not say if it is new$/i, "Check if new")
      .replace(/^Price seen in search results only$/i, "Price from Google");

  // Same rule as the web app's VendorCheck.vendorRisk
  const vendorOf = (kind, name) => currentAnalysis?.vendors?.[`${kind}:${name}`];
  function vendorRisk(s) {
    const shop = vendorOf("store", s.store_name)?.verdict;
    return shop === "careful" ? 3 : shop === "unknown" ? 2 : vendorOf("seller", s.seller_name)?.verdict === "careful" ? 1 : 0;
  }
  function vendorHtml(r, label) {
    if (!r) return "";
    const tone = r.verdict === "careful" ? "os-bad" : r.verdict === "mixed" ? "os-warn" : "";
    const says = r.voices.filter((v) => v.kind === "complaint").concat(r.voices.filter((v) => v.kind === "praise")).slice(0, 4);
    return `
      <details class="os-vendor">
        <summary><small class="${tone}">${esc(label)}: ${esc(r.headline)}${r.score == null ? "" : `, ${r.score} of 100`}</small></summary>
        <div class="os-more">
          <ul>${[...r.bad, ...r.good].map((t) => `<li>${esc(t)}</li>`).join("")}</ul>
          ${says.map((v) => `<p>“${esc(v.quote)}” ${terms(v.url, esc(v.site))}</p>`).join("")}
        </div>
      </details>`;
  }

  // Same wording as the web app's Verdict.BuyerReviews
  function reviewsHtml(r) {
    if (!r || !r.count) return "";
    const point = (p, sign) => `<p>${sign} <b>${esc(p.topic)}</b>${p.count > 1 ? ` in ${p.count} reviews` : ""}: “${esc(p.quote)}”</p>`;
    return `
      <div class="os-store">
        <div class="os-top"><span class="os-name"><b>What buyers say</b>
          <small>${r.stars} of 5 from ${Number(r.count).toLocaleString("en-IN")} ratings${r.score == null ? "" : `. ${esc(r.label)}, ${r.score} of 100`}</small></span></div>
        <details class="os-vendor"><summary><small>${r.read ? `${r.read} reviews read word for word` : "Ratings by shop"}</small></summary>
          <div class="os-more">
            ${[...r.doubts, ...r.notes].length ? `<ul>${[...r.doubts, ...r.notes].map((t) => `<li>${esc(t)}</li>`).join("")}</ul>` : ""}
            ${r.good.slice(0, 3).map((p) => point(p, "+")).join("")}
            ${[...r.bad, ...r.seller_trouble].slice(0, 5).map((p) => point(p, "−")).join("")}
            ${r.stores.length > 1 ? `<p>${r.stores.map((s) => `${esc(s.store)} ${s.stars}`).join(", ")}</p>` : ""}
          </div>
        </details>
      </div>`;
  }

  function storeHtml(s, offers, isPick, open) {
    const gone = s.in_stock === false;
    const exact = isExact(s);
    const about = s.price_source === "google"; // a store we do not open: the price Google lists
    const priced = s.listed_price > 0 && (about || !s.price_unconfirmed);
    const stock = gone ? s.stock_note || "Out of stock" : s.stock_confirmed === false ? "Check stock" : s.is_current_store ? "This page" : "In stock";
    const samePhoto = (s.match_reasons || []).includes("photo_match");
    const differs = (s.variant_diff_badges || []).filter((b) => !/^open the store/i.test(b)).slice(0, 2).map(shortDifference).join(", ") || (samePhoto ? "Same photo, price from Google" : "Check version");
    const price = priced ? `${about ? "~" : ""}${fmt(s.listed_price)}` : "See price";
    const look = `os-go${isPick ? " os-pick" : gone || !exact ? " os-dim" : ""}`;
    return `
      <div class="os-store">
        <div class="os-top">
          <span class="os-name"><b>${esc(storeOf(s))}</b>${isPick ? ` <span class="os-mark">Best price</span>` : ""}
            <small class="${gone ? "os-bad" : exact && s.stock_confirmed !== false ? "" : "os-warn"}">${esc(exact ? stock : differs)}</small></span>
          ${s.is_current_store || !safeHref(s.url) ? `<span class="${look}">${price}</span>` : `<a class="${look}" href="${safeHref(s.url)}" target="_blank" rel="noopener noreferrer">${price}</a>`}
        </div>
        ${vendorHtml(vendorOf("store", s.store_name), "Shop")}
        ${vendorHtml(vendorOf("seller", s.seller_name), `Seller ${s.seller_name}`)}
        ${gone || !priced ? "" : offersHtml(offers && { ...offers, url: offers.url || s.url }, open)}
      </div>`;
  }

  function renderResult(data) {
    ensureWidget();
    host.style.display = "block";
    pill.classList.remove("os-loading");
    const pillText = pill.querySelector(".os-pill-text");
    const header = `<div class="os-header"><b>OneStop</b><button class="os-close" id="osClose" aria-label="Close">×</button></div>`;
    const onClose = () => shadow.getElementById("osClose")?.addEventListener("click", () => drawer.classList.remove("os-open"));

    if (!data || !data.success || !data.analysis) {
      pillText.textContent = "Couldn't check";
      drawer.innerHTML = `${header}
        <div class="os-body"><section class="os-hero">
          <h2>Couldn't check this one</h2>
          <p class="os-tip">${esc(data?.error || "Make sure the OneStop app is running on this computer.")}</p>
          <button class="os-btn" id="osBtnRetry">Try again</button>
        </section></div>`;
      onClose();
      shadow.getElementById("osBtnRetry")?.addEventListener("click", () => runExtractionForCurrentPage(true));
      return;
    }

    const a = data.analysis;
    const ranking = a.ranking?.ranked_stores || [];
    const keyOf = (s) => (/\/\/(www\.)?google\./.test(s.url || "") ? s.retailer : s.url || s.retailer);
    const offersOf = (s) => ranking.find((r) => (r.url || r.store) === keyOf(s) && Math.abs(r.sticker_price_inr - s.listed_price) < 1);
    const finalOf = (s) => offersOf(s)?.ways_to_pay.best.final ?? s.listed_price;
    const stores = a.ranked_store_choices || [];
    const here = stores.find((s) => s.is_current_store);
    const hereName = retailerLabel(currentPayload?.retailer);
    const pagePrice = currentPayload?.listed_price || a.listed_price;
    const exact = stores
      .filter((s) => isExact(s) && s.in_stock !== false)
      .sort((x, y) => Number(y.stock_confirmed !== false) - Number(x.stock_confirmed !== false) || vendorRisk(x) - vendorRisk(y) || finalOf(x) - finalOf(y));
    const pick = exact[0];
    const compared = competitorQuotes !== null;
    const elsewhere = compared && pick && !pick.is_current_store;
    const lead = elsewhere && here && here.in_stock !== false ? finalOf(here) - finalOf(pick) : 0;
    const shown = elsewhere || compared ? pick : here;
    const best = shown && shown.in_stock !== false ? offersOf(shown)?.ways_to_pay.best : null;
    const label = elsewhere ? `${missedStores.length ? "Lowest price we found" : "Best price"} on ${storeOf(pick)}` : compared && pick ? (missedStores.length ? "Lowest price we found, right here" : "Best price, right here") : hereName;
    const seller = shown && vendorRisk(shown) === 1 ? vendorOf("seller", shown.seller_name) : null;
    const tip = seller ? `Check the seller first: ${seller.bad[0] || seller.headline}` : elsewhere && pick.stock_confirmed === false ? "Check stock before you pay" : lead > 0 ? `${fmt(lead)} less than here${best?.saving > 0 ? ", with offers" : ""}` : "";
    pillText.textContent = lead > 0 ? `Save ${fmt(lead)} at ${storeOf(pick)}` : compared && pick?.is_current_store && !missedStores.length ? "Best price here" : best?.saving > 0 ? `${saves(best)} here` : "Compare prices";

    const others = stores.filter((s) => !exact.includes(s)).sort((x, y) => Number(isExact(y)) - Number(isExact(x)) || (x.variant_diff_badges || []).length - (y.variant_diff_badges || []).length);
    const dashUrl = a.canonical_product_id
      ? `http://localhost:3000/product/${encodeURIComponent(a.canonical_product_id)}${userPincode ? `#pincode=${userPincode}` : ""}`
      : "";
    const plainRow = (name, note, price, url) => `
      <div class="os-store"><div class="os-top"><span class="os-name"><b>${esc(name)}</b><small>${esc(note)}</small></span>
        <a class="os-go" href="${safeHref(url)}" target="_blank" rel="noopener noreferrer">${price}</a></div></div>`;

    drawer.innerHTML = `${header}
      <div class="os-body">
        <section class="os-hero">
          ${here?.in_stock === false && !elsewhere
            ? `<p>${esc(hereName)}</p><h2>Out of stock${compared ? " everywhere" : " here"}</h2>`
            : `<p>${esc(label)}</p><div class="os-price">${fmt(shown?.listed_price || pagePrice)}</div>`}
          ${best?.saving > 0 ? `<span class="os-off"><b>${saves(best)}</b> with ${esc(payName(best))}</span>` : ""}
          ${tip ? `<p class="os-tip">${esc(tip)}</p>` : ""}
          ${compared && missedStores.length ? `<p class="os-tip">${esc(`We could not check ${missedStores.join(", ")}`)}</p>` : ""}
          ${elsewhere && safeHref(pick.url) ? `<a class="os-btn" href="${safeHref(pick.url)}" target="_blank" rel="noopener noreferrer">Continue to ${esc(storeOf(pick))}</a>` : ""}
          ${compared ? "" : `<button class="os-btn" id="osBtnCompare" ${isComparing ? "disabled" : ""}>${isComparing ? "Checking stores" : "Check other stores"}</button>`}
          ${streamProgressMsg ? `<p class="os-tip" role="status">${esc(streamProgressMsg)}</p>` : ""}
        </section>
        <div class="os-row"><h3>Stores</h3>
          <label class="os-pin">${userPincode ? "Pincode" : "Set your pincode"} <input id="osPincodeInput" type="text" inputmode="numeric" maxlength="6" value="${esc(userPincode)}" /></label></div>
        <p id="osPincodeNote" class="os-note">${esc(pincodeNote())}</p>
        <div class="os-list">
          ${reviewsHtml(a.reviews)}
          ${exact.map((s) => storeHtml(s, offersOf(s), compared && s === pick, !compared && s.is_current_store)).join("")}
          ${others.slice(0, 10).map((s) => storeHtml(s, offersOf(s), false, false)).join("")}
          ${(a.quick_commerce_quotes || []).map((q) => plainRow(q.app_name, q.eta_minutes_label || "", fmt(q.selling_price), q.url)).join("")}
          ${confirmLinks.map((c) => plainRow(c.store_name, "Open to check", "See price", c.url)).join("")}
        </div>
        ${compared ? `<button class="os-btn os-quiet" id="osBtnCompare" ${isComparing ? "disabled" : ""}>${isComparing ? "Checking" : "Check again"}</button>` : ""}
      </div>
      ${dashUrl ? `<a href="${dashUrl}" target="_blank" rel="noopener noreferrer" class="os-dashboard-link">See all offers in OneStop</a>` : ""}`;

    onClose();
    const pinInput = shadow.getElementById("osPincodeInput");
    if (pinInput) {
      pinInput.addEventListener("change", (ev) => {
        const val = String(ev.target.value || "").replace(/\D/g, "");
        if (val && !window.OneStopPincode.valid(val)) {
          shadow.getElementById("osPincodeNote").textContent = "Enter a 6 digit pincode";
          return;
        }
        userPincode = val;
        try {
          if (val) chrome.storage.local.set({ onestop_pincode: val });
          else chrome.storage.local.remove("onestop_pincode");
        } catch (_) {}
        showPincode();
      });
    }
    shadow.getElementById("osBtnCompare")?.addEventListener("click", () => {
      if (!currentPayload || isComparing) return;
      const pinVal = shadow.getElementById("osPincodeInput")?.value?.replace(/\D/g, "") || userPincode;
      if (window.OneStopPincode.valid(pinVal)) userPincode = pinVal;
      currentPayload.pincode = userPincode || null;
      isComparing = true;
      streamProgressMsg = userPincode
        ? "About 15 seconds"
        : "Set your pincode to include quick delivery";
      renderResult(data);
      startComparison();
    });
  }

  // The background worker does the request: pages of other sites may not call the local API.
  function startComparison() {
    chrome.runtime.sendMessage({
      type: "ONESTOP_COMPARE_CROSS_STORE",
      payload: currentPayload,
      requestUrl: activeUrl,
    });
  }

  // ── Extraction Orchestration & Hydration Wait ──

  function waitForHydratedPayload(targetUrl, reqId, maxWaitMs) {
    const start = Date.now();
    const stepMs = 400;

    function attempt() {
      if (reqId !== activeRequestId || window.location.href !== targetUrl) return;
      if (!isProductPage()) {
        if (Date.now() - start < maxWaitMs) {
          setTimeout(attempt, stepMs);
        } else {
          hideWidget();
        }
        return;
      }

      if (typeof window.OneStopExtractDOM !== "function") return;
      const payload = window.OneStopExtractDOM();
      if (payload && payload.listed_price && payload.listed_price > 0 && payload.title && payload.title.length >= 4) {
        currentPayload = payload;
        showWidgetLoading();
        chrome.runtime.sendMessage({
          type: "ONESTOP_PAYLOAD",
          payload: payload,
          requestUrl: targetUrl,
          requestId: reqId,
        });
        return;
      }

      if (Date.now() - start < maxWaitMs) {
        setTimeout(attempt, stepMs);
      } else {
        hideWidget();
      }
    }

    attempt();
  }

  function runExtractionForCurrentPage(force) {
    const url = window.location.href;
    if (!force && url === activeUrl) return;
    activeUrl = url;
    activeRequestId += 1;
    currentPayload = null;
    currentAnalysis = null;
    competitorQuotes = null;
    missedStores = [];
    isComparing = false;

    if (!isProductPage()) {
      hideWidget();
      // Give SPA routes up to 2.5s to hydrate product DOM before giving up
      waitForHydratedPayload(url, activeRequestId, 2500);
      return;
    }

    waitForHydratedPayload(url, activeRequestId, 2500);
  }

  // ── SPA Route Watcher (pushState / replaceState / popstate / debounced MutationObserver) ──

  const origPush = history.pushState;
  history.pushState = function () {
    const ret = origPush.apply(this, arguments);
    setTimeout(() => runExtractionForCurrentPage(false), 250);
    return ret;
  };
  const origReplace = history.replaceState;
  history.replaceState = function () {
    const ret = origReplace.apply(this, arguments);
    setTimeout(() => runExtractionForCurrentPage(false), 250);
    return ret;
  };
  window.addEventListener("popstate", () => setTimeout(() => runExtractionForCurrentPage(false), 250));

  // Stores swap colour and storage in place, sometimes after the address has already changed. Read the page
  // again when its title, price or stock differs from what we last sent, so an old price never stays on the button.
  const pageSignature = (p) => (p ? [p.title, p.listed_price, p.in_stock, p.sku,
    p.variant_specs?.pack_size, p.variant_specs?.flavour, p.variant_specs?.selected_attrs?.size?.value].join("|") : "");
  let mutTimer = null;
  let lastRead = 0;
  const observer = new MutationObserver(() => {
    if (window.location.href !== activeUrl) {
      clearTimeout(mutTimer);
      mutTimer = setTimeout(() => runExtractionForCurrentPage(false), 350);
      return;
    }
    if (!currentPayload || mutTimer) return;
    mutTimer = setTimeout(() => {
      mutTimer = null;
      lastRead = Date.now();
      const now = typeof window.OneStopExtractDOM === "function" ? window.OneStopExtractDOM() : null;
      if (now?.listed_price > 0 && now.title && pageSignature(now) !== pageSignature(currentPayload)) {
        runExtractionForCurrentPage(true);
      }
    }, Math.max(600, 2000 - (Date.now() - lastRead)));
  });
  if (document.body) {
    observer.observe(document.body, { childList: true, subtree: true });
  }

  // ── Message Listener (ignores stale responses from old URLs) ──

  chrome.runtime.onMessage.addListener((message) => {
    if (message.requestUrl && message.requestUrl !== activeUrl) return;
    if (message.type === "ONESTOP_RESULT") {
      if (message.data?.payload) currentPayload = message.data.payload;
      if (message.data?.analysis) currentAnalysis = message.data.analysis;
      renderResult(message.data);
    } else if (message.type === "ONESTOP_COMPETITOR_RESULTS") {
      isComparing = false;
      streamProgressMsg = message.data?.success === false ? message.data.error || "Could not compare across stores" : "";
      if (message.data?.analysis) currentAnalysis = message.data.analysis;
      competitorQuotes = message.data?.quotes || [];
      confirmLinks = message.data?.confirm_links || [];
      missedStores = message.data?.missed || [];
      if (currentAnalysis) {
        renderResult({ success: true, analysis: currentAnalysis, payload: currentPayload });
      }
    }
  });

  // Initial check
  runExtractionForCurrentPage(true);
})();
