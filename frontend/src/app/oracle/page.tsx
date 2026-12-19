"use client";

import React, { useEffect, useState } from "react";

interface OracleStoreRow {
  store: string;
  checks: number;
  agreed: number;
  disagreed: number;
  agreement_rate: number;
  gate_status: string;
}

interface BenchmarkRow {
  store: string;
  tier: string;
  n: number;
  accuracy: number;
  abstain_rate: number;
  block_rate: number;
  cost_microcents_per_lookup: number;
}

interface DomainRouteRow {
  domain: string;
  providers: string[];
  alterlab_enabled: boolean;
  max_cost_microcents_per_call: number;
  daily_cap_microcents: number;
  rationale: string;
}

export default function OracleMetricsPage() {
  const [data, setData] = useState<{
    oracle_per_store: OracleStoreRow[];
    live_truth_benchmark: { status: string; support?: Record<string, string>; rows?: BenchmarkRow[] };
    domain_routing: DomainRouteRow[];
  } | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const base = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
    fetch(`${base}/health/metrics`)
      .then((r) => {
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        return r.json();
      })
      .then(setData)
      .catch((e) => setError(String(e)));
  }, []);

  return (
    <main className="mx-auto max-w-6xl p-6 space-y-8 text-zinc-100">
      <div>
        <h1 className="text-2xl font-bold">Live Price Truth &amp; Extension Oracle Metrics</h1>
        <p className="text-sm text-zinc-400">
          Real-page accuracy, MV3 extension vs server funnel agreement, and per-domain paid-tier routing.
        </p>
      </div>

      {error && <div className="rounded-lg border border-rose-800 bg-rose-950/50 p-4 text-sm text-rose-200">{error}</div>}

      <section className="space-y-3">
        <h2 className="text-lg font-semibold">1. Extension Live Oracle Agreement (Gate: &ge;95% over &ge;200 checks)</h2>
        <div className="overflow-x-auto rounded-xl border border-zinc-800">
          <table className="w-full text-left text-sm">
            <thead className="bg-zinc-900 text-zinc-400">
              <tr>
                <th className="p-3">Store</th>
                <th className="p-3">Checks</th>
                <th className="p-3">Agreed</th>
                <th className="p-3">Disagreed</th>
                <th className="p-3">Agreement Rate</th>
                <th className="p-3">200-Check Gate</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800">
              {(data?.oracle_per_store ?? []).length === 0 ? (
                <tr>
                  <td colSpan={6} className="p-4 text-zinc-400">
                    0 live extension oracle checks recorded yet (unmeasured until MV3 extension submits live PDPs).
                  </td>
                </tr>
              ) : (
                data!.oracle_per_store.map((r) => (
                  <tr key={r.store}>
                    <td className="p-3 font-medium">{r.store}</td>
                    <td className="p-3">{r.checks}</td>
                    <td className="p-3">{r.agreed}</td>
                    <td className="p-3">{r.disagreed}</td>
                    <td className="p-3">{(r.agreement_rate * 100).toFixed(2)}%</td>
                    <td className="p-3">{r.gate_status}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </section>

      <section className="space-y-3">
        <h2 className="text-lg font-semibold">2. Live Ground-Truth Snapshot Benchmark (data/live_truth.jsonl)</h2>
        <div className="overflow-x-auto rounded-xl border border-zinc-800">
          <table className="w-full text-left text-sm">
            <thead className="bg-zinc-900 text-zinc-400">
              <tr>
                <th className="p-3">Store</th>
                <th className="p-3">Tier</th>
                <th className="p-3">N</th>
                <th className="p-3">Exact Price Accuracy</th>
                <th className="p-3">Abstain</th>
                <th className="p-3">Block</th>
                <th className="p-3">Support Tier</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800">
              {(data?.live_truth_benchmark?.rows ?? [])
                .filter((r) => r.tier === "combined")
                .map((r) => (
                  <tr key={`${r.store}-${r.tier}`}>
                    <td className="p-3 font-medium">{r.store}</td>
                    <td className="p-3">{r.tier}</td>
                    <td className="p-3">{r.n}</td>
                    <td className="p-3">{(r.accuracy * 100).toFixed(2)}%</td>
                    <td className="p-3">{(r.abstain_rate * 100).toFixed(2)}%</td>
                    <td className="p-3">{(r.block_rate * 100).toFixed(2)}%</td>
                    <td className="p-3">{data?.live_truth_benchmark?.support?.[r.store] ?? "-"}</td>
                  </tr>
                ))}
            </tbody>
          </table>
        </div>
      </section>

      <section className="space-y-3">
        <h2 className="text-lg font-semibold">3. Per-Domain Routing Policy</h2>
        <div className="overflow-x-auto rounded-xl border border-zinc-800">
          <table className="w-full text-left text-sm">
            <thead className="bg-zinc-900 text-zinc-400">
              <tr>
                <th className="p-3">Domain</th>
                <th className="p-3">Ordered Providers</th>
                <th className="p-3">AlterLab Fallback</th>
                <th className="p-3">Max µ¢/Call</th>
                <th className="p-3">Daily Cap µ¢</th>
                <th className="p-3">Rationale</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800">
              {(data?.domain_routing ?? []).map((r) => (
                <tr key={r.domain}>
                  <td className="p-3 font-medium">{r.domain}</td>
                  <td className="p-3">{r.providers.join(" → ")}</td>
                  <td className="p-3">{r.alterlab_enabled ? "enabled" : "off"}</td>
                  <td className="p-3">{r.max_cost_microcents_per_call}</td>
                  <td className="p-3">{r.daily_cap_microcents}</td>
                  <td className="p-3 text-zinc-400">{r.rationale}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </main>
  );
}
