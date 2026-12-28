const retailerSites: Record<string, string> = {
  amazon: "amazon.in", amazonin: "amazon.in", amazonindia: "amazon.in",
  flipkart: "flipkart.com", ajio: "ajio.com", myntra: "myntra.com", croma: "croma.com",
  reliancedigital: "reliancedigital.in", vijaysales: "vijaysales.com", tatacliq: "tatacliq.com",
  jiomart: "jiomart.com", nykaa: "nykaa.com", nykaafashion: "nykaafashion.com",
  poorvika: "poorvika.com", bigbasket: "bigbasket.com", meesho: "meesho.com",
};

function webUrl(value?: string | null) {
  try {
    const url = new URL(value || "");
    if (/^https?:$/.test(url.protocol) && !url.username && !url.password) return url;
  } catch {}
}

const googleHost = (host: string) => /(^|\.)(google\.(?:[a-z]{2,3}|co\.[a-z]{2}|com\.[a-z]{2})|googleadservices\.com|googleusercontent\.com|g\.co|goo\.gl)\.?$/i.test(host);
export const onGoogle = (value?: string | null) => googleHost(webUrl(value)?.hostname || "");

/** Resolve only the shopper's outbound link. The original URL still identifies the price evidence. */
export function storeDestination(value: string, name: string, title = "", reportedDomain?: string | null) {
  const key = name.toLowerCase().replace(/[^a-z0-9]/g, "");
  const known = retailerSites[key] || Object.values(retailerSites).find((site) => site === name.toLowerCase());
  const domain = known || (reportedDomain && /^[a-z0-9-]+(?:\.[a-z0-9-]+)+$/i.test(reportedDomain) && !googleHost(reportedDomain)
    ? reportedDomain.toLowerCase().replace(/^www\./, "") : undefined);
  const belongs = (host: string) => !!domain && (host === domain || host.endsWith("." + domain));
  const url = webUrl(value);
  if (url && !googleHost(url.hostname) && (!domain || belongs(url.hostname))) return { href: url.href, label: "" };
  if (!domain) return { href: undefined, label: "Store link unavailable" };
  if (url && googleHost(url.hostname)) {
    for (const param of ["url", "q", "adurl"]) {
      const direct = webUrl(url.searchParams.get(param));
      if (direct && belongs(direct.hostname)) return { href: direct.href, label: "" };
    }
  }
  const searches: Record<string, string> = {
    "amazon.in": "/s?k=", "flipkart.com": "/search?q=", "ajio.com": "/search/?text=",
    "tatacliq.com": "/search/?searchCategory=all&text=",
  };
  if (title && searches[domain]) return { href: "https://www." + domain + searches[domain] + encodeURIComponent(title), label: "Search store" };
  return { href: "https://" + domain + "/", label: "Visit store" };
}
