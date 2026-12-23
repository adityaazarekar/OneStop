"use client";

import { useState } from "react";

interface BrandMarkProps {
  name: string;
  url?: string; // the page this mark stands for
  size?: "sm" | "md" | "lg";
  className?: string;
}

const BRAND_STYLES: Array<{ domain?: string; match: string[]; short: string; bg: string; fg: string }> = [
  // Stores
  { domain: "amazon.in", match: ["amazon"], short: "a", bg: "#232F3E", fg: "#FF9900" },
  { domain: "jiomart.com", match: ["jiomart", "jio mart"], short: "J", bg: "#D71920", fg: "#FFFFFF" },
  { domain: "vijaysales.com", match: ["vijay sales", "vijaysales"], short: "VS", bg: "#D42027", fg: "#FFFFFF" },
  { domain: "flipkart.com", match: ["flipkart"], short: "F", bg: "#2874F0", fg: "#FFE500" },
  { domain: "reliancedigital.in", match: ["reliance"], short: "RD", bg: "#E42529", fg: "#FFFFFF" },
  { domain: "croma.com", match: ["croma"], short: "C", bg: "#0E9F87", fg: "#FFFFFF" },
  { domain: "tatacliq.com", match: ["tata"], short: "T", bg: "#2E1C5B", fg: "#FFFFFF" },
  { domain: "oneplus.in", match: ["oneplus"], short: "1+", bg: "#EB0028", fg: "#FFFFFF" },
  { domain: "poorvika.com", match: ["poorvika"], short: "P", bg: "#F47920", fg: "#FFFFFF" },
  { domain: "myntra.com", match: ["myntra"], short: "M", bg: "#FF3F6C", fg: "#FFFFFF" },
  { domain: "nykaa.com", match: ["nykaa"], short: "N", bg: "#FC2779", fg: "#FFFFFF" },
  { match: ["digihaat"], short: "DH", bg: "#0F6C8C", fg: "#FFFFFF" },
  { match: ["swiftronics"], short: "SW", bg: "#374151", fg: "#FFFFFF" },
  // Banks / cards
  { domain: "hdfcbank.com", match: ["hdfc"], short: "H", bg: "#004C8F", fg: "#FFFFFF" },
  { domain: "icicibank.com", match: ["icici"], short: "i", bg: "#B02A30", fg: "#FFFFFF" },
  { domain: "sbicard.com", match: ["sbi", "state bank"], short: "SB", bg: "#1B66B3", fg: "#FFFFFF" },
  { domain: "axisbank.com", match: ["axis"], short: "A", bg: "#97144D", fg: "#FFFFFF" },
  { domain: "kotak.com", match: ["kotak"], short: "K", bg: "#ED1C24", fg: "#FFFFFF" },
  { domain: "idfcfirstbank.com", match: ["idfc"], short: "ID", bg: "#9B1B30", fg: "#FFFFFF" },
  { domain: "americanexpress.com", match: ["amex", "american express"], short: "AX", bg: "#016FD0", fg: "#FFFFFF" },
  { domain: "yesbank.in", match: ["yes pop", "yes bank"], short: "Y", bg: "#0055A5", fg: "#FFFFFF" },
  { domain: "indusind.com", match: ["indusind"], short: "IB", bg: "#8A1E2E", fg: "#FFFFFF" },
  { domain: "sc.com", match: ["stanc", "standard chartered"], short: "SC", bg: "#0072AA", fg: "#FFFFFF" },
  { domain: "getonecard.app", match: ["onecard", "one card"], short: "1C", bg: "#18181B", fg: "#E4E4E7" },
  { domain: "aubank.in", match: ["au ixigo", "au bank"], short: "AU", bg: "#6F2C91", fg: "#FFFFFF" },
  { domain: "hsbc.co.in", match: ["hsbc"], short: "HB", bg: "#DB0011", fg: "#FFFFFF" },
  { domain: "rblbank.com", match: ["rbl"], short: "RB", bg: "#2B3C8E", fg: "#FFFFFF" },
  { domain: "pnbindia.in", match: ["punjab national", "pnb"], short: "PN", bg: "#A20A3A", fg: "#FFFFFF" },
  { domain: "dbs.com", match: ["dbs"], short: "DB", bg: "#E1251B", fg: "#FFFFFF" },
  { domain: "bobcard.co.in", match: ["bob", "baroda"], short: "BB", bg: "#F26522", fg: "#FFFFFF" },
  // Payment apps and gift card sites
  { domain: "phonepe.com", match: ["phonepe"], short: "Pe", bg: "#5F259F", fg: "#FFFFFF" },
  { domain: "paytm.com", match: ["paytm"], short: "Pt", bg: "#00B9F1", fg: "#FFFFFF" },
  { domain: "pay.google.com", match: ["google pay", "gpay"], short: "G", bg: "#1A73E8", fg: "#FFFFFF" },
  { domain: "cred.club", match: ["cred"], short: "CR", bg: "#0F0F0F", fg: "#FFFFFF" },
  { domain: "mobikwik.com", match: ["mobikwik"], short: "Mk", bg: "#1A4FD6", fg: "#FFFFFF" },
  { domain: "bhimupi.org.in", match: ["bhim", "upi"], short: "UPI", bg: "#0E7A3E", fg: "#FFFFFF" },
  { domain: "gyftr.com", match: ["gyftr"], short: "Gy", bg: "#E4572E", fg: "#FFFFFF" },
  { domain: "meribachat.in", match: ["meribachat"], short: "MB", bg: "#0E7C66", fg: "#FFFFFF" },
  { domain: "buyhatke.com", match: ["buyhatke"], short: "BH", bg: "#F5A623", fg: "#1D1D1F" },
];

const hostOf = (url?: string) => {
  try {
    return new URL(url || "").hostname.replace(/^www\./, "");
  } catch {
    return "";
  }
};

export function BrandMark({ name, url, size = "md", className = "" }: BrandMarkProps) {
  const low = (name || "").toLowerCase();
  const hit = BRAND_STYLES.find((b) => b.match.some((m) => new RegExp(`\\b${m}`).test(low)));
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
        ? "w-11 h-11 text-[14px] rounded-[13px]"
        : "w-9 h-9 text-[12px] rounded-[11px]";

  const host = hostOf(url) || hit?.domain;
  const [icon, setIcon] = useState<"loading" | "ok" | "none">(host ? "loading" : "none");
  const shown = icon === "ok";

  return (
    <span
      aria-hidden="true"
      className={`relative inline-flex shrink-0 select-none items-center justify-center overflow-hidden font-semibold ${dims} ${shown ? "ring-1 ring-black/5" : ""} ${className}`}
      style={shown ? { backgroundColor: "#fff" } : { backgroundColor: hit ? hit.bg : "var(--surface-3)", color: hit ? hit.fg : "var(--text)" }}
    >
      {!shown && (hit ? hit.short : fallback)}
      {icon !== "none" && (
        <img src={`https://www.google.com/s2/favicons?domain=${host}&sz=64`} alt="" loading="lazy" referrerPolicy="no-referrer"
          onLoad={(e) => setIcon(e.currentTarget.naturalWidth >= 24 ? "ok" : "none")} onError={() => setIcon("none")}
          className={`absolute inset-0 h-full w-full object-contain p-[16%] transition-opacity duration-300 ${shown ? "" : "opacity-0"}`} />
      )}
    </span>
  );
}
