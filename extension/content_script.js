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
    return RETAILER_LABELS[r] || String(r || "Store").replace(/_/g, " ");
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

  // ── Wallet and savings ──
  const CARD_NUMBER = /(?:\d[ -]?){12,19}/;
  let wallet = { instruments: [], memberships: [], used: {}, emi: false };
  let savings = null;
  let savingsKey = "";
  let walletError = "";
  try {
    chrome.storage.local.get(["onestop_wallet"], (res) => {
      if (res && res.onestop_wallet) wallet = { ...wallet, ...res.onestop_wallet };
    });
  } catch (_) {}

  function periodKey(capPeriod) {
    const d = new Date();
    return capPeriod === "quarter"
      ? `${d.getFullYear()}-Q${Math.floor(d.getMonth() / 3) + 1}`
      : `${d.getFullYear()}-${d.getMonth() + 1}`;
  }

  // Only amounts entered for the month or quarter that is running now are sent
  function walletForRequest() {
    const used = {};
    Object.entries(wallet.used).forEach(([id, u]) => {
      if (u.period === periodKey(u.capPeriod)) used[id] = u.amount;
    });
    return { instruments: wallet.instruments, memberships: wallet.memberships, used, emi: wallet.emi };
  }

  function saveWallet() {
    try {
      chrome.storage.local.set({ onestop_wallet: wallet });
    } catch (_) {}
    savingsKey = "";
    drawSavings();
  }

  function requestSavings() {
    if (!currentPayload?.listed_price) return;
    const body = {
      price: String(currentPayload.listed_price),
      store: currentPayload.retailer,
      category: currentPayload.category || null,
      wallet: walletForRequest(),
    };
    const key = JSON.stringify(body);
    if (key === savingsKey) return;
    savingsKey = key;
    savings = null;
    chrome.runtime.sendMessage({ type: "ONESTOP_SAVINGS", body }, (res) => {
      if (key !== savingsKey) return; // the page or wallet changed meanwhile
      savings = res || { success: false, error: "Savings unavailable" };
      drawSavings();
    });
  }

  function savingsBody() {
    if (!savings) return "Checking approved offers...";
    if (!savings.success) return esc(savings.error);
    const r = savings.result;
    const later = [
      ["cashback", r.back_later.cashback, "₹"],
      ["voucher", r.back_later.voucher, "₹"],
      ["points", r.back_later.points, ""],
    ].filter(([, v]) => Number(v) > 0).map(([k, v, unit]) => `<div>Later, ${k}: ${unit}${esc(v)}</div>`).join("");
    const proof = r.savings.map((s) => `
      <div style="margin-top:6px;">
        <b>${s.kind === "points" ? `${esc(s.amount)} points` : `₹${esc(s.amount)}`}</b> ${esc(s.kind === "now" ? "off now" : s.kind)}:
        “${esc(s.clause)}” ${safeHref(s.source_url) ? `<a href="${safeHref(s.source_url)}" target="_blank" rel="noopener noreferrer" class="os-link">terms</a>` : ""}
        · until ${esc(s.valid_to)}
        ${s.cap_period === "order" ? "" : `<div>Already used this ${esc(s.cap_period)}: ₹<input class="osUsed" data-id="${esc(s.rule_id)}" data-period="${esc(s.cap_period)}" inputmode="numeric" style="width:70px;" /></div>`}
      </div>`).join("");
    return `
      <div><b>Pay now ₹${esc(r.pay_now)}</b>${r.effective !== r.pay_now ? ` · after cashback ₹${esc(r.effective)}` : ""}</div>
      ${later}
      ${r.savings.length ? `<ol style="margin:6px 0;padding-left:18px;">${r.steps.map((x) => `<li>${esc(x)}</li>`).join("")}</ol>` : `<div>No approved offer applies to this page.</div>`}
      ${proof}
      ${r.lose_if.length ? `<div style="margin-top:6px;">You lose this if ${r.lose_if.map(esc).join("; or ")}.</div>` : ""}
      ${r.locked.map((l) => `<div style="margin-top:4px;">Not counted, ${esc(l.reason)}.</div>`).join("")}
      ${(r.pending || []).map((l) => `<div style="margin-top:4px;color:var(--muted);">Pending your approval, not counted: “${esc(l.clause)}”</div>`).join("")}`;
  }

  function drawSavings() {
    const box = shadow?.getElementById("osSavings");
    if (!box) return;
    requestSavings();
    const so = currentAnalysis?.structured_offers || null;
    const rec = currentAnalysis?.recommendation || null;
    const maxSave = Number(so?.best_stack?.max_justified_saving_inr || 0);
    const open = shadow.getElementById("osWallet")?.open ? "open" : "";

    const renderGroup = (title, items) => {
      if (!items || !items.length) return "";
      return `
        <div style="margin-top:8px;">
          <div style="font-size:11px;font-weight:600;color:var(--muted);margin-bottom:4px;">${esc(title)}</div>
          <div style="display:flex;gap:6px;overflow-x:auto;padding-bottom:4px;">
            ${items.slice(0, 6).map((o) => `
              <div style="flex:0 0 170px;border:1px solid ${o.matches_user_card ? "var(--accent)" : "var(--border)"};background:${o.matches_user_card ? "var(--accent-subtle)" : "var(--surface)"};border-radius:8px;padding:7px 8px;">
                <div style="font-family:'Geist Mono',monospace;font-size:12px;font-weight:600;color:var(--accent);">${esc(o.display_headline)}</div>
                <div style="font-size:11px;font-weight:500;color:var(--text);margin-top:2px;">${esc(o.instrument)}</div>
                <div style="font-size:10px;color:var(--muted);margin-top:2px;">${esc(o.eligible ? (o.display_subtitle || o.payment_mode) : (o.ineligible_reason || "Not eligible"))}</div>
              </div>
            `).join("")}
          </div>
        </div>`;
    };

    const structuredHtml = so
      ? `
        <div style="font-size:12px;font-weight:600;color:var(--accent);margin-bottom:2px;">
          ${maxSave > 0 ? `Save up to ${fmt(maxSave)} extra with offers` : "Offers on this store"}
        </div>
        ${so.best_stack?.arithmetic_explanation ? `<div style="font-family:'Geist Mono',monospace;font-size:11px;color:var(--text);margin-bottom:2px;">${esc(so.best_stack.arithmetic_explanation)}</div>` : ""}
        ${so.freshness_label ? `<div style="font-size:10px;color:var(--muted);">${esc(so.freshness_label)}</div>` : ""}
        ${renderGroup("Offers for my cards", so.offers_for_my_cards)}
        ${renderGroup("Gift Card Offers", so.gift_card_offers)}
        ${renderGroup("Bank Offers (Credit)", so.bank_credit_offers)}
        ${renderGroup("Bank Offers (Debit)", so.bank_debit_offers)}
        ${renderGroup("EMI Offers", so.emi_offers)}
        ${so.best_stack?.mutual_exclusion_note ? `<div style="margin-top:6px;font-size:10px;color:var(--muted);">${esc(so.best_stack.mutual_exclusion_note)}</div>` : ""}
        ${rec?.caveat ? `<div style="margin-top:4px;font-size:10px;color:var(--muted);">Watch out: ${esc(rec.caveat)}</div>` : ""}
      `
      : savingsBody();

    box.innerHTML = `
      <div style="font-size:13px;font-weight:600;margin-bottom:4px;">Offers &amp; Savings</div>
      ${structuredHtml}
      <details id="osWallet" ${open} style="margin-top:8px;">
        <summary>My wallet (${wallet.instruments.length})</summary>
        ${wallet.instruments.map((i, n) => `<div>${esc(i.bank)} ${esc(i.product)} (${esc(i.type.replace("_", " "))})
          <button class="osDrop" data-n="${n}" aria-label="Remove">×</button></div>`).join("")}
        <div style="margin-top:4px;">
          <input id="osBank" placeholder="Bank" aria-label="Bank" style="width:80px;" />
          <input id="osProduct" placeholder="Card or app name" aria-label="Card or app name" style="width:120px;" />
          <select id="osType" aria-label="Type">
            <option value="credit_card">Credit card</option><option value="debit_card">Debit card</option><option value="upi">UPI</option>
          </select>
          <button id="osAdd">Add</button>
        </div>
        <div style="margin-top:4px;">Memberships <input id="osMembers" aria-label="Memberships, separated by commas" value="${esc(wallet.memberships.join(", "))}" style="width:180px;" /></div>
        <label><input id="osEmi" type="checkbox" ${wallet.emi ? "checked" : ""} /> I would pay by EMI</label>
        <div style="color:var(--danger);">${esc(walletError)}</div>
        <div style="color:var(--muted);">Names only. Never type a card number.</div>
      </details>`;

    const value = (id) => shadow.getElementById(id).value.trim();
    const refuse = (...texts) => {
      walletError = texts.some((t) => CARD_NUMBER.test(t)) ? "That looks like a card number. It was not saved." : "";
      if (walletError) drawSavings();
      return !!walletError;
    };
    shadow.getElementById("osAdd").addEventListener("click", () => {
      const bank = value("osBank");
      const product = value("osProduct");
      if (!bank || refuse(bank, product)) return;
      wallet.instruments.push({ bank, product, type: value("osType") });
      saveWallet();
    });
    box.querySelectorAll(".osDrop").forEach((b) => b.addEventListener("click", () => {
      wallet.instruments.splice(Number(b.dataset.n), 1);
      saveWallet();
    }));
    shadow.getElementById("osMembers").addEventListener("change", () => {
      const text = value("osMembers");
      if (refuse(text)) return;
      wallet.memberships = text.split(",").map((x) => x.trim()).filter(Boolean);
      saveWallet();
    });
    shadow.getElementById("osEmi").addEventListener("change", (ev) => {
      wallet.emi = ev.target.checked;
      saveWallet();
    });
    box.querySelectorAll(".osUsed").forEach((input) => {
      input.value = wallet.used[input.dataset.id]?.amount ?? "";
      input.addEventListener("change", () => {
        const amount = Number(input.value);
        if (!(amount >= 0 && amount < 10000000)) return;
        const capPeriod = input.dataset.period;
        wallet.used[input.dataset.id] = { amount, capPeriod, period: periodKey(capPeriod) };
        saveWallet();
      });
    });
  }

  const pincodeNote = () => window.OneStopPincode.note(userPincode, currentPayload?.page_pincode);

  // Updates in place: redrawing on the input's change event would swallow a click on Compare
  function showPincode() {
    shadow.querySelectorAll("[data-eta]").forEach((td) => {
      td.textContent = userPincode ? td.dataset.eta : "Set your pincode";
    });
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
        --bg: #FBF8F3;
        --surface: #FFFFFF;
        --surface-2: #F4EFE6;
        --border: #E6DFD3;
        --text: #1E1B16;
        --muted: #696055;
        --accent: #0D6A52;
        --accent-hover: #095240;
        --accent-subtle: #E5F1EC;
        --accent-fg: #FAF8F4;
        --warn: #9B5716;
        --warn-subtle: #FBF1E3;
        --danger: #AE3B2A;
        --danger-subtle: #FBECE9;
        all: initial;
        font-family: "Plus Jakarta Sans", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
        color: var(--text);
      }
      @media (prefers-color-scheme: dark) {
        :host {
          --bg: #141210;
          --surface: #1D1A16;
          --surface-2: #26221D;
          --border: #322C25;
          --text: #F2EDE4;
          --muted: #A69C8E;
          --accent: #58C19B;
          --accent-hover: #6DD0AC;
          --accent-subtle: #1A2D25;
          --accent-fg: #10201A;
          --warn: #E6A454;
          --warn-subtle: #2B2216;
          --danger: #E87D6A;
          --danger-subtle: #2E1B17;
        }
      }
      * { box-sizing: border-box; margin: 0; padding: 0; }

      .os-wrapper {
        display: flex;
        flex-direction: column-reverse;
        align-items: flex-end;
        gap: 10px;
        max-height: calc(100vh - 32px);
        pointer-events: none;
      }

      .os-pill {
        pointer-events: auto;
        background: var(--accent);
        color: var(--accent-fg);
        min-height: 44px;
        padding: 10px 16px;
        border-radius: 999px;
        cursor: pointer;
        font-size: 13px;
        font-weight: 500;
        font-variant-numeric: tabular-nums;
        box-shadow: 0 4px 16px rgba(28, 27, 24, 0.14);
        display: flex;
        align-items: center;
        gap: 8px;
        transition: background 150ms ease, transform 150ms ease;
        user-select: none;
        flex-shrink: 0;
        border: 1px solid var(--accent);
      }
      .os-pill:hover { background: var(--accent-hover); transform: translateY(-1px); }
      .os-pill.os-loading { opacity: 0.9; }
      .os-pill .os-pill-text { white-space: nowrap; }

      .os-drawer {
        pointer-events: auto;
        display: none;
        flex-direction: column;
        width: 420px;
        max-width: min(420px, calc(100vw - 24px));
        max-height: calc(100vh - 96px);
        background: var(--bg);
        color: var(--text);
        border-radius: 16px;
        box-shadow: 0 10px 30px rgba(30, 27, 22, 0.2);
        border: 1px solid var(--border);
        font-size: 13px;
        overflow: hidden;
      }
      .os-drawer.os-open { display: flex; }

      .os-header {
        background: var(--surface);
        color: var(--text);
        padding: 12px 16px;
        display: flex;
        justify-content: space-between;
        align-items: center;
        flex-shrink: 0;
        gap: 8px;
        border-bottom: 1px solid var(--border);
      }
      .os-header-title { font-weight: 600; font-size: 14px; min-width: 0; overflow-wrap: anywhere; }
      .os-close {
        background: transparent;
        border: 1px solid transparent;
        color: var(--muted);
        width: 32px;
        height: 32px;
        border-radius: 8px;
        cursor: pointer;
        font-size: 16px;
        flex-shrink: 0;
        display: flex;
        align-items: center;
        justify-content: center;
        transition: background 150ms ease, color 150ms ease;
      }
      .os-close:hover { background: var(--surface-2); color: var(--text); }

      .os-body {
        flex: 1 1 auto;
        min-height: 0;
        overflow-y: auto;
        overflow-x: hidden;
        background: var(--bg);
        color: var(--text);
      }

      .os-section { padding: 14px 16px; border-bottom: 1px solid var(--border); overflow-wrap: anywhere; }
      .os-section:last-child { border-bottom: none; }

      .os-verdict-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 6px; }
      .os-verdict-reason { font-size: 13px; color: var(--text); line-height: 1.45; }

      .os-price-grid {
        display: grid;
        grid-template-columns: 1fr 1fr;
        gap: 8px;
        margin-top: 12px;
      }
      .os-price-box {
        background: var(--surface);
        border: 1px solid var(--border);
        border-radius: 8px;
        padding: 10px 12px;
      }
      .os-price-box.os-best {
        border-color: var(--accent);
        background: var(--accent-subtle);
      }
      .os-price-label { font-size: 11px; color: var(--muted); font-weight: 500; }
      .os-price-val {
        font-family: "Geist Mono", ui-monospace, monospace;
        font-variant-numeric: tabular-nums;
        font-size: 18px;
        font-weight: 600;
        color: var(--text);
        margin-top: 2px;
      }
      .os-price-box.os-best .os-price-val { color: var(--accent); }
      .os-price-sub { font-size: 11px; color: var(--muted); margin-top: 2px; }

      .os-badge {
        display: inline-block;
        font-size: 11px;
        font-weight: 500;
        padding: 2px 8px;
        border-radius: 8px;
        border: 1px solid var(--border);
        background: var(--surface-2);
        color: var(--muted);
      }
      .os-badge-accent { background: var(--accent-subtle); color: var(--accent); border-color: var(--accent); }
      .os-badge-warn { background: var(--warn-subtle); color: var(--warn); border-color: var(--warn); }
      .os-badge-danger { background: var(--danger-subtle); color: var(--danger); border-color: var(--danger); }

      .os-row { display: flex; justify-content: space-between; align-items: center; gap: 8px; }

      .os-btn-compare {
        width: 100%;
        min-height: 44px;
        padding: 10px 14px;
        background: var(--accent);
        color: var(--accent-fg);
        border: 1px solid var(--accent);
        border-radius: 8px;
        font-weight: 500;
        font-size: 13px;
        cursor: pointer;
        display: flex;
        align-items: center;
        justify-content: center;
        gap: 6px;
        transition: background 150ms ease;
      }
      .os-btn-compare:hover { background: var(--accent-hover); }
      .os-btn-compare:disabled { opacity: 0.6; cursor: not-allowed; }

      .os-table-wrap { width: 100%; overflow-x: auto; margin-top: 10px; }
      .os-table { width: 100%; border-collapse: collapse; font-size: 12px; }
      .os-table th, .os-table td { text-align: left; padding: 8px 6px; border-bottom: 1px solid var(--border); vertical-align: top; }
      .os-table th { color: var(--muted); font-weight: 500; font-size: 11px; white-space: nowrap; }
      .os-table tr.os-win { background: var(--accent-subtle); }
      .os-mono { font-family: "Geist Mono", ui-monospace, monospace; font-variant-numeric: tabular-nums; font-weight: 600; white-space: nowrap; }
      .os-nowrap { white-space: nowrap; }
      .os-chip { display: inline-block; font-size: 10px; padding: 1px 6px; border-radius: 5px; border: 1px solid var(--warn); background: var(--warn-subtle); color: var(--warn); margin-top: 3px; margin-right: 3px; }

      .os-link { color: var(--accent); text-decoration: none; font-weight: 500; }
      .os-link:hover { text-decoration: underline; }

      .os-dashboard-link {
        display: block;
        width: 100%;
        text-align: center;
        padding: 12px;
        background: var(--surface);
        color: var(--accent);
        text-decoration: none;
        font-weight: 500;
        font-size: 13px;
        border-top: 1px solid var(--border);
        flex-shrink: 0;
        transition: background 150ms ease;
      }
      .os-dashboard-link:hover { background: var(--surface-2); }

      .os-error { padding: 16px; color: var(--danger); font-size: 13px; }
      .os-btn-retry {
        margin-top: 10px;
        min-height: 40px;
        padding: 8px 14px;
        background: var(--accent);
        color: var(--accent-fg);
        border: 1px solid var(--accent);
        border-radius: 8px;
        font-weight: 500;
        font-size: 13px;
        cursor: pointer;
      }
      .spinner {
        display: inline-block;
        width: 12px;
        height: 12px;
        border: 2px solid rgba(255,255,255,0.35);
        border-top: 2px solid currentColor;
        border-radius: 50%;
        animation: osSpin 0.8s linear infinite;
      }
      @keyframes osSpin { to { transform: rotate(360deg); } }
    `;
    shadow.appendChild(style);

    const wrapper = document.createElement("div");
    wrapper.className = "os-wrapper";
    wrapper.innerHTML = `
      <div class="os-pill os-loading" id="osPill">
        <span class="os-pill-text">OneStop · Checking...</span>
      </div>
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
    pill.querySelector(".os-pill-text").textContent = "OneStop Analyzing...";
  }

  // ── Render Drawer ────────────────────────

  function verdictMeta(v) {
    switch (v) {
      case "BUY_NOW":
        return { label: "Buy now", cls: "os-badge-accent" };
      case "WAIT":
        return { label: "Wait", cls: "os-badge-warn" };
      case "OVERPRICED":
        return { label: "Overpriced", cls: "os-badge-danger" };
      default:
        return { label: "Fair price", cls: "" };
    }
  }

  function renderResult(data) {
    ensureWidget();
    host.style.display = "block";
    pill.classList.remove("os-loading");

    if (!data || !data.success || !data.analysis) {
      pill.querySelector(".os-pill-text").textContent = "OneStop · Retry";
      drawer.innerHTML = `
        <div class="os-header">
          <span class="os-header-title">OneStop</span>
          <button class="os-close" id="osClose" aria-label="Close">×</button>
        </div>
        <div class="os-body">
          <div class="os-error">
            <div style="font-weight:600;margin-bottom:4px;">Couldn't check this product</div>
            <div style="line-height:1.5;color:var(--muted);">${esc(data?.error || "Make sure the OneStop backend is running on localhost:8000.")}</div>
            <button class="os-btn-retry" id="osBtnRetry">Retry</button>
          </div>
        </div>
      `;
      shadow.getElementById("osClose")?.addEventListener("click", () => drawer.classList.remove("os-open"));
      shadow.getElementById("osBtnRetry")?.addEventListener("click", () => runExtractionForCurrentPage(true));
      return;
    }

    const a = data.analysis;
    const cvp = a.cash_vs_points || null;
    const bw = a.buy_wait || null;
    const rec = a.recommendation || null;

    const priceToday = cvp ? cvp.checkout_payable_inr : a.listed_price;
    const bestPrice =
      rec?.effective_price_inr ||
      a.llm_summary?.final_net_price ||
      cvp?.best_user_card_net_price_cash ||
      priceToday;
    const bestStore = rec?.best_store || (a.llm_summary?.best_store ? retailerLabel(a.llm_summary.best_store) : retailerLabel(currentPayload?.retailer));

    pill.querySelector(".os-pill-text").textContent = `OneStop · ${fmt(bestPrice)}`;

    const vm = verdictMeta(bw?.verdict || "FAIR_PRICE");
    const reasonText =
      rec?.headline ||
      (bw?.reasoning || a.llm_summary?.why_this_wins || "Current price is within the usual range.").split(/(?<=[.!?])\s+/)[0];

    let bodyHtml = `
      <div class="os-section">
        <div class="os-verdict-row">
          <span class="os-badge ${vm.cls}">${esc(vm.label)}</span>
          <span style="font-size:11px;color:var(--muted);">${esc(bestStore)}</span>
        </div>
        <div class="os-verdict-reason">${esc(reasonText)}</div>

        <div class="os-price-grid">
          <div class="os-price-box">
            <div class="os-price-label">Price today</div>
            <div class="os-price-val">${fmt(priceToday)}</div>
            <div class="os-price-sub">${cvp?.instant_bank_discount_inr > 0 ? `Includes -${fmt(cvp.instant_bank_discount_inr)} off` : "At checkout"}</div>
          </div>
          <div class="os-price-box os-best">
            <div class="os-price-label" style="color:var(--accent);">Best price</div>
            <div class="os-price-val">${fmt(bestPrice)}</div>
            <div class="os-price-sub">${bestPrice < priceToday ? "After card rewards" : "Lowest verified"}</div>
          </div>
        </div>
      </div>
    `;

    // ── Compare Across Stores (exact first, then close variants inline with chips, OOS at bottom) ──
    const ranked = a.ranked_store_choices || [];
    const qcList = a.quick_commerce_quotes || [];

    const combinedRows = [
      ...ranked.map((st) => ({
        store: st.store_name || retailerLabel(st.retailer),
        price: st.listed_price > 0 && !st.price_unconfirmed ? (st.best_user_card_net_price || st.effective_price || st.listed_price) : null,
        eta: st.in_stock === false ? "Out of stock" : st.eta_label || "Delivery not stated",
        inStock: st.in_stock !== false,
        url: st.url,
        isCurrent: !!st.is_current_store,
        isBest: !!st.is_overall_winner && st.in_stock !== false,
        confirmed: (st.store_bucket === "exact_match" || st.store_bucket === "lesser_known_store") && !st.is_grey_import && !st.price_unconfirmed,
        chips: st.variant_diff_badges || [],
        isGrey: !!st.is_grey_import,
      })),
      ...qcList.map((qc) => ({
        store: `${qc.app_name} (quick)`,
        price: qc.total_payable_inr || qc.selling_price,
        eta: qc.in_stock ? qc.eta_minutes_label || "Delivery not stated" : "Out of stock",
        inStock: qc.in_stock !== false,
        url: qc.url,
        isCurrent: false,
        isBest: false,
        confirmed: false,
        chips: [],
        isGrey: false,
      })),
    ].sort((x, y) => {
      if (x.inStock !== y.inStock) return x.inStock ? -1 : 1;
      if (x.confirmed !== y.confirmed) return x.confirmed ? -1 : 1;
      return (x.price || 9999999) - (y.price || 9999999);
    });

    bodyHtml += `<div class="os-section">
      <div class="os-row" style="margin-bottom:8px;">
        <span style="font-size:13px;font-weight:600;">Stores</span>
        <div style="display:flex;align-items:center;gap:6px;font-size:12px;">
          <span style="color:var(--muted);">Pincode</span>
          <input id="osPincodeInput" type="text" inputmode="numeric" maxlength="6" placeholder="Pincode" aria-label="Your pincode" value="${esc(userPincode)}" style="width:66px;min-height:32px;padding:2px 6px;border:1px solid var(--border);border-radius:6px;background:var(--surface);font-family:'Geist Mono',monospace;font-size:12px;color:var(--text);" />
        </div>
      </div>

      <div id="osPincodeNote" style="margin-bottom:8px;font-size:12px;color:var(--muted);">${esc(pincodeNote())}</div>

      <button class="os-btn-compare" id="osBtnCompare" ${isComparing ? "disabled" : ""}>
        ${isComparing ? '<span class="spinner"></span> Comparing across stores...' : "Compare across stores"}
      </button>

      ${streamProgressMsg ? `<div style="margin-top:8px;font-size:12px;color:var(--muted);">${esc(streamProgressMsg)}</div>` : ""}

      ${combinedRows.length > 0 ? `
        <div class="os-table-wrap">
          <table class="os-table">
            <thead>
              <tr><th>Store</th><th>Delivery</th><th>Price</th><th></th></tr>
            </thead>
            <tbody>
              ${combinedRows.slice(0, 8).map((row, idx) => `
                <tr class="${idx === 0 && row.inStock && row.confirmed ? "os-win" : ""}" style="${row.inStock ? "" : "opacity:0.75;"}">
                  <td style="min-width:120px;">
                    <div style="font-weight:600;">${esc(row.store)}${row.isCurrent ? ` <span class="os-badge">Here</span>` : ""}${row.inStock ? "" : ` <span class="os-badge os-badge-danger">Out of stock</span>`}${row.isGrey ? ` <span class="os-badge os-badge-danger">Grey import</span>` : ""}</div>
                    ${row.chips.length ? `<div>${row.chips.slice(0, 2).map((c) => `<span class="os-chip">${esc(c)}</span>`).join("")}</div>` : (!row.confirmed ? `<div style="font-size:10px;color:var(--muted);margin-top:2px;">Not confirmed</div>` : "")}
                  </td>
                  <td style="font-size:11px;color:${row.inStock ? "var(--muted)" : "var(--danger)"};"><span data-eta="${esc(row.eta)}">${esc(userPincode ? row.eta : "Set pincode")}</span></td>
                  <td class="os-mono">${row.price != null ? fmt(row.price) : "—"}</td>
                  <td class="os-nowrap" style="text-align:right;">${
                    row.isCurrent
                      ? "—"
                      : safeHref(row.url)
                      ? `<a href="${safeHref(row.url)}" target="_blank" rel="noopener noreferrer" class="os-link os-nowrap">${row.price != null ? "Open" : "View"}</a>`
                      : "—"
                  }</td>
                </tr>
              `).join("")}
            </tbody>
          </table>
        </div>
      ` : ""}
      ${confirmLinks.map((c) => safeHref(c.url) ? `
        <div class="os-row" style="margin-top:6px;font-size:12px;">
          <span style="color:var(--muted);">${esc(c.store_name)}</span>
          <a href="${safeHref(c.url)}" target="_blank" rel="noopener noreferrer" class="os-link">Open to confirm</a>
        </div>` : "").join("")}
    </div>`;

    bodyHtml += `<div class="os-section" id="osSavings" style="font-size:12px;"></div>`;

    const dashUrl = a.canonical_product_id
      ? `http://localhost:3000/product/${encodeURIComponent(a.canonical_product_id)}${userPincode ? `#pincode=${userPincode}` : ""}`
      : "";

    drawer.innerHTML = `
      <div class="os-header">
        <span class="os-header-title">OneStop · ${esc(a.brand && a.brand !== "Unknown" ? a.brand : retailerLabel(currentPayload?.retailer))}</span>
        <button class="os-close" id="osClose" aria-label="Close">×</button>
      </div>
      <div class="os-body">${bodyHtml}</div>
      ${dashUrl ? `<a href="${dashUrl}" target="_blank" rel="noopener noreferrer" class="os-dashboard-link">View full analysis</a>` : ""}
    `;

    shadow.getElementById("osClose")?.addEventListener("click", () => drawer.classList.remove("os-open"));
    drawSavings();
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
        ? `Checking stores & quick delivery apps for pincode ${userPincode}...`
        : "Checking stores. Set your pincode to include quick delivery apps.";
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

  let mutTimer = null;
  const observer = new MutationObserver(() => {
    if (window.location.href !== activeUrl) {
      clearTimeout(mutTimer);
      mutTimer = setTimeout(() => runExtractionForCurrentPage(false), 350);
    }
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
      if (currentAnalysis) {
        renderResult({ success: true, analysis: currentAnalysis, payload: currentPayload });
      }
    }
  });

  // Initial check
  runExtractionForCurrentPage(true);
})();
