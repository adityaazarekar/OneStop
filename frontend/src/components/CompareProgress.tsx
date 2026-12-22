"use client";

import { useEffect, useState } from "react";
import { Check, ChevronDown, Loader2, Minus, Search } from "lucide-react";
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
  loaded: { store: string; elapsedMs: number | null };
  searchMessage: string;
  storesListed: boolean;
  stores: StoreProgress[];
  elapsedMs: number;
  cheapest: { store: string; price: number } | null;
  onRetry?: () => void;
}

const STATUS_TEXT: Record<StoreStatus, string> = {
  queued: "queued",
  checking: "checking price",
  found: "exact match",
  out_of_stock: "out of stock",
  not_same_model: "not listed / different product",
  different_variant: "close variant",
  unconfirmed: "needs check",
  not_a_store: "price-comparison site, skipped",
  no_price: "couldn't check",
  not_available: "not sold there",
  blocked: "couldn't check (blocked)",
  open_to_confirm: "open to confirm",
  timeout: "couldn't check (timeout)",
};

const seconds = (ms: number) => `${(ms / 1000).toFixed(1)}s`;

function Step({ done, children }: { done: boolean; children: React.ReactNode }) {
  return (
    <li className="flex items-start gap-2.5 text-[13px] animate-fade-in-up">
      <span className="mt-0.5 flex h-4 w-4 flex-shrink-0 items-center justify-center">
        {done ? (
          <Check key="done" strokeWidth={2} className="h-4 w-4 text-accent animate-scale-in" />
        ) : (
          <Loader2 strokeWidth={2} className="h-3.5 w-3.5 animate-spin text-muted" />
        )}
      </span>
      <span className="min-w-0 text-text">{children}</span>
    </li>
  );
}

