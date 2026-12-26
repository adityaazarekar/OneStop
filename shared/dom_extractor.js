/**
 * OneStop Universal Shared DOM Extractor — Vanilla JS
 *
 * Runs inside BOTH the Chrome Extension (via window.OneStopExtractDOM) and
 * Android WebView (via evaluateJavascript / AndroidBridge).
 *
 * Layer 1: Structured Data & Embedded SPA State (JSON-LD Product/@graph, #__NEXT_DATA__,
 *          inline Myntra __myx, Ajio/Nykaa __PRELOADED_STATE__, Shopify product meta).
 * Layer 2: Dedicated Indian & Universal D2C DOM Extractors (Amazon.in, Flipkart, Croma,
 *          Reliance Digital, Vijay Sales, Tata CLiQ, JioMart, Myntra, Ajio, Nykaa, D2C).
 * Fixes:
 *   - Strictly scopes seller extraction to Buy Box containers & rejects UI/nav strings
 *     ("Become a Seller", "Sell on", "Login", "More", "Cart").
 *   - Captures mandatory fees (Protect Promise Fee, Secured Packaging Fee, Handling/Platform Fee,
 *     shipping) alongside exact raw_text in raw_live_offers.
 *   - Never emits "Generic" as brand when a real brand exists in JSON-LD / meta / title.
 */
