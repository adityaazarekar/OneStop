"use client";

import {
  AlertTriangle,
  CheckCircle2,
  CircleDashed,
  ShieldAlert,
  Sparkles,
  Wallet,
  XCircle,
} from "lucide-react";

export type TagKind =
  | "exact"
  | "close"
  | "risk"
  | "oos"
  | "unusual"
  | "guaranteed"
  | "estimated"
  | "wallet"
  | "not_comparable"
  | "neutral";

const MAP: Record<TagKind, { cls: string; Icon: any }> = {
  exact: { cls: "bg-accent-subtle text-accent", Icon: CheckCircle2 },
  close: { cls: "bg-warn-subtle text-warn", Icon: CircleDashed },
  risk: { cls: "bg-danger-subtle text-danger", Icon: ShieldAlert },
  oos: { cls: "bg-surface-2 text-muted", Icon: XCircle },
  unusual: { cls: "bg-danger-subtle text-danger", Icon: AlertTriangle },
  guaranteed: { cls: "bg-accent-subtle text-accent", Icon: CheckCircle2 },
  estimated: { cls: "bg-info-subtle text-info", Icon: Sparkles },
  wallet: { cls: "bg-warn-subtle text-warn", Icon: Wallet },
  not_comparable: { cls: "bg-surface-2 text-muted", Icon: CircleDashed },
  neutral: { cls: "bg-surface-2 text-muted", Icon: CircleDashed },
};

export function StatusTag({
  kind,
  label,
  compact = false,
}: {
  kind: TagKind;
  label: string;
  compact?: boolean;
}) {
  const { cls, Icon } = MAP[kind] || MAP.neutral;
  return (
    <span
      className={`inline-flex items-center gap-1 rounded-full font-medium leading-none whitespace-nowrap ${
        compact ? "px-2 py-1 text-[11px]" : "px-2.5 py-1 text-[12px]"
      } ${cls}`}
    >
      <Icon strokeWidth={2} className={compact ? "w-3 h-3" : "w-3.5 h-3.5"} />
      <span>{label}</span>
    </span>
  );
}
