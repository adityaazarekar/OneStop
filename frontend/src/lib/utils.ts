export function formatINR(amount: number | null | undefined): string {
  if (amount == null || isNaN(amount)) return "₹0";
  const num = Number(amount);
  const abs = Math.abs(num).toLocaleString("en-IN", {
    maximumFractionDigits: 0,
  });
  return num < 0 ? `−₹${abs}` : `₹${abs}`;
}

export function retailerLabel(retailer: string): string {
  const low = (retailer || "").trim().toLowerCase();
  const map: Record<string, string> = {
    amazon_in: "Amazon.in",
    "amazon india": "Amazon.in",
    amazon: "Amazon.in",
    flipkart: "Flipkart",
    croma: "Croma",
    reliance_digital: "Reliance Digital",
    reliancedigital: "Reliance Digital",
    vijaysales: "Vijay Sales",
    vijay_sales: "Vijay Sales",
    tatacliq: "Tata CLiQ",
    jiomart: "JioMart",
    "93mobiles_com": "93Mobiles",
    swiftronicsinc_com: "Swiftronics",
    bigcmobiles: "BigC Mobiles",
    indiaistore: "India iStore",
    aptronixindia: "Aptronix",
    redingtononline: "Redington Online",
  };
  return (
    map[low] ||
    retailer
      .replace(/_com$/i, "")
      .replace(/_in$/i, "")
      .replace(/_/g, " ")
      .replace(/\b\w/g, (c) => c.toUpperCase())
  );
}

export type SemanticTone = "accent" | "warn" | "danger" | "neutral";

export function trustTone(score: number | null | undefined): {
  tone: SemanticTone;
  label: string;
} {
  if (score === null || score === undefined) return { tone: "neutral", label: "Not enough data" };
  if (score >= 75) return { tone: "accent", label: "Good" };
  if (score >= 45) return { tone: "warn", label: "Moderate" };
  return { tone: "danger", label: "Caution" };
}

export function verdictInfo(verdict: string): {
  tone: SemanticTone;
  label: string;
} {
  switch (verdict) {
    case "BUY_NOW":
      return { tone: "accent", label: "Buy now" };
    case "WAIT":
      return { tone: "warn", label: "Wait" };
    case "OVERPRICED":
      return { tone: "danger", label: "Overpriced" };
    case "FAIR_PRICE":
      return { tone: "neutral", label: "Fair price" };
    case "INSUFFICIENT_HISTORY":
      return { tone: "neutral", label: "Fair price" };
    default:
      return { tone: "neutral", label: verdict.replace(/_/g, " ") };
  }
}
