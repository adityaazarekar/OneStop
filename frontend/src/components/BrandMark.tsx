"use client";

interface BrandMarkProps {
  name: string;
  size?: "sm" | "md" | "lg";
  className?: string;
}

const BRAND_STYLES: Array<{ match: string[]; short: string; bg: string; fg: string }> = [
  // Stores
  { match: ["amazon"], short: "a", bg: "#232F3E", fg: "#FF9900" },
  { match: ["jiomart", "jio mart"], short: "J", bg: "#D71920", fg: "#FFFFFF" },
  { match: ["vijay sales", "vijaysales"], short: "VS", bg: "#D42027", fg: "#FFFFFF" },
  { match: ["flipkart"], short: "F", bg: "#2874F0", fg: "#FFE500" },
  { match: ["reliance"], short: "RD", bg: "#E42529", fg: "#FFFFFF" },
  { match: ["croma"], short: "C", bg: "#0E9F87", fg: "#FFFFFF" },
  { match: ["tata"], short: "T", bg: "#2E1C5B", fg: "#FFFFFF" },
  { match: ["oneplus"], short: "1+", bg: "#EB0028", fg: "#FFFFFF" },
  { match: ["poorvika"], short: "P", bg: "#F47920", fg: "#FFFFFF" },
  { match: ["myntra"], short: "M", bg: "#FF3F6C", fg: "#FFFFFF" },
  { match: ["nykaa"], short: "N", bg: "#FC2779", fg: "#FFFFFF" },
  { match: ["digihaat"], short: "DH", bg: "#0F6C8C", fg: "#FFFFFF" },
  { match: ["swiftronics"], short: "SW", bg: "#374151", fg: "#FFFFFF" },
  // Banks / cards
  { match: ["hdfc"], short: "H", bg: "#004C8F", fg: "#FFFFFF" },
  { match: ["icici"], short: "i", bg: "#B02A30", fg: "#FFFFFF" },
  { match: ["sbi", "state bank"], short: "SB", bg: "#1B66B3", fg: "#FFFFFF" },
  { match: ["axis"], short: "A", bg: "#97144D", fg: "#FFFFFF" },
  { match: ["kotak"], short: "K", bg: "#ED1C24", fg: "#FFFFFF" },
  { match: ["idfc"], short: "ID", bg: "#9B1B30", fg: "#FFFFFF" },
  { match: ["amex", "american express"], short: "AX", bg: "#016FD0", fg: "#FFFFFF" },
  { match: ["yes pop", "yes bank"], short: "Y", bg: "#0055A5", fg: "#FFFFFF" },
  { match: ["indusind", "cred"], short: "IB", bg: "#8A1E2E", fg: "#FFFFFF" },
  { match: ["stanc", "standard chartered"], short: "SC", bg: "#0072AA", fg: "#FFFFFF" },
  { match: ["onecard", "one card"], short: "1C", bg: "#18181B", fg: "#E4E4E7" },
  { match: ["au ixigo", "au bank"], short: "AU", bg: "#6F2C91", fg: "#FFFFFF" },
  { match: ["hsbc"], short: "HB", bg: "#DB0011", fg: "#FFFFFF" },
  { match: ["rbl"], short: "RB", bg: "#2B3C8E", fg: "#FFFFFF" },
  { match: ["bob", "baroda"], short: "BB", bg: "#F26522", fg: "#FFFFFF" },
];

export function BrandMark({ name, size = "md", className = "" }: BrandMarkProps) {
  const low = (name || "").toLowerCase();
  const hit = BRAND_STYLES.find((b) => b.match.some((m) => low.includes(m)));
  const fallback = (name || "?")
    .replace(/[^A-Za-z0-9 ]/g, "")
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((w) => w[0]?.toUpperCase() || "")
    .join("") || "?";

  const dims =
    size === "sm"
      ? "w-6 h-6 text-[10px] rounded-[7px]"
      : size === "lg"
        ? "w-10 h-10 text-[13px] rounded-[11px]"
        : "w-8 h-8 text-[11px] rounded-[9px]";

  return (
    <span
      aria-hidden="true"
      className={`inline-flex items-center justify-center font-bold tracking-tight select-none flex-shrink-0 ${dims} ${className}`}
      style={{
        backgroundColor: hit ? hit.bg : "var(--surface-3)",
        color: hit ? hit.fg : "var(--text)",
      }}
    >
      {hit ? hit.short : fallback}
    </span>
  );
}