function StoreChip({ store }: { store: StoreProgress }) {
  const found = store.status === "found";
  const active = store.status === "checking";
  const waiting = store.status === "queued";

  return (
    <li
      title={`${store.label}: ${STATUS_TEXT[store.status]}`}
      className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-[12px] animate-scale-in transition-all duration-300 ${
        found
          ? "border-accent bg-accent-subtle text-text"
          : active
            ? "border-accent/50 bg-surface text-text"
            : "border-border bg-surface-2 text-muted"
      }`}
    >
      {active ? (
        <Loader2 strokeWidth={2} className="h-3 w-3 animate-spin text-accent" />
      ) : found ? (
        <Check strokeWidth={2.5} className="h-3 w-3 text-accent" />
      ) : waiting ? (
        <Search strokeWidth={2} className="h-3 w-3" />
      ) : (
        <Minus strokeWidth={2} className="h-3 w-3" />
      )}
      <BrandMark name={store.label} size="sm" className="w-4 h-4 text-[8px] rounded-[4px]" />
      <span className="font-medium">{store.quick ? `${store.label} (quick)` : store.label}</span>
      {found && store.price ? (
        <span className="money font-semibold">{formatINR(store.price)}</span>
      ) : !active && !waiting ? (
        <span>
          {(store.status === "different_variant" || store.status === "unconfirmed") && store.price ? ` ${formatINR(store.price)}` : ""} · {STATUS_TEXT[store.status]}
        </span>
      ) : null}
    </li>
  );
}

export function CompareProgress({
  phase,
  loaded,
  searchMessage,
  storesListed,
  stores,
  elapsedMs,
  cheapest,
  onRetry,
}: Props) {
  const [open, setOpen] = useState(true);
  const running = phase === "running";

  // Expanded while working, folds into a one-line summary shortly after finishing
  useEffect(() => {
    if (running) {
      setOpen(true);
      return;
    }
    if (phase !== "done") return;
    const t = setTimeout(() => setOpen(false), 2500);
    return () => clearTimeout(t);
  }, [running, phase]);

  if (phase === "idle") return null;

  const checking = stores.filter((s) => s.status === "checking");
  const settled = stores.filter((s) => s.status !== "queued" && s.status !== "checking");
  const priced = stores.filter((s) => s.status === "found");
  const closeCount = stores.filter((s) => s.status === "different_variant" || s.status === "unconfirmed" || s.status === "out_of_stock").length;
  const failedCount = stores.filter((s) => s.status === "blocked" || s.status === "timeout" || s.status === "no_price").length;
  const stillChecking = phase === "late" ? stores.length - settled.length : 0;
  const percent = stores.length ? Math.round((settled.length / stores.length) * 100) : 0;

  const headline =
    phase === "error"
      ? "Live comparison was interrupted"
      : running
        ? checking.length
          ? `Checking prices on ${checking
              .slice(0, 3)
              .map((s) => s.label)
              .join(", ")}${checking.length > 3 ? ` +${checking.length - 3} more` : ""}…`
          : storesListed
            ? "Finishing up…"
            : "Searching for stores that sell this…"
        : priced.length
          ? `Checked ${stores.length - stillChecking} stores in ${seconds(elapsedMs)}${
              cheapest ? ` · cheapest exact: ${cheapest.store} ${formatINR(cheapest.price)}` : ""
            }`
          : closeCount > 0
            ? `Checked ${stores.length - stillChecking} stores in ${seconds(elapsedMs)} · ${closeCount} close/OOS match${closeCount === 1 ? "" : "es"}${failedCount ? ` · ${failedCount} couldn't check` : ""}`
            : `Checked ${stores.length - stillChecking} stores in ${seconds(elapsedMs)} · ${failedCount ? `${failedCount} couldn't check` : "no other listings found"}`;

  return (
    <div className="rounded-[12px] border border-border bg-surface overflow-hidden animate-fade-in-up">
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        className="flex w-full items-center justify-between gap-3 px-4 py-3 text-left min-h-[44px]"
      >
        <span aria-live="polite" className="flex min-w-0 items-center gap-2.5">
          {running ? (
            <Loader2 strokeWidth={2} className="h-4 w-4 flex-shrink-0 animate-spin text-accent" />
          ) : (
            <Check strokeWidth={2} className="h-4 w-4 flex-shrink-0 text-accent animate-scale-in" />
          )}
          <span className="text-[14px] font-medium text-text">
            {headline}
            {stillChecking > 0 && (
              <span className="text-muted"> · {stillChecking} slower store{stillChecking === 1 ? "" : "s"} still loading</span>
            )}
          </span>
        </span>
        <span className="flex flex-shrink-0 items-center gap-2 text-[12px] text-muted">
          {running && <span className="money">{seconds(elapsedMs)}</span>}
          <ChevronDown
            strokeWidth={1.5}
            className={`h-4 w-4 transition-transform duration-300 ${open ? "rotate-180" : ""}`}
          />
        </span>
      </button>

      <div className="h-[2px] bg-surface-2">
        <div
          className="h-full bg-accent transition-[width] duration-500 ease-out"
          style={{ width: `${running ? Math.max(percent, 6) : 100}%` }}
        />
      </div>

      <div
        className={`grid transition-[grid-template-rows,opacity] duration-500 ease-in-out ${
          open ? "grid-rows-[1fr] opacity-100" : "grid-rows-[0fr] opacity-0"
        }`}
      >
        <div className="overflow-hidden">
          <div className="space-y-3 px-4 py-3">
            <ul className="space-y-1.5">
              <Step done>
                Product loaded from {loaded.store}
                {loaded.elapsedMs ? ` in ${seconds(loaded.elapsedMs)}` : ""}
              </Step>
              <Step done={storesListed || !running}>
                {storesListed ? `Found ${stores.length} stores to check` : searchMessage || "Searching the web…"}
              </Step>
              {storesListed && (
                <Step done={!running}>
                  {settled.length} of {stores.length} checked · {priced.length} with a price
                </Step>
              )}
            </ul>

            {stores.length > 0 && (
              <ul className="flex flex-wrap gap-2">
                {stores.map((s) => (
                  <StoreChip key={`${s.quick ? "qc" : "web"}-${s.domain}`} store={s} />
                ))}
              </ul>
            )}
            {!running && failedCount > 0 && onRetry && (
              <div className="pt-1 flex items-center gap-2 text-[12px] text-muted">
                <span>{failedCount} store{failedCount === 1 ? "" : "s"} couldn&apos;t be checked due to timeouts or anti-bot blocks.</span>
                <button
                  type="button"
                  onClick={onRetry}
                  className="font-medium text-accent hover:underline"
                >
                  Retry
                </button>
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
