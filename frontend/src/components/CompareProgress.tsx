"use client";

import { ChevronDown, RotateCw } from "lucide-react";
import { BrandMark } from "@/components/BrandMark";
import { formatINR } from "@/lib/utils";

export type StoreStatus =
  | "queued"
  | "checking"
  | "found"
  | "out_of_stock"
  | "not_same_model"
  | "different_variant"
  | "unconfirmed"
  | "not_a_store"
  | "no_price"
  | "not_available"
  | "blocked"
  | "open_to_confirm"
  | "listed"
  | "timeout";

export interface StoreProgress {
  domain: string;
  label: string;
  status: StoreStatus;
  terminal_status?: string;
  reason?: string;
  retryable?: boolean;
  price?: number | null;
  quick?: boolean;
}

export type ComparePhase = "idle" | "running" | "late" | "done" | "error"; // late: results shown, slow stores still coming

interface Props {
  phase: ComparePhase;
  stores: StoreProgress[];
  elapsedMs: number;
  onRetry: () => void;
}

const STATUS_TEXT: Record<StoreStatus, string> = {
  queued: "Waiting",
  checking: "Checking",
  found: "Exact match",
  out_of_stock: "Out of stock",
  not_same_model: "Not sold here",
  different_variant: "Other version",
  unconfirmed: "Not confirmed",
  not_a_store: "Not a store",
  no_price: "No price shown",
  not_available: "Not sold here",
  blocked: "Couldn't check",
  open_to_confirm: "Open to confirm",
  listed: "Listed on Google",
  timeout: "Too slow",
};

/** One quiet line while stores are read. Every store and its result is one tap away. */
export function CompareProgress({ phase, stores, elapsedMs, onRetry }: Props) {
  if (phase === "idle") return null;
  const running = phase === "running";
  const settled = stores.filter((s) => s.status !== "queued" && s.status !== "checking");
  const live = phase === "late" && settled.length < stores.length;
  const percent = running ? Math.max(6, (settled.length / (stores.length || 1)) * 100) : 100;
  return (
    <details className="group rounded-[24px] bg-surface shadow-card ring-1 ring-border/70">
      <summary className="flex min-h-[56px] cursor-pointer items-center gap-3 px-5">
        <span className="flex -space-x-2" aria-hidden="true">
          {(running ? stores : settled.filter((s) => s.status === "found")).slice(-5).map((s) => (
            <BrandMark key={`${s.quick}-${s.domain}`} name={s.label} url={`https://${s.domain}`} size="sm" className="rise ring-2 ring-surface" />
          ))}
        </span>
        <span aria-live="polite" className="money min-w-0 flex-1 truncate text-[14px] font-medium">
          {phase === "error" ? "The check was interrupted"
            : running ? (stores.length ? `Checking ${settled.length} of ${stores.length} stores` : "Finding stores")
            : `${settled.length} stores checked${live ? `, ${stores.length - settled.length} to go` : ` in ${(elapsedMs / 1000).toFixed(0)} s`}`}
        </span>
        <ChevronDown className="h-4 w-4 text-muted transition-transform duration-300 group-open:rotate-180" />
      </summary>
      <div className="px-5 pb-5">
        <ul className="grid gap-x-8 sm:grid-cols-2">
          {stores.map((s) => (
            <li key={`${s.quick}-${s.domain}`} className="flex min-h-[40px] items-center gap-2.5 border-b border-border text-[13px]">
              <BrandMark name={s.label} url={`https://${s.domain}`} size="sm" />
              <span className="min-w-0 flex-1 truncate font-medium">{s.label}</span>
              <span className={`money ${s.status === "found" ? "font-semibold text-save" : "text-muted"}`}>{(s.status === "found" || s.status === "listed") && s.price ? formatINR(s.price) : STATUS_TEXT[s.status]}</span>
            </li>
          ))}
        </ul>
        {!running && (
          <button type="button" onClick={(e) => { e.preventDefault(); onRetry(); }} className="press mt-4 inline-flex min-h-[40px] items-center gap-2 rounded-full bg-surface-2 px-4 text-[14px] font-semibold">
            <RotateCw className="h-3.5 w-3.5" /> Check again
          </button>
        )}
      </div>
    </details>
  );
}
