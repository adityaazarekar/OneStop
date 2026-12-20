"use client";

import { ExternalLink, X } from "lucide-react";
import { CalculationTrace } from "@/lib/types";
import { formatINR } from "@/lib/utils";

export function CalculationModal({
  trace,
  onClose,
}: {
  trace: CalculationTrace;
  onClose: () => void;
}) {
  return (
    <div
      className="fixed inset-0 z-50 flex items-end sm:items-center justify-center bg-black/45 p-3 sm:p-5"
      role="dialog"
      aria-modal="true"
      aria-label="How we calculated this"
      onClick={onClose}
    >
      <div
        className="w-full max-w-lg max-h-[88vh] overflow-y-auto rounded-[18px] bg-surface p-5 sm:p-6 shadow-popover space-y-4 animate-fade-in-up"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-3">
          <div>
            <p className="text-[12px] font-medium text-muted">
              {trace.store_display} · {trace.card_name}
            </p>
            <h3 className="font-display text-[22px] font-semibold text-text leading-tight mt-0.5">
              How we calculated this
            </h3>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close calculation details"
            className="min-w-[40px] min-h-[40px] rounded-full flex items-center justify-center text-muted hover:bg-surface-2 hover:text-text"
          >
            <X strokeWidth={1.75} className="w-5 h-5" />
          </button>
        </div>

        <div className="space-y-2.5">
          {trace.steps.map((st, idx) => {
            const isTotal = st.kind === "total";
            const isNeg = st.amount_inr < 0;
            return (
              <div
                key={`${st.label}-${idx}`}
                className={`rounded-[12px] px-3.5 py-3 flex items-start justify-between gap-3 ${
                  isTotal ? "bg-accent-subtle" : "bg-surface-2/80"
                }`}
              >
                <div className="min-w-0 space-y-1">
                  <div className="text-[13px] font-semibold text-text">
                    {st.label}
                    {st.cap_applied && (
                      <span className="ml-2 text-[11px] font-medium text-warn">
                        (cap applied)
                      </span>
                    )}
                  </div>
                  <div className="text-[12px] text-muted leading-snug">{st.formula}</div>
                  <div className="flex flex-wrap items-center gap-3 text-[11px] text-muted pt-0.5">
                    {st.checked_at && <span>Checked: {st.checked_at.slice(0, 10)}</span>}
                    {st.source_url && (
                      <a
                        href={st.source_url}
                        target="_blank"
                        rel="noreferrer"
                        className="inline-flex items-center gap-1 text-accent hover:underline"
                      >
                        <span>Source terms</span>
                        <ExternalLink className="w-3 h-3" />
                      </a>
                    )}
                  </div>
                </div>
                <div
                  className={`money text-[14px] font-semibold whitespace-nowrap ${
                    isTotal ? "text-accent text-[16px]" : isNeg ? "text-accent" : "text-text"
                  }`}
                >
                  {isNeg ? `−${formatINR(Math.abs(st.amount_inr))}` : formatINR(st.amount_inr)}
                </div>
              </div>
            );
          })}
        </div>

        <div className="rounded-[12px] bg-surface-2/60 p-3.5 grid grid-cols-3 gap-2 text-center text-[12px]">
          <div>
            <div className="text-muted">Pay now</div>
            <div className="money font-semibold text-text text-[14px] mt-0.5">
              {formatINR(trace.pay_now_inr)}
            </div>
          </div>
          <div>
            <div className="text-muted">After guaranteed</div>
            <div className="money font-semibold text-text text-[14px] mt-0.5">
              {formatINR(trace.effective_guaranteed_inr)}
            </div>
          </div>
          <div>
            <div className="text-muted">Est. after rewards</div>
            <div className="money font-semibold text-accent text-[14px] mt-0.5">
              {formatINR(trace.effective_estimated_inr)}
            </div>
          </div>
        </div>

        {trace.assumption_note && (
          <p className="text-[12px] text-muted leading-relaxed">
            <strong className="text-text">Assumption: </strong>
            {trace.assumption_note}
          </p>
        )}
      </div>
    </div>
  );
}