(function () {
  "use strict";

  // ─── Utilities ───────────────────────────

  function qs(sel, root) {
    try {
      return (root || document).querySelector(sel);
    } catch (_) {
      return null;
    }
  }

  function qsa(sel, root) {
    try {
      return Array.from((root || document).querySelectorAll(sel));
    } catch (_) {
      return [];
    }
  }

  function txt(sel, root) {
    var el = qs(sel, root);
    return el ? el.textContent.replace(/\s+/g, " ").trim() : null;
  }

  // "12GB + 512GB" or "512 GB" in one control -> {ram_gb, storage_gb}; null when the text is anything else.
  function parseMemoryText(text) {
    var t = String(text || "");
    if (t.replace(/\d+\s*(?:GB|TB)|RAM|ROM|SSD|STORAGE|[\s+\/,&|()-]/gi, "")) return null;
    var v = (t.match(/\d+\s*(?:GB|TB)/gi) || []).map(function (x) { return parseInt(x, 10) * (/tb/i.test(x) ? 1024 : 1); });
    if (!v.length || v.length > 2) return null;
    if (v.length === 1) return /RAM/i.test(t) ? { ram_gb: v[0] } : { storage_gb: v[0] };
    return { ram_gb: Math.min(v[0], v[1]), storage_gb: Math.max(v[0], v[1]) };
  }

  function parsePrice(text) {
    if (text == null) return null;
    if (typeof text === "number") return isNaN(text) || text <= 0 ? null : text;
    var s = String(text);
    // Match first Indian-formatted number (e.g. 76,990 or 1,19,990.00)
    var m = s.match(/(\d[\d,]*(?:\.\d{1,2})?)/);
    if (!m) return null;
    var num = parseFloat(m[1].replace(/,/g, ""));
    return isNaN(num) || num <= 0 ? null : num;
  }

  function metaContent(property) {
    var el =
      qs('meta[property="' + property + '"]') ||
      qs('meta[name="' + property + '"]');
    return el ? (el.getAttribute("content") || "").trim() : null;
  }

  // ─── Seller Sanitization ("Become a Seller" bug fix) ───

  var BAD_SELLER_PATTERNS = [
    /become\s+a\s+seller/i,
    /sell\s+on\b/i,
    /seller\s+hub/i,
    /\blogin\b/i,
    /\bsign\s+in\b/i,
    /^more$/i,
    /\bcart\b/i,
    /my\s+account/i,
    /\bhelp\b/i,
    /download\s+app/i,
    /customer\s+care/i,
    /wishlist/i,
    /track\s+order/i,
    /advertise/i,
    /gift\s+cards/i,
  ];

  var MARKETPLACE_RETAILERS = {
    amazon_in: true,
    flipkart: true,
    myntra: true,
    ajio: true,
    nykaa: true,
    tatacliq: true,
    jiomart: true,
    meesho: true,
    snapdeal: true,
  };

  function sanitizeSeller(raw, retailer) {
    if (raw) {
      var s = String(raw).replace(/\s+/g, " ").trim();
      s = s.replace(/^(?:sold\s+by|seller)\s*:?\s*/i, "").trim();
      s = s.replace(/\s*\d\.\d\s*★?.*$/, "").trim();
      var bad = !s || s.length < 2 || s.length > 80;
      if (!bad) {
        for (var i = 0; i < BAD_SELLER_PATTERNS.length; i++) {
          if (BAD_SELLER_PATTERNS[i].test(s)) {
            bad = true;
            break;
          }
        }
      }
      if (!bad && !/^(seller|store|home|menu|search|account|offers)$/i.test(s)) {
        return s;
      }
    }
    return null;
  }

  // ─── Brand Cleanup (No "Generic LG" bug) ───

  var KNOWN_BRANDS = [
    "Apple", "Samsung", "LG", "Sony", "OnePlus", "Xiaomi", "Redmi", "POCO", "Realme",
    "Nothing", "Motorola", "Google", "Vivo", "Oppo", "iQOO", "HP", "Dell", "Lenovo",
    "Asus", "Acer", "MSI", "Microsoft", "BenQ", "boAt", "JBL", "Bose", "Sennheiser",
    "Marshall", "Noise", "Dyson", "Philips", "Bosch", "Whirlpool", "Voltas", "Godrej",
    "Haier", "IFB", "Daikin", "Blue Star", "Carrier", "Hitachi", "Panasonic", "Hisense",
    "TCL", "Vu", "Canon", "Nikon", "GoPro", "Logitech", "SanDisk", "Nike", "Adidas",
    "Puma", "Reebok", "New Balance", "ASICS", "Skechers", "Crocs", "Zara", "H&M",
    "Uniqlo", "Levi's", "Allen Solly", "Van Heusen", "Peter England", "Louis Philippe",
    "Maybelline", "L'Oreal", "Lakme", "CeraVe", "Cetaphil", "Minimalist", "The Ordinary",
    "Dot & Key", "Plum", "Mamaearth", "Neutrogena", "Nivea", "Casio", "Titan", "Fossil",
    "Wakefit", "Pepperfry", "Lenskart", "Mokobara", "Samsonite", "Decathlon",
  ];

  function extractCleanBrand(rawBrand, title, jsonldBrand) {
    var invalid = /^(|generic|unknown|none|null|n\/a|unbranded|other|brand)$/i;
    var candidates = [jsonldBrand, rawBrand];
    for (var i = 0; i < candidates.length; i++) {
      var c = candidates[i];
      if (!c) continue;
      if (typeof c === "object" && c.name) c = c.name;
      var cleaned = String(c)
        .replace(/^(?:Visit the |Brand:\s*|by\s+)/i, "")
        .replace(/\s+Store$/i, "")
        .trim();
      if (!invalid.test(cleaned) && cleaned.length <= 50) {
        return cleaned;
      }
    }
    var t = (title || "").trim();
    if (t) {
      var bestIdx = Infinity;
      var bestBrand = null;
      for (var j = 0; j < KNOWN_BRANDS.length; j++) {
        var b = KNOWN_BRANDS[j];
        var esc = b.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
        var bm = t.match(new RegExp("(^|[^a-zA-Z0-9])" + esc + "([^a-zA-Z0-9]|$)", "i"));
        if (bm) {
          var pos = bm.index + (bm[1] ? bm[1].length : 0);
          if (pos < bestIdx || (pos === bestIdx && (!bestBrand || b.length > bestBrand.length))) {
            bestIdx = pos;
            bestBrand = b;
          }
        }
      }
      if (bestBrand) return bestBrand;
      var first = t.split(/[\s\-|/,:(]+/)[0];
      if (first && first.length >= 2 && first.length <= 24 && !/^\d+$/.test(first) && !/^(new|latest|best|buy|men|women|unisex|kids|smart|generic)$/i.test(first)) {
        return first;
      }
    }
    return null;
  }

  // ─── Layer 1: Structured Data & Embedded SPA State ───

  function _findProductInNode(node) {
    if (!node || typeof node !== "object") return null;
    if (Array.isArray(node)) {
      for (var i = 0; i < node.length; i++) {
        var found = _findProductInNode(node[i]);
        if (found) return found;
      }
      return null;
    }
    var t = node["@type"];
    var types = Array.isArray(t) ? t : (t ? [t] : []);
    for (var k = 0; k < types.length; k++) {
      if (String(types[k]).toLowerCase() === "product") return node;
    }
    if (Array.isArray(node["@graph"])) {
      return _findProductInNode(node["@graph"]);
    }
    return null;
  }

  // Croma prints raw line breaks inside its descriptions and one closing brace too many
  function parseLooseJson(text) {
    try {
      return JSON.parse(text);
    } catch (_) {}
    var s = String(text || "").replace(/[\u0000-\u001f]+/g, " ").trim();
    var depth = 0, quoted = false;
    for (var i = 0; i < s.length; i++) {
      var c = s[i];
      if (quoted) {
        if (c === "\\") i++;
        else if (c === '"') quoted = false;
      } else if (c === '"') quoted = true;
      else if (c === "{" || c === "[") depth++;
      else if ((c === "}" || c === "]") && --depth === 0) return JSON.parse(s.slice(0, i + 1));
    }
    return null;
  }

  // The page as the shopper reads it, from the product's own heading on: menus and banners come before it
  function textFromTitle(length) {
    var all = document.body.innerText || document.body.textContent || "";
    var h1 = txt("h1");
    // Headings set in capitals by the page's style come back in capitals here
    var at = h1 ? all.replace(/[ \t]+/g, " ").toLowerCase().indexOf(h1.slice(0, 60).toLowerCase()) : -1;
    return at >= 0 ? all.replace(/[ \t]+/g, " ").substr(at, length) : "";
  }

  // The first amount after the heading that is a price, not an MRP, a saving, an instalment or an offer
  function visiblePrice() {
    var t = textFromTitle(2500), re = /(?:₹|Rs\.?)\s*(\d[\d,]*(?:\.\d{1,2})?)/g, m;
    while ((m = re.exec(t))) {
      var before = t.slice(Math.max(0, m.index - 26), m.index), after = t.slice(re.lastIndex, re.lastIndex + 22);
      if (/(?:M\.?R\.?P\.?|save|saved?|up\s?to|upto|emi|from|extra|flat|get|worth|coupon|cashback|over|above)[^₹\n]*$/i.test(before)) continue;
      if (/^\s*(?:\/|per\b|a month|month|off\b|x\s?\d|cashback|coupon|extra|instant)/i.test(after)) continue;
      return parsePrice(m[1]);
    }
    return null;
  }

  // The version picked on this page, as the page prints it beside its buttons: "Series: R1", "COLOR — WHITE".
  // Read between the heading and the buy button only; further down the same words describe the product.
  var OPTION_LINE = /(?:^|\n)\s*((?:series|model|style|version|edition|variant|type|switch(?:es)?|layout|connectivity|colou?r|shade|finish|material|flavou?r|scent|size|storage|capacity|memory|ram|pack)(?: name)?)\s*[:—–]\s*([^\n:]{1,40})(?=\n|$)/gi;
  function pickedOptions() {
    var out = {}, m, t = textFromTitle(6000).split(/\n\s*(?:add to (?:cart|bag|basket)|buy (?:it )?now|pre-?order now)\b/i)[0];
    OPTION_LINE.lastIndex = 0;
    while ((m = OPTION_LINE.exec(t))) {
      var name = m[1].replace(/ name$/i, "").toLowerCase(), value = m[2].trim();
      if (/^(?:select|choose|please|pick)\b/i.test(value) || out[name]) continue;
      out[name] = value.length > 3 && !/\d/.test(value) && value === value.toUpperCase() ? value.toLowerCase().replace(/\b[a-z]/g, function (c) { return c.toUpperCase(); }) : value;
    }
    qsa("fieldset input[type='radio']:checked, form[action*='/cart'] input[type='radio']:checked").forEach(function (el) {
      var name = (((el.closest("fieldset") || document).querySelector("legend") || {}).textContent || el.name || "").replace(/^options?\[(.+)\]$/i, "$1").split(/[:—–\n]/)[0].trim().toLowerCase();
      if (/^(?:series|model|style|version|edition|variant|type|switch(?:es)?|layout|connectivity|colou?r|shade|finish|material|flavou?r|scent|size|storage|capacity|memory|ram|pack)$/.test(name) && !out[name] && el.value && !/^\d{9,}$/.test(el.value)) out[name] = el.value.trim();
    });
    return out;
  }

  // The large product photo on screen: it follows the colour that is picked, og:image does not.
  function onTop(el, r) { // slides of other colours lie behind it or outside the frame
    var x = r.left + r.width / 2, y = r.top + r.height / 2, hit = document.elementFromPoint(x, y);
    if (el.checkVisibility && !el.checkVisibility({ opacityProperty: true, visibilityProperty: true })) return false;
    return !hit || hit === el || hit.contains(el) || hit.parentElement === el.parentElement;
  }
  function mainPhoto(colour) {
    var best = null, size = 200 * 200, word = (colour || "").toLowerCase().replace(/[^a-z]+/g, "[^a-z]?");
    // A file or description that names the picked colour ("R1_Black.jpg") is surer than what a moving gallery shows
    var named = word && qsa("img").find(function (el) {
      return /^https:/.test(el.currentSrc || el.src || "") && el.getBoundingClientRect().top + window.scrollY < 1400 && (el.naturalWidth || 0) >= 60 &&
        new RegExp("(?:^|[^a-z])" + word + "(?:[^a-z]|$)", "i").test(decodeURIComponent((el.currentSrc || el.src).split("?")[0].split("/").pop()) + " | " + (el.alt || ""));
    });
    if (named) return named.currentSrc || named.src;
    qsa("img").forEach(function (el) {
      var r = el.getBoundingClientRect(), src = el.currentSrc || el.src || "";
      if (r.top + window.scrollY < 1400 && r.width >= 200 && r.width * r.height > size && r.left < window.innerWidth && r.right > 0 && /^https:/.test(src) && onTop(el, r)) { best = src; size = r.width * r.height; }
    });
    return best;
  }

  // "450 g" or "3.2 kg" next to the heading. A network name (5G) and a memory size are not quantities.
  function nearbyPack() {
    var m = textFromTitle(700).match(/(?:^|[\s(,|x×])((?:\d+\s*[x×]\s*)?\d+(?:\.\d+)?)\s*(kg|kgs|gm|gms|g|ml|ltr|litres?|liters?|l)(?=[\s),.|\n]|$)/i);
    return m && !(m[2] === "G" && /^[2-6]$/.test(m[1])) ? m[1] + " " + m[2].toLowerCase() : null;
  }

  // ─── Reviews on this page (what buyers wrote; names are never collected) ───

  function starsIn(text) {
    var m = String(text || "").match(/([1-5](?:[.,]\d)?)\s*(?:out\s+of\s+5|\/\s*5|★|stars?)/i);
    return m ? parseFloat(m[1].replace(",", ".")) : null;
  }

  // "5 star 58% 4 star 24% ..." or "58 percent of reviews have 5 stars". Used only when the five shares add up.
  function starShares(text) {
    var t = String(text || "").replace(/\s+/g, " "), out = {}, sum = 0, m;
    var said = /(\d{1,3})\s*(?:%|percent)\s+of\s+(?:the\s+)?reviews\s+have\s+([1-5])\s+stars?/gi;
    while ((m = said.exec(t))) out[m[2]] = +m[1];
    if (Object.keys(out).length !== 5) {
      m = t.match(/\b5\s*(?:stars?|★)?\s*(\d{1,3})\s*%\s*4\s*(?:stars?|★)?\s*(\d{1,3})\s*%\s*3\s*(?:stars?|★)?\s*(\d{1,3})\s*%\s*2\s*(?:stars?|★)?\s*(\d{1,3})\s*%\s*1\s*(?:stars?|★)?\s*(\d{1,3})\s*%/i);
      if (!m) return null;
      out = { 5: +m[1], 4: +m[2], 3: +m[3], 2: +m[4], 1: +m[5] };
    }
    for (var k in out) sum += out[k];
    return sum >= 96 && sum <= 104 ? out : null;
  }

  function extractPageReviews(jsonld) {
    var out = { stars: null, count: 0, shares: null, topics: [], summary: "", reviews: [] };
    var agg = jsonld && jsonld.aggregateRating;
    if (agg) {
      out.stars = parsePrice(agg.ratingValue);
      out.count = parsePrice(agg.ratingCount || agg.reviewCount) || 0;
    }
    [].concat((jsonld && jsonld.review) || []).forEach(function (r) {
      var body = r && String(r.reviewBody || r.description || "").replace(/\s+/g, " ").trim();
      if (!body) return;
      out.reviews.push({
        stars: parsePrice(r.reviewRating && r.reviewRating.ratingValue), title: r.author ? String(r.name || "").slice(0, 120) : "", text: body.slice(0, 700),
        date: String(r.datePublished || "").slice(0, 40), verified: null, variant: "", helpful: 0,
      });
    });

    // Amazon
    var stars = starsIn(txt("#acrPopover .a-icon-alt") || txt('[data-hook="rating-out-of-text"]'));
    if (stars) {
      out.stars = stars;
      out.count = parsePrice(txt("#acrCustomerReviewText") || txt('[data-hook="total-review-count"]')) || out.count;
    }
    var seen = {};
    qsa('[data-hook="review"], [data-hook="cmps-review"]').forEach(function (el) {
      if (seen[el.id || out.reviews.length + "-"]) return;
      seen[el.id] = true;
      var body = txt('[data-hook="reviewRichContentContainer"]', el) || txt('[data-hook="review-collapsed"]', el) || txt('[data-hook="review-body"]', el) || "";
      body = body.replace(/^Brief content visible.*?read brief content\.\s*/i, "").replace(/\s*Read more\s*$/i, "");
      var title = (txt('[data-hook="reviewTitle"]', el) || txt('[data-hook="review-title"]', el) || "").replace(/^[1-5](?:\.\d)? out of 5 stars\s*/i, "");
      if (!body && !title) return;
      var helped = txt('[data-hook="helpful-vote-statement"]', el) || "";
      out.reviews.push({
        stars: starsIn(txt('[data-hook="review-star-rating"]', el) || txt('[data-hook="cmps-review-star-rating"]', el)),
        title: title.slice(0, 120), text: body.slice(0, 700), date: (txt('[data-hook="review-date"]', el) || "").replace(/^Reviewed in /i, "").slice(0, 60),
        verified: !!qs('[data-hook="avp-badge"], [data-hook="avp-badge-linkless"]', el), variant: qsa('[data-hook="format-strip"] span', el).map(function (x) { return x.textContent.trim(); }).filter(Boolean).join(", ").slice(0, 120),
        helpful: /^one\b/i.test(helped) ? 1 : parsePrice(helped) || 0,
      });
    });
    var box = qs("#cm_cr_dp_d_rating_histogram") || qs("#histogramTable") || qs('[data-hook*="histogram"]') || qs("#reviewsMedley") || qs("#customerReviews") || qs('[class*="rating-breakup"], [class*="ratingBreakup"], [class*="histogram"]');
    if (box) {
      var labels = qsa("[aria-label]", box).map(function (e) { return e.getAttribute("aria-label"); }).join(" ");
      out.shares = starShares(labels) || starShares(box.innerText || box.textContent);
    }
    // Topics the store itself counts from reviews, "Durability (22)"
    qsa('#cr-product-insights-cards a, [data-hook*="insights"] a, [id*="product-insights"] a, #cr-product-insights-cards button, [id*="aspect-button"]').forEach(function (a) {
      var m = a.textContent.replace(/\s+/g, " ").trim().match(/^([A-Z][A-Za-z ,&'-]{2,30}?)\s*\((\d[\d,]*)\)$/);
      if (!m || out.topics.length >= 12 || out.topics.some(function (t) { return t.name === m[1]; })) return;
      var mood = (a.innerHTML.match(/\b(positive|negative|mixed)\b/i) || (a.getAttribute("aria-label") || "").match(/\b(positive|negative|mixed)\b/i) || [])[1];
      out.topics.push({ name: m[1], count: parsePrice(m[2]) || 0, mood: mood ? mood.toLowerCase() : "" });
    });
    var says = txt('#product-summary p, [data-hook="cr-insights-widget-summary"], #cr-product-insights-cards p');
    if (says && says.length > 60) out.summary = says.slice(0, 700);
    out.reviews = out.reviews.slice(0, 40);
    return out.stars || out.reviews.length ? out : null;
  }

  function getJsonLd() {
    var scripts = qsa('script[type="application/ld+json"]');
    for (var i = 0; i < scripts.length; i++) {
      try {
        var data = parseLooseJson(scripts[i].textContent);
        var prod = _findProductInNode(data);
        if (prod) return prod;
      } catch (_) {}
    }
    return null;
  }

  function getEmbeddedSpaProduct() {
    var res = { title: null, brand: null, price: null, mrp: null, seller: null, sku: null, inStock: true };

    // 1. Next.js #__NEXT_DATA__
    var nextEl = qs("#__NEXT_DATA__");
    if (nextEl && nextEl.textContent) {
      try {
        var nd = JSON.parse(nextEl.textContent);
        var pp = (nd && nd.props && nd.props.pageProps) || {};
        var prod = pp.product || pp.productData || (pp.initialData && pp.initialData.product) || (pp.pdpData);
        if (prod && typeof prod === "object") {
          res.title = prod.name || prod.title || null;
          res.brand = (prod.brand && typeof prod.brand === "object") ? prod.brand.name : (prod.brand || null);
          res.price = parsePrice(prod.sellingPrice || prod.offerPrice || prod.discountedPrice || prod.price);
          res.mrp = parsePrice(prod.mrp || prod.listPrice || prod.originalPrice);
          res.seller = prod.sellerName || prod.seller || null;
          res.sku = prod.sku || prod.id || null;
        }
      } catch (_) {}
    }

    // 2. Inline <script> assignments (isolated content-script world cannot read page window.__myx directly)
    if (!res.price) {
      var scripts = qsa("script:not([src])");
      for (var i = 0; i < scripts.length; i++) {
        var code = scripts[i].textContent || "";
        if (code.length < 40 || code.length > 1500000) continue;

        // Myntra window.__myx
        if (code.indexOf("window.__myx") !== -1) {
          var myxM = code.match(/window\.__myx\s*=\s*(\{[\s\S]*\})\s*;?\s*$/);
          if (myxM) {
            try {
              var myx = JSON.parse(myxM[1]);
              var pdp = myx && myx.pdpData;
              if (pdp) {
                res.title = res.title || pdp.name || null;
                res.brand = res.brand || (pdp.brand && pdp.brand.name) || null;
                res.price = res.price || parsePrice(pdp.price && (pdp.price.discounted || pdp.price.mrp));
                res.mrp = res.mrp || parsePrice(pdp.price && pdp.price.mrp);
                res.sku = res.sku || (pdp.id ? String(pdp.id) : null);
                if (Array.isArray(pdp.sellers) && pdp.sellers[0]) {
                  res.seller = res.seller || pdp.sellers[0].sellerName || null;
                }
                break;
              }
            } catch (_) {}
          }
        }

        // Nykaa / Ajio window.__PRELOADED_STATE__
        if (code.indexOf("__PRELOADED_STATE__") !== -1) {
          var preM = code.match(/__PRELOADED_STATE__\s*=\s*(\{[\s\S]*?\})\s*;?(?:\n|$)/);
          if (preM) {
            try {
              var st = JSON.parse(preM[1]);
              var pd = (st.product && st.product.productDetails) || (st.productPage && st.productPage.product) || null;
              if (pd) {
                res.title = res.title || pd.name || pd.title || null;
                res.brand = res.brand || pd.brandName || pd.brand || null;
                res.price = res.price || parsePrice(pd.finalPrice || pd.offerPrice || (pd.price && pd.price.value));
                res.mrp = res.mrp || parsePrice(pd.mrp || (pd.wasPriceData && pd.wasPriceData.value));
                res.sku = res.sku || (pd.sku || pd.code || pd.id ? String(pd.sku || pd.code || pd.id) : null);
                break;
              }
            } catch (_) {}
          }
        }

        // Shopify ShopifyAnalytics.meta.product / var meta = {"product":...}
        if (code.indexOf("ShopifyAnalytics") !== -1 || code.indexOf("meta.product") !== -1) {
          var shopM = code.match(/"product"\s*:\s*(\{"id":[\s\S]*?\}\s*\})/);
          if (shopM) {
            try {
              var sp = JSON.parse(shopM[1]);
              res.brand = res.brand || sp.vendor || null;
              res.sku = res.sku || (sp.id ? String(sp.id) : null);
              if (Array.isArray(sp.variants) && sp.variants[0]) {
                res.title = res.title || sp.variants[0].name || null;
                // Shopify Analytics stores price in paise/cents (divide by 100 when > 100000 and integer)
                var rawP = parseFloat(sp.variants[0].price);
                if (!isNaN(rawP) && rawP > 0) {
                  res.price = rawP > 100000 && rawP % 100 === 0 ? rawP / 100 : rawP;
                }
              }
              break;
            } catch (_) {}
          }
        }
      }
    }
    return res;
  }

  // ─── Mandatory Fees & Live Offer Extraction ───

  var CROSS_SELL_COUPON_BLOCK_RE =
    /\b(?:additional\s+benefits|unlock|air\s*fryer|next\s+purchase|next\s+order|future\s+order|combo|buy\s+together|extra\s+off\s+on\s+select|spotify|youtube|ott|subscription|partner\s+offer|price\s+inclusive|inclusive\s+of\s+(?:cashback|coupon)|already\s+applied|exchange|with\s+this\s+item|frequently\s+bought|add-?on)\b/i;

  function isCrossSellOrInvalidCoupon(text) {
    if (!text) return true;
    var t = String(text).replace(/\s+/g, " ").trim();
    if (t.length < 4 || t.length > 350) return true;
    if (CROSS_SELL_COUPON_BLOCK_RE.test(t)) return true;
    return false;
  }

  function isInsideBlockedPromoSection(el) {
    var cur = el;
    for (var depth = 0; cur && depth < 5; depth++) {
      var heading = qs("h2, h3, h4, [class*='header'], [class*='title']", cur);
      if (heading) {
        var ht = (heading.textContent || "").trim();
        if (/additional\s+benefits|partner\s+offers?|frequently\s+bought|buy\s+together|combo\s+offers?/i.test(ht)) {
          return true;
        }
      }
      cur = cur.parentElement;
    }
    return false;
  }

  function extractAdvertisedLowestPrice(rootEl) {
    var bodyTxt = ((rootEl || document.body) ? ((rootEl || document.body).innerText || (rootEl || document.body).textContent) : "");
    var flatTxt = bodyTxt.replace(/\s+/g, " ").substring(0, 80000);
    var m = flatTxt.match(/(?:lowest\s+price\s+for\s+you|best\s+price\s+for\s+you|buy\s+at)[^₹\d]{0,30}(?:₹|Rs\.?|INR)\s*([\d,]+)/i);
    if (m) return parsePrice(m[1]);
    var m2 = flatTxt.match(/(?:₹|Rs\.?|INR)\s*([\d,]+)\s*(?:lowest\s+price\s+for\s+you|with\s+offers)/i);
    if (m2) return parsePrice(m2[1]);
    return null;
  }

  function extractMandatoryFees(rootEl) {
    var deliveryFee = 0;
    var handlingFee = 0;
    var feeOffers = [];
    var seen = {};
    var rawBody = (rootEl || document.body) ? ((rootEl || document.body).innerText || (rootEl || document.body).textContent || "") : "";
    var bodyTxt = rawBody.replace(/\s+/g, " ").substring(0, 150000);

    // 1. Handling / Packaging / Protect Promise / Offer Handling / Platform Fees (both amount-first AND label-first)
    var handlingSpecs = [
      {
        label: "Protect Promise Fee",
        res: [
          /\+?\s*(?:₹|Rs\.?|INR)\s*([\d,]+)\s*(?:for\s+)?protect\s+promise\s+fee/i,
          /protect\s+promise\s+fee[^₹\d]{0,30}(?:₹|Rs\.?|INR)\s*([\d,]+)/i,
        ],
      },
      {
        label: "Secured Packaging Fee",
        res: [
          /\+?\s*(?:₹|Rs\.?|INR)\s*([\d,]+)\s*(?:for\s+)?secured\s+packaging\s+fee/i,
          /secured\s+packaging\s+fee[^₹\d]{0,30}(?:₹|Rs\.?|INR)\s*([\d,]+)/i,
        ],
      },
      {
        label: "Offer Handling Fee",
        res: [
          /\+?\s*(?:₹|Rs\.?|INR)\s*([\d,]+)\s*(?:for\s+)?offer\s+handling\s+fee/i,
          /offer\s+handling\s+fee[^₹\d]{0,30}(?:₹|Rs\.?|INR)\s*([\d,]+)/i,
        ],
      },
      {
        label: "Platform Fee",
        res: [
          /\+?\s*(?:₹|Rs\.?|INR)\s*([\d,]+)\s*(?:for\s+)?platform\s+fee/i,
          /platform\s+fee[^₹\d]{0,30}(?:₹|Rs\.?|INR)\s*([\d,]+)/i,
        ],
      },
      {
        label: "Handling Fee",
        res: [
          /\+?\s*(?:₹|Rs\.?|INR)\s*([\d,]+)\s*(?:for\s+)?(?:payment\s+)?handling\s+fee/i,
          /(?:payment\s+)?handling\s+fee[^₹\d]{0,30}(?:₹|Rs\.?|INR)\s*([\d,]+)/i,
        ],
      },
      {
        label: "Surge / Rain Fee",
        res: [
          /\+?\s*(?:₹|Rs\.?|INR)\s*([\d,]+)\s*(?:for\s+)?(?:surge|rain|high\s+demand)\s+fee/i,
          /(?:surge|rain|high\s+demand)\s+fee[^₹\d]{0,30}(?:₹|Rs\.?|INR)\s*([\d,]+)/i,
        ],
      },
      {
        label: "Small Cart Fee",
        res: [
          /\+?\s*(?:₹|Rs\.?|INR)\s*([\d,]+)\s*(?:for\s+)?small\s+(?:cart|order)\s+fee/i,
          /small\s+(?:cart|order)\s+fee[^₹\d]{0,30}(?:₹|Rs\.?|INR)\s*([\d,]+)/i,
        ],
      },
    ];
    for (var i = 0; i < handlingSpecs.length; i++) {
      if (seen[handlingSpecs[i].label]) continue;
      for (var rIdx = 0; rIdx < handlingSpecs[i].res.length; rIdx++) {
        var m = bodyTxt.match(handlingSpecs[i].res[rIdx]);
        if (m) {
          var val = parsePrice(m[1]);
          if (val && val > 0 && val <= 2000) {
            seen[handlingSpecs[i].label] = true;
            handlingFee += val;
            feeOffers.push({
              title: handlingSpecs[i].label,
              offer_type: "fee",
              raw_text: m[0].replace(/\s+/g, " ").trim().substring(0, 200),
              source: "live_page",
              conditions: "Mandatory fee charged at checkout",
              payment_type: "fee",
              discount_inr: -val,
            });
            break;
          }
        }
      }
    }

    // 2. Delivery / Shipping fee (FREE delivery => 0)
    if (!/\bfree\s+delivery\b|\bfree\s+shipping\b/i.test(bodyTxt.substring(0, 15000))) {
      var dm = bodyTxt.match(/(?:delivery|shipping)\s*(?:charge|fee)s?[^₹\d]{0,20}(?:₹|Rs\.?|INR)\s*([\d,]+)/i);
      if (dm) {
        var dVal = parsePrice(dm[1]);
        if (dVal && dVal > 0 && dVal <= 2000) {
          deliveryFee = dVal;
          feeOffers.push({
            title: "Delivery Fee",
            offer_type: "fee",
            raw_text: dm[0].replace(/\s+/g, " ").trim().substring(0, 200),
            source: "live_page",
            conditions: "Delivery charge shown on page",
            payment_type: "fee",
            discount_inr: -dVal,
          });
        }
      }
    }

    return { deliveryFee: deliveryFee, handlingFee: handlingFee, feeOffers: feeOffers };
  }

  function findTextMatching(regex, maxResults, skipBlockedPromo) {
    maxResults = maxResults || 12;
    var results = [];
    if (!document.body) return results;
    var walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, null, false);
    var node;
    while ((node = walker.nextNode())) {
      if (regex.test(node.textContent)) {
        var parent = node.parentElement;
        if (parent) {
          if (skipBlockedPromo && isInsideBlockedPromoSection(parent)) continue;
          var container = parent.closest("li") || parent.closest("div") || parent;
          var t = container.textContent.replace(/\s+/g, " ").trim();
          if (t.length > 12 && t.length < 450 && results.indexOf(t) === -1) {
            results.push(t);
          }
        }
      }
      if (results.length >= maxResults) break;
    }
    return results;
  }

  var BANK_OFFER_SIGNAL_RE =
    /\b(?:hdfc|icici|sbi|axis|amex|american\s+express|kotak|onecard|one\s+card|idfc|hsbc|rbl|bob|bank\s+of\s+baroda|federal|indusind|yes\s+bank|rupay|bank\s*offer|instant\s+discount|wow\s+deal|cashback|no\s+cost\s+emi|upi|google\s*pay|gpay|phonepe|paytm|cred|super\.money|bhim)\b/i;
  var OFFER_AMOUNT_SIGNAL_RE = /(?:₹|Rs\.?|INR)\s*[\d,]+|\d+(?:\.\d+)?\s*%/i;

  function parseStructuredOfferMeta(rawLine) {
    var line = String(rawLine || "").replace(/\s+/g, " ").trim();
    var bankM = line.match(
      /\b(flipkart\s+axis(?:\s+bank)?|flipkart\s+sbi|amazon\s+pay\s+icici|google\s*pay|gpay|phonepe|paytm|cred|super\.money|bhim|flipkart\s+upi|hdfc(?:\s+bank)?|icici(?:\s+bank)?|sbi(?:\s+card|\s+bank)?|axis(?:\s+bank)?|kotak(?:\s+bank)?|amex|american\s+express|onecard|idfc|hsbc|rbl|bob|indusind|yes\s+bank|federal|rupay|upi)\b/i
    );
    var low = line.toLowerCase();
    var paymentType = "bank";
    if (/upi|google\s*pay|gpay|phonepe|paytm|cred|super\.money|bhim/.test(low)) paymentType = "upi";
    else if (/no\s+cost\s+emi|\bemi\b/.test(low) && !/non-emi/.test(low)) paymentType = "emi";
    else if (/debit\s*card/.test(low) && !/credit\s*card/.test(low)) paymentType = "debit_card";
    else if (/credit\s*card/.test(low)) paymentType = "credit_card";

    var minSpend = null;
    var minM = line.match(/(?:min(?:imum)?\s*(?:purchase|spend|order|txn|transaction)(?:\s+value|\s+amount|\s+of)?|orders?\s+above|on\s+orders?\s+of)\s*(?:₹|Rs\.?|INR)?\s*([\d,]+)/i);
    if (minM) minSpend = parsePrice(minM[1]);

    var discInr = null;
    // Strip min spend before pulling discount amount
    var noMin = line.replace(/(?:min(?:imum)?\s*(?:purchase|spend|order|txn|transaction)[^₹\d]{0,20}|orders?\s+above\s*)(?:₹|Rs\.?|INR)?\s*[\d,]+/gi, "");
    var pctM = noMin.match(/(\d+(?:\.\d+)?)\s*%\s*(?:instant\s+)?(?:discount|off|cashback|back)/i);
    var capM = noMin.match(/(?:up\s*to|upto|max(?:imum)?(?:\s+discount)?)\s*(?:₹|Rs\.?|INR)\s*([\d,]+)/i);
    var amtM = noMin.match(/(?:₹|Rs\.?|INR)\s*([\d,]+)/i);
    if (amtM) discInr = parsePrice(amtM[1]);

    var hasUpto = /\b(?:up\s*to|upto)\b/i.test(low);
    var hasFlat = /\bflat\b/i.test(low);
    var isTeaser =
      /\b(?:(?:up\s*to|upto)\b.*?\b(?:select\s+(?:credit|debit|bank)?\s*cards?|all\s+banks?|\d+\s+offers?|bank\s+offers?|more\s+offers?)|\d+\s+(?:bank\s+)?offers?\s+available)\b/i.test(line) ||
      (!bankM && hasUpto) ||
      (hasUpto && !pctM && !hasFlat && !minSpend);
    var isNonItem = CROSS_SELL_COUPON_BLOCK_RE.test(line) || /\b(?:gst\s+invoice|business\s+purchase)\b/i.test(line);
    var emiOnly = paymentType === "emi";
    var discountType = isTeaser ? "teaser" : (pctM ? "percentage" : (/cashback/i.test(low) && !/instant\s+discount/i.test(low) ? "cashback" : (emiOnly ? "emi" : "flat")));
    var discountVal = pctM ? parseFloat(pctM[1]) : discInr;
    var maxCap = capM ? parsePrice(capM[1]) : null;
    var issuerName = bankM ? bankM[1].replace(/\s+/g, " ").trim() : null;

    return {
      bank_or_app: issuerName,
      issuer_or_app: issuerName,
      payment_type: paymentType,
      payment_channel: paymentType,
      discount_type: discountType,
      discount_value: discountVal,
      discount_inr: discInr,
      max_cap: maxCap,
      min_spend: minSpend,
      emi_only: emiOnly,
      is_teaser_summary: isTeaser,
      is_non_item_promo: isNonItem,
      raw_source_text: line,
    };
  }

  function cleanSingleOfferTileText(el) {
    if (!el) return "";
    // Concatenate visible child text nodes with spaces + bank logo img[alt] (handles Flipkart multi-node WOW DEAL tiles)
    var text = (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim();
    var imgs = qsa("img[alt]", el);
    for (var i = 0; i < imgs.length; i++) {
      var alt = (imgs[i].getAttribute("alt") || "").trim();
      if (alt && BANK_OFFER_SIGNAL_RE.test(alt) && text.toLowerCase().indexOf(alt.toLowerCase()) === -1) {
        text = text + " " + alt;
      }
    }
    text = text.replace(/\s*(?:see\s+details|view\s+plans|t&c|terms\s+&\s+conditions|apply|\d+\s+offers?\s*[>›]?)\s*$/gi, "").trim();
    return text;
  }

  function pushCleanOfferLines(rawText, out, maxCount) {
    if (!rawText) return;
    var limit = maxCount || 15;
    var normalizedWhole = String(rawText).replace(/\s+/g, " ").trim();
    normalizedWhole = normalizedWhole.replace(/\s*(?:see\s+details|view\s+plans|t&c|terms\s+&\s+conditions|apply|\d+\s+offers?\s*[>›]?)\s*$/gi, "").trim();

    // Strip duplicated half-strings (Amazon DOM often concatenates truncated + full offer text)
    for (var splitLen = Math.min(Math.floor(normalizedWhole.length / 2), 140); splitLen >= 22; splitLen--) {
      var pref = normalizedWhole.slice(0, splitLen).trim();
      if (pref.length >= 22 && normalizedWhole.indexOf(pref, splitLen - 2) !== -1) {
        normalizedWhole = pref;
        break;
      }
    }

    // If the whole tile is already a compact single offer (e.g. "₹891 off\nHDFC\nCredit Card"),
    // keep it intact as ONE joined string instead of splitting on \n+ and destroying both halves!
    if (
      normalizedWhole.length >= 12 &&
      normalizedWhole.length <= 240 &&
      !CROSS_SELL_COUPON_BLOCK_RE.test(normalizedWhole) &&
      BANK_OFFER_SIGNAL_RE.test(normalizedWhole) &&
      OFFER_AMOUNT_SIGNAL_RE.test(normalizedWhole)
    ) {
      var amountMatches = normalizedWhole.match(/(?:₹|Rs\.?|INR)\s*[\d,]+/g) || [];
      if (amountMatches.length <= 2) {
        if (out.indexOf(normalizedWhole) === -1) {
          out.push(normalizedWhole);
        }
        return;
      }
    }

    var parts = String(rawText)
      .split(/\n+|\s*[•●▪]\s*|\s{3,}|(?<=\.)\s+(?=(?:Flat|Get|Upto|Up\s+to|Extra|Additional|\d+%|HDFC|ICICI|SBI|Axis|Kotak|Amex|OneCard|Bank\s+Offer|Flipkart))/i);
    for (var i = 0; i < parts.length; i++) {
      var line = parts[i].replace(/\s+/g, " ").trim();
      line = line.replace(/\s*(?:see\s+details|view\s+plans|t&c|terms\s+&\s+conditions|apply|\d+\s+offers?\s*[>›]?)\s*$/gi, "").trim();
      if (line.length < 12 || line.length > 420) continue;
      if (CROSS_SELL_COUPON_BLOCK_RE.test(line)) continue;
      if (!BANK_OFFER_SIGNAL_RE.test(line)) continue;
      if (!OFFER_AMOUNT_SIGNAL_RE.test(line)) continue;
      if (out.indexOf(line) === -1) {
        out.push(line);
        if (out.length >= limit) return;
      }
    }
  }

  function extractMultiNodeOfferTiles(maxCount) {
    var out = [];
    var limit = maxCount || 15;
    if (!document.body) return out;
    var walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, null, false);
    var node;
    var visitedEls = [];
    while ((node = walker.nextNode())) {
      var nt = (node.textContent || "").trim();
      if (!nt || nt.length > 180) continue;
      if (!/(?:₹|Rs\.?|INR)\s*[\d,]+\s*off|instant\s+discount|wow\s+deal|cashback/i.test(nt)) continue;
      var cur = node.parentElement;
      if (!cur || isInsideBlockedPromoSection(cur)) continue;
      // Walk up 1..4 levels to find the offer tile holding BOTH the ₹ amount AND the bank/UPI name
      for (var up = 0; cur && up < 5; up++) {
        if (visitedEls.indexOf(cur) !== -1) break;
        var tileTxt = cleanSingleOfferTileText(cur);
        if (tileTxt.length > 320) break;
        if (
          tileTxt.length >= 12 &&
          BANK_OFFER_SIGNAL_RE.test(tileTxt) &&
          OFFER_AMOUNT_SIGNAL_RE.test(tileTxt) &&
          !CROSS_SELL_COUPON_BLOCK_RE.test(tileTxt)
        ) {
          visitedEls.push(cur);
          if (out.indexOf(tileTxt) === -1) {
            out.push(tileTxt);
          }
          break;
        }
        cur = cur.parentElement;
      }
      if (out.length >= limit) break;
    }
    return out;
  }

  function extractOffersFromSelectors(selectors, maxCount) {
    var out = [];
    var limit = maxCount || 15;
    for (var s = 0; s < selectors.length; s++) {
      var els = qsa(selectors[s]);
      for (var i = 0; i < els.length; i++) {
        var el = els[i];
        if (isInsideBlockedPromoSection(el)) continue;
        var txtVal = cleanSingleOfferTileText(el);
        if (txtVal.length > 320) {
          var children = qsa("li, p, .a-truncate-full, .a-list-item, [class*='offer']", el);
          for (var c = 0; c < children.length; c++) {
            if (isInsideBlockedPromoSection(children[c])) continue;
            pushCleanOfferLines(cleanSingleOfferTileText(children[c]), out, limit);
            if (out.length >= limit) return out;
          }
        } else {
          pushCleanOfferLines(txtVal, out, limit);
          if (out.length >= limit) return out;
        }
      }
    }
    return out;
  }

  function collectLiveOffers(bankOffers, coupons, feeOffers) {
    var live = [];
    var seen = {};
    function pushOffer(title, type, raw, cond, extra) {
      var key = raw.substring(0, 120);
      if (seen[key]) return;
      seen[key] = true;
      var item = {
        title: title.substring(0, 80),
        offer_type: type,
        raw_text: raw.substring(0, 600),
        source: "live_page",
        conditions: cond || "",
      };
      if (extra) {
        if (extra.bank_or_app) item.bank_or_app = extra.bank_or_app;
        if (extra.issuer_or_app) item.issuer_or_app = extra.issuer_or_app;
        if (extra.payment_type) item.payment_type = extra.payment_type;
        if (extra.payment_channel) item.payment_channel = extra.payment_channel;
        if (extra.discount_type) item.discount_type = extra.discount_type;
        if (extra.discount_value != null) item.discount_value = extra.discount_value;
        if (extra.discount_inr != null) item.discount_inr = extra.discount_inr;
        if (extra.max_cap != null) item.max_cap = extra.max_cap;
        if (extra.min_spend != null) item.min_spend = extra.min_spend;
        if (extra.emi_only != null) item.emi_only = extra.emi_only;
        if (extra.is_teaser_summary != null) item.is_teaser_summary = extra.is_teaser_summary;
        if (extra.is_non_item_promo != null) item.is_non_item_promo = extra.is_non_item_promo;
        if (extra.raw_source_text) item.raw_source_text = extra.raw_source_text;
        if (extra.coupon_scope) item.coupon_scope = extra.coupon_scope;
      }
      live.push(item);
    }
    (bankOffers || []).forEach(function (bo) {
      var meta = parseStructuredOfferMeta(bo);
      var type =
        meta.payment_type === "upi"
          ? "upi"
          : meta.payment_type === "emi"
          ? "emi"
          : /cashback/i.test(bo)
          ? "cashback"
          : "bank";
      pushOffer(bo.split("\n")[0], type, bo, "", meta);
    });
    (coupons || []).forEach(function (co) {
      if (isCrossSellOrInvalidCoupon(co)) return;
      pushOffer("Page Coupon", "coupon", co, "Apply coupon on page/checkout", {
        payment_type: "coupon",
        coupon_scope: "current_item_coupon",
      });
    });
    (feeOffers || []).forEach(function (fo) {
      pushOffer(fo.title, "fee", fo.raw_text, fo.conditions, {
        payment_type: "fee",
        discount_inr: fo.discount_inr,
      });
    });
    return live;
  }

  // ─── Retailer Detection ──────────────────

  function detectRetailer() {
    var h = window.location.hostname.toLowerCase();
    var p = (window.location.pathname || "").toLowerCase();
    if (h.indexOf("blinkit.com") !== -1) return "blinkit";
    if (h.indexOf("zeptonow.com") !== -1 || h.indexOf("zepto.com") !== -1) return "zepto";
    if (h.indexOf("swiggy.com") !== -1 && p.indexOf("instamart") !== -1) return "instamart";
    if (h.indexOf("bigbasket.com") !== -1) return "bigbasket_now";
    if (h.indexOf("amazon.in") !== -1) return "amazon_in";
    if (h.indexOf("flipkart.com") !== -1) return "flipkart";
    if (h.indexOf("croma.com") !== -1) return "croma";
    if (h.indexOf("reliancedigital.in") !== -1) return "reliance_digital";
    if (h.indexOf("vijaysales.com") !== -1) return "vijaysales";
    if (h.indexOf("tatacliq.com") !== -1) return "tatacliq";
    if (h.indexOf("jiomart.com") !== -1) return "jiomart";
    if (h.indexOf("myntra.com") !== -1) return "myntra";
    if (h.indexOf("ajio.com") !== -1) return "ajio";
    if (h.indexOf("nykaa.com") !== -1) return "nykaa";
    if (h.indexOf("meesho.com") !== -1) return "meesho";
    if (h.indexOf("snapdeal.com") !== -1) return "snapdeal";
    if (h.indexOf("pepperfry.com") !== -1) return "pepperfry";
    if (h.indexOf("lenskart.com") !== -1) return "lenskart";
    if (h.indexOf("boat-lifestyle.com") !== -1) return "boat";
    if (h.indexOf("lg.com") !== -1) return "lg_official";
    if (h.indexOf("samsung.com") !== -1) return "samsung_official";
    if (h.indexOf("apple.com") !== -1) return "apple_official";
    if (h.indexOf("sony.co.in") !== -1) return "sony_official";
    if (h.indexOf("nike.com") !== -1) return "nike_official";
    if (h.indexOf("adidas.co.in") !== -1) return "adidas_official";
    return h.replace(/^www\./, "").replace(/[^a-z0-9]/g, "_").substring(0, 20) || "generic";
  }

  function computeUnitPrice(sellingPrice, text) {
    if (!sellingPrice || sellingPrice <= 0 || !text) return null;
    var s = String(text);
    if (/\b\d+\s*(?:GB|TB)\b/i.test(s)) return null; // a phone or laptop: "5G" is its network, "1.4 kg" its own weight
    var m = s.match(/\b(?![2-6]G\b)(\d+(?:\.\d+)?)\s*(kg|kilograms?|g|gm|gms|grams?|l|ltr|litres?|liters?|ml)\b/i);
    if (m) {
      var qty = parseFloat(m[1]);
      var u = m[2].toLowerCase();
      var many = s.slice(0, m.index).match(/(\d{1,2})\s*[x×]\s*$/i);
      if (many) {
        qty = qty * parseInt(many[1], 10); // "4 x 70 g" is 280 g
        m = [m[0], String(qty), m[2]];
      }
      if (qty > 0) {
        if (u.indexOf("k") === 0) {
          var p100g = Math.round((sellingPrice / (qty * 1000)) * 100 * 10) / 10;
          return { pack_size: m[1] + " " + m[2], unit_price_inr: p100g, unit_price_label: "₹" + p100g + "/100g" };
        }
        if (u.indexOf("g") === 0) {
          var pg = Math.round((sellingPrice / qty) * 100 * 10) / 10;
          return { pack_size: m[1] + " " + m[2], unit_price_inr: pg, unit_price_label: "₹" + pg + "/100g" };
        }
        if (u.indexOf("l") === 0) {
          var p100ml = Math.round((sellingPrice / (qty * 1000)) * 100 * 10) / 10;
          return { pack_size: m[1] + " " + m[2], unit_price_inr: p100ml, unit_price_label: "₹" + p100ml + "/100ml" };
        }
        if (u === "ml") {
          var pml = Math.round((sellingPrice / qty) * 100 * 10) / 10;
          return { pack_size: m[1] + " " + m[2], unit_price_inr: pml, unit_price_label: "₹" + pml + "/100ml" };
        }
      }
    }
    var cm = s.match(/\b(?:pack\s+of\s+(\d+)|(\d+)\s*(?:pcs|pieces|units|tabs|capsules|sachets))\b/i);
    if (cm) {
      var cnt = parseInt(cm[1] || cm[2], 10);
      if (cnt > 0) {
        var pu = Math.round((sellingPrice / cnt) * 10) / 10;
        return { pack_size: cnt + " units", unit_price_inr: pu, unit_price_label: "₹" + pu + "/unit" };
      }
    }
    return null;
  }

  function extractQuickCommerce(retailer) {
    var data = extractUniversal(retailer);
    var bodyHead = ((document.body && (document.body.innerText || document.body.textContent)) || "").replace(/\s+/g, " ").substring(0, 15000);
    var etaM = bodyHead.match(/\b(\d{1,2}\s*(?:mins?|minutes?))\b/i);
    var eta = etaM ? etaM[1].toLowerCase() : "";
    var packEl = txt("[data-testid*='pack'], [class*='unit'], [class*='weight'], [class*='pack-size']");
    var up = computeUnitPrice(data.listed_price, data.title) || computeUnitPrice(data.listed_price, nearbyPack()) || computeUnitPrice(data.listed_price, packEl);
    data.variant_specs = data.variant_specs || {};
    data.variant_specs.is_quick_commerce = true;
    data.variant_specs.eta = eta;
    if (up) {
      data.variant_specs.pack_size = up.pack_size;
      data.variant_specs.unit_price_inr = up.unit_price_inr;
      data.variant_specs.unit_price_label = up.unit_price_label;
    }
    return data;
  }

  // ─── Amazon.in Extractor ─────────────────

  function extractAmazon() {
    var jsonld = getJsonLd();
    var title = txt("#productTitle") || (jsonld && jsonld.name) || metaContent("og:title") || "";
    var asinMatch = window.location.pathname.match(/\/(?:dp|gp\/product)\/([A-Z0-9]{10})/);
    var asinInput = qs('input[name="ASIN"]');
    var sku = asinMatch ? asinMatch[1] : (asinInput && asinInput.value) ? asinInput.value : "UNKNOWN";

    // Only the product's own price box. The page also prices plans, accessories and other products.
    var shownPrice =
      parsePrice(txt("#corePriceDisplay_desktop_feature_div .priceToPay .a-offscreen")) ||
      parsePrice(txt("#corePriceDisplay_desktop_feature_div .priceToPay .a-price-whole")) ||
      parsePrice(txt("#corePriceDisplay_mobile_feature_div .priceToPay .a-offscreen")) ||
      parsePrice(txt("#corePriceDisplay_mobile_feature_div .priceToPay .a-price-whole")) ||
      parsePrice(txt("#corePrice_feature_div .a-price .a-offscreen")) ||
      parsePrice(txt("#corePrice_desktop .a-price .a-offscreen")) ||
      parsePrice(txt("#priceblock_ourprice")) ||
      parsePrice(txt("#priceblock_dealprice"));
    // What the page puts in the cart. The two agree on a normal page.
    var cartPrice =
      parsePrice((qs("#twister-plus-price-data-price") || {}).value) ||
      parsePrice((qs('input[name="items[0.base][customerVisiblePrice][amount]"]') || {}).value);
    var listedPrice = shownPrice || cartPrice;
    if (shownPrice && cartPrice && (shownPrice / cartPrice < 0.5 || shownPrice / cartPrice > 2)) listedPrice = cartPrice;

    var mrp =
      parsePrice(txt(".basisPrice .a-offscreen")) ||
      parsePrice(txt(".a-price.a-text-price .a-offscreen"));

    var availText = (txt("#availability") || "").toLowerCase();
    var inStock = availText.indexOf("unavailable") === -1 && availText.indexOf("out of stock") === -1;

    // Strictly Buy Box scoped seller
    var rawSeller =
      txt("#sellerProfileTriggerId") ||
      txt("#merchant-info a") ||
      txt("#tabular-buybox .tabular-buybox-text[tabular-attribute-name='Sold by'] a") ||
      txt("#tabular-buybox .tabular-buybox-text[tabular-attribute-name='Sold by']") ||
      null;
    if (!rawSeller) {
      var mi = qs("#merchant-info");
      if (mi) {
        var m = mi.textContent.match(/sold\s+by\s+(.+?)(?:\.|\sand\s|$)/i);
        if (m) rawSeller = m[1].trim();
      }
    }
    if (!rawSeller) {
      rawSeller = txt('#merchantInfoFeature_feature_div .offer-display-feature-text-message') ||
        txt('[offer-display-feature-name="desktop-merchant-info"].offer-display-feature-text') ||
        ((((qs("#desktop_buybox") || qs("#buybox") || qs("#buyBoxAccordion") || {}).innerText || "").match(/Sold by\s*:?\s*\n?\s*([^\n]{2,70})/i) || [])[1] || null);
    }
    var sellerName = sanitizeSeller(rawSeller, "amazon_in");
    var brand = extractCleanBrand(txt("#bylineInfo"), title, jsonld && jsonld.brand);

    // Live On-Page Bank, Cashback, EMI & Side-Sheet Offers
    var bankOffers = extractOffersFromSelectors([
      "#itembox-InstantBankDiscount .a-truncate-full",
      "#itembox-InstantBankDiscount .offers-items-content",
      "#itembox-InstantBankDiscount",
      "#vsxoffers_feature_div .a-truncate-full",
      "#vsxoffers_feature_div .vsx-offers-desktop-lv__item",
      "#vsxoffers_feature_div .offers-items-content",
      "#itembox-Cashback .a-truncate-full",
      "#itembox-Cashback",
      "#itembox-NoCostEmi .a-truncate-full",
      "#itembox-NoCostEmi",
      "#instantBankDiscount_feature_div",
      "#soWidget_feature_div .a-truncate-full",
      "#offerDisplayGroups .a-list-item",
      "#sopp_feature_div .a-list-item",
      "#all-offers-display .a-section",
      ".a-popover-content .a-list-item",
      "[id*='InstantBankDiscount']",
    ], 15);
    if (bankOffers.length < 3) {
      findTextMatching(/(?:HDFC|ICICI|SBI|Axis|Amex|Kotak|OneCard|Instant\s+Discount|Bank\s+Offer|Cashback)/i, 12).forEach(function (t) {
        pushCleanOfferLines(t, bankOffers, 15);
      });
    }

    var coupons = [];
    var couponEl = qs("#couponBadgeRegularVpc, #vpcButton, label[for*='coupon']");
    if (couponEl) {
      var ct = couponEl.textContent.replace(/\s+/g, " ").trim();
      if (ct.length > 3) coupons.push(ct.substring(0, 400));
    }

    var exchangeOffers = [];
    var exEl = qs("#exchange-device-title, #tradeInButton_feature_div");
    if (exEl) exchangeOffers.push(exEl.textContent.replace(/\s+/g, " ").trim().substring(0, 400));

    var fees = extractMandatoryFees(qs("#desktop_buybox") || document.body);
    var liveOffers = collectLiveOffers(bankOffers, coupons, fees.feeOffers);

    var fulfillment = txt("#fulfillerInfo_feature_div") || txt("#tabular-buybox-truncate-0") || "";
    var returnPolicy = txt("#productSupportAndReturnPolicy-feature_div") || "";
    var warrantyNotes = txt("[data-feature-name='warranty']") || "";

    var sellers = sellerName ? [{
      seller_name: sellerName,
      price: listedPrice,
      rating: null,
      review_count: null,
      fulfillment: fulfillment.substring(0, 80),
      return_policy: returnPolicy.substring(0, 100),
      warranty_notes: warrantyNotes.substring(0, 100),
      is_buy_box_winner: true,
    }] : [];

    var specs = {};
    qsa("#feature-bullets .a-list-item").forEach(function (li) {
      var t = li.textContent.trim();
      var ramM = t.match(/(\d+)\s*GB\s*RAM/i);
      if (ramM) specs.ram_gb = parseInt(ramM[1], 10);
      var storM = t.match(/(\d+)\s*(?:GB|TB)\s*(?:ROM|Storage|SSD)/i);
      if (storM) specs.storage_gb = parseInt(storM[1], 10) * (/tb/i.test(storM[0]) ? 1024 : 1);
    });

    var delivEl = qs("#mir-layout-DELIVERY_BLOCK-slot-PRIMARY_DELIVERY_MESSAGE_LARGE span[data-csa-c-delivery-time]") ||
      qs("#mir-layout-DELIVERY_BLOCK-slot-PRIMARY_DELIVERY_MESSAGE_LARGE .a-text-bold") ||
      qs("#mir-layout-DELIVERY_BLOCK .a-text-bold") ||
      qs("#deliveryBlockMessage .a-text-bold");
    var deliveryEstimate = delivEl
      ? ((delivEl.getAttribute && delivEl.getAttribute("data-csa-c-delivery-time")) || delivEl.textContent || "").replace(/\s+/g, " ").trim()
      : null;
    if (deliveryEstimate && deliveryEstimate.length > 60) deliveryEstimate = deliveryEstimate.slice(0, 60);

    var sideSheets = [];
    qsa("[id^='itembox-'] [data-side-sheet]").forEach(function (el) {
      try {
        var parsed = JSON.parse(el.getAttribute("data-side-sheet") || "");
        if (parsed && parsed.contentId) sideSheets.push(parsed);
      } catch (_) {}
    });

    return {
      title: title,
      sku: sku,
      brand: brand,
      listed_price: listedPrice,
      mrp: mrp,
      in_stock: inStock,
      delivery_estimate: deliveryEstimate || null,
      seller_name: sellerName,
      seller_rating: null,
      sellers: sellers,
      raw_bank_offers: bankOffers.slice(0, 12),
      raw_coupons: coupons,
      raw_exchange_offers: exchangeOffers,
      raw_live_offers: liveOffers,
      offer_sidesheet_tokens: sideSheets,
      delivery_fee: fees.deliveryFee,
      handling_fee: fees.handlingFee,
      variant_specs: specs,
    };
  }

  // ─── Flipkart Extractor ──────────────────

  function extractFlipkart() {
    var jsonld = getJsonLd();
    var title = (jsonld && jsonld.name) || txt("span.VU-ZEz") || txt("h1.yhB1nd") || txt("h1") || metaContent("og:title") || "";

    var sku = "UNKNOWN";
    var pidMatch = window.location.search.match(/pid=([A-Z0-9]+)/i);
    if (pidMatch) sku = pidMatch[1];
    else {
      var pm = window.location.pathname.match(/\/p\/(itm[a-z0-9]+)/i);
      if (pm) sku = pm[1];
    }

    var listedPrice = null;
    if (jsonld && jsonld.offers) {
      var off = Array.isArray(jsonld.offers) ? jsonld.offers[0] : jsonld.offers;
      listedPrice = parsePrice(off && off.price);
    }
    if (!listedPrice) {
      listedPrice =
        parsePrice(txt("div.Nx9bqj.CxhGGd")) ||
        parsePrice(txt("div.Nx9bqj")) ||
        parsePrice(txt("div._30jeq3._16Jk6d")) ||
        parsePrice(txt("div._30jeq3"));
    }
    var mrp = parsePrice(txt("div.yRaY8j")) || parsePrice(txt("div._3I9_wc"));

    var inStock = true;
    if (jsonld && jsonld.offers) {
      var avail = (Array.isArray(jsonld.offers) ? jsonld.offers[0] : jsonld.offers).availability || "";
      if (/outofstock/i.test(avail)) inStock = false;
    }
    if (/currently\s+unavailable|sold\s+out/i.test(document.body.textContent.substring(0, 4000))) {
      inStock = false;
    }

    var brand = extractCleanBrand(null, title, jsonld && jsonld.brand);

    // Strictly Buy Box scoped seller — NEVER pick nav bar "Become a Seller"
    var sellerBox = qs("#sellerName") || qs("div._1RLviY") || qs("[id*='sellerName']");
    var rawSeller = sellerBox ? (txt("span span", sellerBox) || txt("span", sellerBox) || sellerBox.textContent) : null;
    var sellerName = sanitizeSeller(rawSeller, "flipkart");
    var sellerRating = sellerBox ? parsePrice(txt(".XQDdHH, ._3LWZlK", sellerBox)) : null;
    if (!sellerName) {  // its class names change often; the words around the name do not
      var lines = textFromTitle(14000).split(/\n+/).map(function (l) { return l.trim(); }).filter(Boolean);
      for (var li = 0; li < lines.length - 1 && !sellerName; li++) {
        var one = lines[li].match(/^(?:Sold by|Seller)\s*:?\s*(.*)$/i);
        if (!one) continue;
        sellerName = sanitizeSeller(one[1] || lines[li + 1], "flipkart");
        var near = lines.slice(li, li + 4).join(" ").match(/\b([1-5]\.\d)\b/);
        if (sellerName && near) sellerRating = parseFloat(near[1]);
      }
    }

    var bankOffers = extractOffersFromSelectors([
      "li.kF1mHg",
      "li._16eZjr",
      "div.cPHDOP li",
      "[class*='bankOffer'] li",
      "[class*='offer'] li",
      "[class*='wow'] div",
      "[data-testid*='offer']",
    ], 15);
    // Multi-node WOW DEAL / Bank offer tile walker (handles split ₹891 off / HDFC / Credit Card & ₹1,101 off / Google Pay UPI tiles)
    extractMultiNodeOfferTiles(15).forEach(function (t) {
      if (bankOffers.indexOf(t) === -1 && bankOffers.length < 15) {
        bankOffers.push(t);
      }
    });
    if (bankOffers.length < 3) {
      findTextMatching(/Bank\s*Offer|WOW\s*Deal|Apply\s*offers?|Instant\s+Discount|HDFC|ICICI|SBI|Axis|Kotak|Amex|OneCard|UPI|Google\s*Pay|PhonePe/i, 12, true).forEach(function (t) {
        pushCleanOfferLines(t, bankOffers, 15);
      });
    }

    // Strict current-item coupons only — reject cross-sell ("Unlock Air fryer coupon"), partner offers, and "price inclusive of"
    var coupons = findTextMatching(/apply\s+(?:₹|Rs\.?)?\s*[\d,]+\s*coupon|extra\s+(?:₹|Rs\.?)\s*[\d,]+\s+off/i, 4, true).filter(function (c) {
      return !isCrossSellOrInvalidCoupon(c);
    });
    var advertisedLowestPrice = extractAdvertisedLowestPrice(document.body);
    var exchangeOffers = findTextMatching(/exchange/i, 3, true).filter(function (t) { return /₹|Rs/i.test(t); });
    var fees = extractMandatoryFees(document.body);
    var liveOffers = collectLiveOffers(bankOffers, coupons, fees.feeOffers);

    var returnPolicy = txt("li._3XINqE") || "";
    var warrantyNotes = txt("div._3hSWtk") || txt("div._12k-EH") || "";

    var sellers = sellerName ? [{
      seller_name: sellerName,
      price: listedPrice,
      rating: sellerRating,
      review_count: null,
      fulfillment: /assured/i.test(document.body.textContent.substring(0, 5000)) ? "Flipkart Assured" : "",
      return_policy: returnPolicy.substring(0, 100),
      warranty_notes: warrantyNotes.substring(0, 100),
      is_buy_box_winner: true,
    }] : [];

    var fkDeliv = txt("div._3XINqE, div.Y8v7Fl, span.Y8v7Fl") || null;
    if (fkDeliv && fkDeliv.length > 60) fkDeliv = fkDeliv.slice(0, 60);

    return {
      title: title,
      sku: sku,
      brand: brand,
      listed_price: listedPrice,
      mrp: mrp,
      retailer_advertised_lowest_price: advertisedLowestPrice,
      in_stock: inStock,
      delivery_estimate: fkDeliv,
      seller_name: sellerName,
      seller_rating: sellerRating,
      sellers: sellers,
      raw_bank_offers: bankOffers.slice(0, 12),
      raw_coupons: coupons.slice(0, 4),
      raw_exchange_offers: exchangeOffers.slice(0, 3),
      raw_live_offers: liveOffers,
      delivery_fee: fees.deliveryFee,
      handling_fee: fees.handlingFee,
      variant_specs: {},
    };
  }

  // ─── Universal Extractor (Myntra, Ajio, Nykaa, Croma, Reliance, Vijay Sales, Tata CLiQ, JioMart, Shopify, D2C) ───

  function extractUniversal(retailer) {
    var jsonld = getJsonLd();
    var spa = getEmbeddedSpaProduct();

    // Title
    var title =
      (jsonld && jsonld.name) ||
      spa.title ||
      txt("h1.pdp-title") ||
      txt("h1.prod-name") ||
      txt("h1.pd-title") ||
      txt("h1.product-title") ||
      txt("h1") ||
      metaContent("og:title") ||
      document.title ||
      "";
    // Myntra splits brand (h1.pdp-title) and product name (h1.pdp-name)
    if (retailer === "myntra") {
      var mBrand = txt("h1.pdp-title");
      var mName = txt("h1.pdp-name");
      if (mBrand && mName) title = mBrand + " " + mName;
    }

    // SKU
    var sku = (jsonld && (jsonld.sku || jsonld.mpn || jsonld.gtin13)) || spa.sku || "";
    if (!sku) {
      var sm = window.location.pathname.match(/(?:\/p\/|\/product\/|\/products\/|\/p-|\/)(\d{5,14}|[a-zA-Z0-9_-]{6,32})(?:\/buy)?\/?$/i);
      sku = sm ? sm[1] : (window.location.pathname.replace(/[^a-zA-Z0-9]/g, "").slice(-24) || "SKU-WEB");
    }

    // Price
    var listedPrice = null;
    var mrp = null;
    var inStock = true;
    var rawSeller = spa.seller || null;
    var offerPrices = [], pickedPrice = null;

    if (jsonld && jsonld.offers) {
      var offersArr = Array.isArray(jsonld.offers) ? jsonld.offers : [jsonld.offers];
      for (var i = 0; i < offersArr.length; i++) {
        var o = offersArr[i];
        if (!o) continue;
        var op = parsePrice(o.price || o.lowPrice);
        if (op) offerPrices.push(op);
        if (op && (!listedPrice || op < listedPrice)) listedPrice = op;
        var pickedId = (window.location.search.match(/[?&](?:variant|sku|pid|skuId)=([^&]+)/i) || [])[1];
        if (op && pickedId && (String(o.url || "").indexOf(pickedId) !== -1 || String(o.sku || "") === pickedId)) pickedPrice = op;
        var hp = parsePrice(o.highPrice);
        if (hp && (!mrp || hp > mrp)) mrp = hp;
        if (o.availability && /outofstock|soldout/i.test(o.availability)) inStock = false;
        if (o.seller) rawSeller = rawSeller || (typeof o.seller === "object" ? o.seller.name : o.seller);
      }
    }
    if (!listedPrice) listedPrice = spa.price;
    if (!listedPrice) {
      listedPrice =
        parsePrice(metaContent("product:price:amount")) ||
        parsePrice(metaContent("og:price:amount")) ||
        parsePrice(txt(".pdp-price strong")) ||
        parsePrice(txt(".prod-sp")) ||
        parsePrice(txt("span.pdp-price span")) ||
        parsePrice(txt("span.new-price")) ||
        parsePrice(txt("[itemprop='price']")) ||
        parsePrice(txt("[data-testid='price']")) ||
        parsePrice(txt(".offer-price, .selling-price, .product-price, .price-item--sale, .price-item--regular"));
    }
    if (!listedPrice) {
      listedPrice = visiblePrice();
    }
    // One price per size or colour: take the one for the version on screen, not the cheapest
    var picked = pickedOptions();
    if (pickedPrice) listedPrice = pickedPrice;
    else if (Object.keys(picked).length && visiblePrice()) listedPrice = visiblePrice(); // the page's own data stays on its first version
    else if (new Set(offerPrices).size > 1) {
      var seenPrice = visiblePrice();
      if (offerPrices.indexOf(seenPrice) !== -1) listedPrice = seenPrice;
    }

    if (!mrp) {
      mrp =
        spa.mrp ||
        parsePrice(txt(".pdp-mrp s, .pdp-mrp, .prod-cp, .old-price, .mrpPrice, del, s"));
      if (mrp && listedPrice && mrp < listedPrice) mrp = null;
    }

    // Look at the text after the product's heading: menus alone can fill the first screens of the page
    var pageText = document.body.innerText || document.body.textContent || "";
    var h1Text = txt("h1");
    var from = h1Text ? Math.max(0, pageText.indexOf(h1Text)) : 0;
    if (/out\s+of\s+stock|sold\s+out|currently\s+unavailable/i.test(pageText.substring(from, from + 4500))) {
      var hasBuyBtn = !!qsa("button, a").find(function (b) {
        return /add\s+to\s+(bag|cart)|buy\s+now/i.test(b.textContent || "") && !b.disabled;
      });
      if (!hasBuyBtn) inStock = false;
    }

    var brand = extractCleanBrand(
      metaContent("product:brand") || txt(".pdp-title, .brand-name, [itemprop='brand']") || spa.brand,
      title,
      jsonld && jsonld.brand
    );

    // Scoped seller (never UI nav)
    if (!rawSeller) {
      if (retailer === "croma") rawSeller = "Croma - A Tata Enterprise";
      else if (retailer === "reliance_digital") rawSeller = "Reliance Retail Limited";
      else if (retailer === "vijaysales") rawSeller = "Vijay Sales";
      else if (retailer === "jiomart") {
        var jmHtml = document.documentElement ? document.documentElement.innerHTML : "";
        var jmM = jmHtml.match(/"seller-name"\s*:\s*"([^"]{2,120})"/);
        rawSeller = jmM ? jmM[1].trim() : txt(".supplier-productSellerName, .seller-name, [itemprop='seller']");
      }
      else {
        rawSeller = txt(".supplier-productSellerName, .seller-name, [itemprop='seller']");
      }
    }
    var sellerName = sanitizeSeller(rawSeller, retailer);

    var bankOffers = extractOffersFromSelectors([
      ".pdp-offers-offer",
      ".pdp-offers-container li",
      ".bank-offers li",
      ".offers-list li",
      ".offer-card",
      "[class*='bank-offer']",
      "[class*='offer-item']",
      "[class*='offerCard']",
      "[data-testid*='offer']",
    ], 15);
    if (bankOffers.length < 3) {
      findTextMatching(/Bank\s*Offer|Instant\s+Discount|Cashback|No\s+Cost\s+EMI|UPI\s+Offer|HDFC|ICICI|SBI|Axis|Kotak|Amex|OneCard/i, 12).forEach(function (t) {
        pushCleanOfferLines(t, bankOffers, 15);
      });
    }
    var coupons = findTextMatching(/apply\s+(?:₹|Rs\.?)?\s*[\d,]+\s*coupon|promo\s*code|use\s+code/i, 4, true).filter(function (c) {
      return !isCrossSellOrInvalidCoupon(c);
    });
    var advertisedLowestPrice = extractAdvertisedLowestPrice(document.body);
    var fees = extractMandatoryFees(document.body);
    var liveOffers = collectLiveOffers(bankOffers, coupons, fees.feeOffers);

    var sellers = sellerName ? [{
      seller_name: sellerName,
      price: listedPrice,
      rating: null,
      review_count: null,
      fulfillment: "",
      return_policy: "",
      warranty_notes: "",
      is_buy_box_winner: true,
    }] : [];

    return {
      title: title.replace(/\s+/g, " ").trim().substring(0, 300),
      sku: String(sku).substring(0, 64),
      brand: brand,
      listed_price: listedPrice,
      mrp: mrp,
      retailer_advertised_lowest_price: advertisedLowestPrice,
      in_stock: inStock,
      seller_name: sellerName,
      seller_rating: null,
      sellers: sellers,
      raw_bank_offers: bankOffers.slice(0, 12),
      raw_coupons: coupons.slice(0, 4),
      raw_exchange_offers: [],
      raw_live_offers: liveOffers,
      delivery_fee: fees.deliveryFee,
      handling_fee: fees.handlingFee,
      variant_specs: {},
      picked: picked,
    };
  }

  // ─── Selected Variant Capture (Source.DOM_SELECTED / URL_PARAM / HYDRATION) ───

  function isUnselectedPlaceholder(val) {
    if (!val) return true;
    var s = String(val).replace(/\s+/g, " ").trim().toLowerCase();
    return (
      !s ||
      s === "select" ||
      s === "select size" ||
      s === "select color" ||
      s === "select colour" ||
      s === "choose an option" ||
      s === "none"
    );
  }

  function extractSelectedVariantAttrs(retailer, title) {
    var selected = {};
    var specs = {};

    // 1. URL query parameters (variant, pid, color, size)
    var search = window.location.search || "";
    var varMatch = search.match(/[?&]variant=(\d+)/i);
    if (varMatch) specs.url_variant_id = varMatch[1];
    var colorParam = search.match(/[?&](?:color|colour)=([^&]+)/i);
    if (colorParam) {
      var cpVal = decodeURIComponent(colorParam[1].replace(/\+/g, " ")).trim();
      if (!isUnselectedPlaceholder(cpVal)) {
        selected.color = { value: cpVal, source: "url_param", span: colorParam[0] };
        specs.color = cpVal;
      }
    }
    var sizeParam = search.match(/[?&]size=([^&]+)/i);
    if (sizeParam) {
      var spVal = decodeURIComponent(sizeParam[1].replace(/\+/g, " ")).trim();
      if (!isUnselectedPlaceholder(spVal)) {
        selected.size = { value: spVal, source: "url_param", span: sizeParam[0] };
        specs.size = spVal;
      }
    }

    // 2. Amazon DOM selected twister & product overview rows
    if (retailer === "amazon_in") {
      var azColor =
        txt("#inline-twister-expanded-dimension-text-color_name") ||
        txt("#variation_color_name .selection") ||
        txt("tr.po-color td.a-span9 span");
      if (azColor && !isUnselectedPlaceholder(azColor)) {
        selected.color = { value: azColor, source: "dom_selected", span: azColor };
        specs.color = azColor;
      } else if (qs("#variation_color_name, #inline-twister-row-color_name") && !selected.color) {
        selected.color = { value: null, source: "unknown", span: null };
      }

      var azSize =
        txt("#inline-twister-expanded-dimension-text-size_name") ||
        txt("#variation_size_name .selection") ||
        txt("select#native_dropdown_selected_size_name option[selected]") ||
        txt("tr.po-memory_storage_capacity td.a-span9 span") ||
        txt("tr.po-size td.a-span9 span");
      if (azSize && !isUnselectedPlaceholder(azSize)) {
        var azMem = parseMemoryText(azSize);
        if (azMem) {
          if (azMem.ram_gb) {
            specs.ram_gb = azMem.ram_gb;
            selected.ram = { value: azMem.ram_gb + "GB", source: "dom_selected", span: azSize };
          }
          if (azMem.storage_gb) {
            specs.storage_gb = azMem.storage_gb;
            selected.storage = { value: azMem.storage_gb + "GB", source: "dom_selected", span: azSize };
          }
        } else {
          specs.size = azSize;
          selected.size = { value: azSize, source: "dom_selected", span: azSize };
        }
      } else if (qs("#variation_size_name, select#native_dropdown_selected_size_name") && !selected.size && !selected.storage) {
        selected.size = { value: null, source: "unknown", span: null };
      }
    }

    // 3. Flipkart selected swatches & spec tables
    if (retailer === "flipkart") {
      qsa("a._1fGeJ5._2UVyXR, li[id*='swatch-'] a._2UVyXR, [data-testid*='swatch'][aria-selected='true']").forEach(function (el) {
        var sv = (el.textContent || "").replace(/\s+/g, " ").trim();
        if (!sv) return;
        if (/\b(\d+)\s*(GB|TB)\b/i.test(sv)) {
          var sm = sv.match(/(\d+)\s*(GB|TB)/i);
          specs.storage_gb = parseInt(sm[1], 10) * (/tb/i.test(sm[2]) ? 1024 : 1);
          selected.storage = { value: sv, source: "dom_selected", span: sv };
        } else {
          specs.color = sv;
          selected.color = { value: sv, source: "dom_selected", span: sv };
        }
      });
      qsa("table._14cfVK tr, div._3Rrcbo tr").forEach(function (row) {
        var cells = row.querySelectorAll("td, th");
        if (cells.length >= 2) {
          var k = cells[0].textContent.replace(/\s+/g, " ").trim().toLowerCase();
          var v = cells[1].textContent.replace(/\s+/g, " ").trim();
          if (!v) return;
          if ((k === "color" || k === "brand color") && !selected.color) {
            specs.color = v;
            selected.color = { value: v, source: "dom_selected", span: v };
          } else if ((k === "internal storage" || k === "rom") && !selected.storage) {
            selected.storage = { value: v, source: "dom_selected", span: v };
          } else if (k === "ram" && !selected.ram) {
            selected.ram = { value: v, source: "dom_selected", span: v };
          }
        }
      });
    }

    // 4. Universal / Myntra / Ajio / Shopify selected size & color buttons
    var selSizeBtn = qs(
      ".size-buttons-size-button-selected, " +
      "[data-testid*='size'][aria-selected='true'], " +
      "[data-testid*='size'][aria-checked='true'], " +
      ".swatch-element.selected[data-option='size'], " +
      "button.selected[data-size]"
    );
    if (selSizeBtn && !selected.size) {
      var szVal = selSizeBtn.getAttribute("data-size") || selSizeBtn.textContent.replace(/\s+/g, " ").trim();
      if (szVal && !isUnselectedPlaceholder(szVal)) {
        specs.size = szVal;
        selected.size = { value: szVal, source: "dom_selected", span: szVal };
      }
    } else if (qsa(".size-buttons-size-button, [data-testid*='size-btn']").length > 0 && !selected.size) {
      selected.size = { value: null, source: "unknown", span: null };
    }

    var selColorBtn = qs(
      "[data-testid*='color'][aria-selected='true'], " +
      "[data-testid*='color'][aria-checked='true'], " +
      ".swatch-element.selected[data-option='color'], " +
      ".colour-listItem.selected, " +
      "[data-selected-color]"
    );
    if (selColorBtn && !selected.color) {
      var colVal =
        selColorBtn.getAttribute("data-selected-color") ||
        selColorBtn.getAttribute("title") ||
        selColorBtn.textContent.replace(/\s+/g, " ").trim();
      if (colVal && !isUnselectedPlaceholder(colVal)) {
        specs.color = colVal;
        selected.color = { value: colVal, source: "dom_selected", span: colVal };
      }
    }

    specs.selected_attrs = selected;
    return specs;
  }

  // ─── Reusable Entry Point ────────────────

  function extractDOM() {
    var retailer = detectRetailer();
    var data;
    if (retailer === "amazon_in") {
      data = extractAmazon();
    } else if (retailer === "flipkart") {
      data = extractFlipkart();
    } else if (
      retailer === "blinkit" ||
      retailer === "zepto" ||
      retailer === "instamart" ||
      retailer === "bigbasket_now"
    ) {
      data = extractQuickCommerce(retailer);
    } else {
      data = extractUniversal(retailer);
    }

    data.variant_specs = data.variant_specs || {};
    var selSpecs = extractSelectedVariantAttrs(retailer, data.title);
    Object.keys(selSpecs).forEach(function (k) {
      if (selSpecs[k] !== undefined) {
        data.variant_specs[k] = selSpecs[k];
      }
    });

    data.page_reviews = extractPageReviews(getJsonLd());
    data.recent_reviews = ((data.page_reviews && data.page_reviews.reviews) || []).slice(0, 8).map(function (r) { return r.text.slice(0, 400); });

    // "R1 Series Mouse" with "Series: R1" picked is the R1: the name says so from here on
    var picked = data.picked || {};
    delete data.picked;
    var said = " " + data.title.toLowerCase().replace(/[^a-z0-9+]+/g, " ") + " ";
    var named = Object.keys(picked).filter(function (k) { return !/^(?:size|pack)$/.test(k) && !/colou?r|shade/.test(k); }).filter(function (k) {
      var v = " " + picked[k].toLowerCase().replace(/[^a-z0-9+]+/g, " ").trim() + " ";
      return said.indexOf(v) === -1 || /^(?:series|model|style|version|edition|variant)$/.test(k);
    }).map(function (k) { return picked[k]; });
    if (named.length) data.title = (data.title + " (" + named.join(" / ") + ")").substring(0, 300);
    var attrs = (data.variant_specs.selected_attrs = data.variant_specs.selected_attrs || {});
    [["color", picked.color || picked.colour || picked.shade], ["size", picked.size]].forEach(function (x) {
      if (x[1] && !(attrs[x[0]] && attrs[x[0]].value)) {
        attrs[x[0]] = { value: x[1], source: "dom_selected", span: x[1] };
        data.variant_specs[x[0]] = x[1];
      }
    });

    var amazonPhoto = retailer === "amazon_in" && qs("#landingImage, #imgTagWrapperId img, #imgBlkFront");
    if (amazonPhoto) data.image_url = amazonPhoto.getAttribute("data-old-hires") || amazonPhoto.src;
    else if (Object.keys(picked).length) data.image_url = mainPhoto(picked.color || picked.colour || picked.shade);
    if (!/^https:/.test(data.image_url || "")) data.image_url = null;
    var ogImg = metaContent("og:image");
    if (ogImg && !data.image_url) {
      data.image_url = ogImg;
    }
    var up = computeUnitPrice(data.listed_price, data.title);
    if (up && data.variant_specs && !data.variant_specs.unit_price_label) {
      data.variant_specs.pack_size = up.pack_size;
      data.variant_specs.unit_price_inr = up.unit_price_inr;
      data.variant_specs.unit_price_label = up.unit_price_label;
    }

    var liveOffersArr = data.raw_live_offers || [];
    var bankLikeOffers = liveOffersArr.filter(function (o) {
      return o.offer_type === "bank" || o.offer_type === "upi";
    });
    var hasVerifiedGranularOffer = bankLikeOffers.some(function (o) {
      return !o.is_teaser_summary && !o.is_non_item_promo && o.issuer_or_app;
    });
    var hasTeaserSummary = bankLikeOffers.some(function (o) {
      return !!o.is_teaser_summary;
    });
    data.requires_offer_verification = Boolean(hasTeaserSummary && !hasVerifiedGranularOffer);
    data.offer_verification_note = data.requires_offer_verification
      ? "Only collapsed teaser offer banners were exposed on the page. Guaranteed instant discount is kept at ₹0 until offer drawer/T&C eligibility is verified."
      : null;

    data.retailer = retailer;
    data.url = window.location.href;
    data.extracted_at = new Date().toISOString();
    data.source = "extension";
    data.page_pincode = readPagePincode(document);
    return data;
  }

  // The pincode the store page itself shows. Only delivery widgets are read, never the whole page.
  var PINCODE_SELECTORS = [
    "#glow-ingress-line2", "#contextualIngressPtLabel_deliveryShortLine", "input#pincodeInputId",
    'input[placeholder*="incode" i]', 'input[name*="incode" i]', '[class*="delivery-location" i]',
    '[data-testid*="pincode" i]'
  ];
  function validPincode(v) {
    return /^[1-9]\d{5}$/.test(String(v || ""));
  }
  function readPagePincode(doc) {
    for (var i = 0; i < PINCODE_SELECTORS.length; i++) {
      var els = [];
      try { els = Array.from(doc.querySelectorAll(PINCODE_SELECTORS[i])); } catch (_) {}
      for (var j = 0; j < els.length; j++) {
        var m = String(els[j].value || els[j].textContent || "").match(/(?:^|\D)([1-9]\d{2}\s?\d{3})(?!\d)/);
        if (m) return m[1].replace(/\s/g, "");
      }
    }
    return null;
  }
  function pincodeNote(saved, page) {
    if (!validPincode(saved)) return "Set your pincode";
    if (!page) return "Pincode not shown on this page";
    return page === saved ? "Confirmed for your pincode" : "Page used pincode " + page;
  }
  window.OneStopPincode = { valid: validPincode, read: readPagePincode, note: pincodeNote };

  // Expose globally for content_script.js (SPA watcher) and popup scripting calls
  window.OneStopExtractDOM = extractDOM;

  // Android WebView bridge support (no-op in Chrome Extension)
  if (typeof AndroidBridge !== "undefined" && AndroidBridge.onResult) {
    try {
      AndroidBridge.onResult(JSON.stringify(extractDOM()));
    } catch (_) {}
  }
})();
