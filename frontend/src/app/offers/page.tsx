"use client";

import { useEffect, useState } from "react";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { API_BASE } from "@/lib/api";

type Rule = Record<string, any> & { id: string; status: string; clause: string; source_url: string; valid_to: string };

const FIELD = "w-full rounded-[8px] border border-border bg-surface p-2 font-mono text-[12px] text-text";

export default function OfferRulesPage() {
  const [token, setToken] = useState("");
  const [rules, setRules] = useState<Rule[]>([]);
  const [message, setMessage] = useState("");
  const [draft, setDraft] = useState("");
  const [pageText, setPageText] = useState("");
  const [editing, setEditing] = useState<string | null>(null);
  const [termsUrl, setTermsUrl] = useState("");
  const [termsText, setTermsText] = useState("");
  const [drafting, setDrafting] = useState(false);
  const [refused, setRefused] = useState<{ clause: string; reason: string }[]>([]);

  const draftFromTerms = async () => {
    setDrafting(true);
    setRefused([]);
    const data = await send("/draft", "POST", { source_url: termsUrl, page_text: termsText || null });
    setDrafting(false);
    if (data) {
      setRefused(data.refused || []);
      setMessage(`${data.drafted.length} draft${data.drafted.length === 1 ? "" : "s"} added. Check each against its source, then approve.`);
    }
  };

  const load = async () => {
    try {
      setRules(await (await fetch(`${API_BASE}/offer-rules`)).json());
    } catch {
      setMessage("Could not load the rules. Is the backend running?");
    }
  };
  useEffect(() => {
    load();
  }, []);

  const send = async (path: string, method = "POST", body?: unknown) => {
    const res = await fetch(`${API_BASE}/offer-rules${path}`, {
      method,
      headers: { "Content-Type": "application/json", "X-Admin-Token": token },
      body: body ? JSON.stringify(body) : undefined,
    });
    const data = await res.json().catch(() => ({}));
    setMessage(res.ok ? "Done." : typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail));
    await load();
    return res.ok ? data : null;
  };

  const edit = async (rule: Rule) => {
    const res = await fetch(`${API_BASE}/offer-rules/${rule.id}/page`, { headers: { "X-Admin-Token": token } });
    if (!res.ok) return setMessage("Enter the admin token to edit.");
    const { status, ...fields } = rule;
    setEditing(rule.id);
    setDraft(JSON.stringify(fields, null, 2));
    setPageText((await res.json()).page_text);
  };

  const save = async () => {
    let rule;
    try {
      rule = JSON.parse(draft);
    } catch {
      return setMessage("The rule is not valid JSON.");
    }
    const body = { rule, page_text: pageText };
    if (await send(editing ? `/${editing}` : "", editing ? "PUT" : "POST", body)) {
      setEditing(null);
      setDraft("");
      setPageText("");
    }
  };

  return (
    <main className="mx-auto max-w-5xl space-y-4 p-4">
      <h1 className="text-[24px] font-semibold text-text">Offer rules</h1>
      <p className="text-[13px] text-muted">Only approved rules count. An edit sends a rule back to draft.</p>
      <input type="password" aria-label="Admin token" placeholder="Admin token (ADMIN_TOKEN in .env)"
        value={token} onChange={(e) => setToken(e.target.value)} className={FIELD} />
      {message && <p role="status" className="text-[13px] text-text">{message}</p>}

      {rules.map((rule) => {
        const { clause, source_url, ...fields } = rule;
        return (
          <Card key={rule.id} className="space-y-3 p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-[16px] font-semibold text-text">{rule.id} · {rule.status} · until {rule.valid_to}</h2>
              <div className="flex gap-2">
                <Button size="sm" onClick={() => send(`/${rule.id}/approve`)}>Approve</Button>
                <Button size="sm" variant="outline" onClick={() => send(`/${rule.id}/reject`)}>Reject</Button>
                <Button size="sm" variant="outline" onClick={() => send(`/${rule.id}/suspend`)}>Suspend</Button>
                <Button size="sm" variant="outline" onClick={() => edit(rule)}>Edit</Button>
              </div>
            </div>
            <div className="grid gap-3 md:grid-cols-2">
              <div className="text-[13px] text-text">
                <p>“{clause}”</p>
                {/^https?:/.test(source_url) && (
                  <a href={source_url} target="_blank" rel="noopener noreferrer" className="text-accent underline">Source</a>
                )}
              </div>
              <pre className="overflow-x-auto text-[12px] text-muted">{JSON.stringify(fields, null, 2)}</pre>
            </div>
          </Card>
        );
      })}
      {rules.length === 0 && <p className="text-[13px] text-muted">No rules yet.</p>}

      <Card className="space-y-2 p-4">
        <h2 className="text-[16px] font-semibold text-text">Draft from an official terms page</h2>
        <p className="text-[13px] text-muted">
          The AI reads the page and drafts rules. A draft is refused unless its clause, numbers and expiry are copied from
          the page, and no draft changes a price until you approve it.
        </p>
        <input aria-label="Terms page link" placeholder="https://… official terms page" value={termsUrl}
          onChange={(e) => setTermsUrl(e.target.value)} className={FIELD} />
        <textarea aria-label="Terms page text (optional)" rows={4} value={termsText}
          placeholder="Optional: paste the page text if the link cannot be read"
          onChange={(e) => setTermsText(e.target.value)} className={FIELD} />
        <Button size="sm" onClick={draftFromTerms} disabled={!/^https?:\/\//.test(termsUrl) || drafting}>
          {drafting ? "Reading the terms…" : "Draft rules"}
        </Button>
        {refused.length > 0 && (
          <div className="text-[13px] text-text">
            <p className="font-semibold">Not drafted</p>
            {refused.map((r, i) => (
              <p key={i}>“{r.clause || "(no clause)"}”: {r.reason}</p>
            ))}
          </div>
        )}
      </Card>

      <Card className="space-y-2 p-4">
        <h2 className="text-[16px] font-semibold text-text">{editing ? `Edit ${editing}` : "Import a draft"}</h2>
        <textarea aria-label="Rule as JSON" placeholder="Rule as JSON" rows={10} value={draft}
          onChange={(e) => setDraft(e.target.value)} className={FIELD} />
        <textarea aria-label="Saved terms page text" placeholder="Text of the official terms page" rows={6}
          value={pageText} onChange={(e) => setPageText(e.target.value)} className={FIELD} />
        <Button size="sm" onClick={save} disabled={!draft || !pageText}>Save as draft</Button>
      </Card>
    </main>
  );
}
