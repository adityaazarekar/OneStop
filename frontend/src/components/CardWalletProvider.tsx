"use client";

import * as React from "react";
import { Check, CreditCard as CardIcon } from "lucide-react";
import { fetchCards } from "@/lib/api";
import { CreditCard, RedemptionPreference } from "@/lib/types";
import { BrandMark } from "@/components/BrandMark";
import { Sheet } from "@/components/ui/Sheet";
import { Button } from "@/components/ui/Button";
import { Skeleton } from "@/components/ui/Skeleton";

interface CardWalletContextValue {
  cards: CreditCard[];
  selectedIds: string[];
  redemptionPref: RedemptionPreference;
  inrPerMile: number | null;
  isPrimeMember: boolean | null;
  loading: boolean;
  sheetOpen: boolean;
  openWallet: () => void;
  closeWallet: () => void;
  toggleCard: (id: string) => void;
  clearAll: () => void;
  setRedemptionPref: (pref: RedemptionPreference) => void;
  setInrPerMile: (val: number | null) => void;
  setIsPrimeMember: (val: boolean | null) => void;
}

const CardWalletContext = React.createContext<CardWalletContextValue | null>(null);

export function useCardWallet(): CardWalletContextValue {
  const ctx = React.useContext(CardWalletContext);
  if (!ctx) {
    throw new Error("useCardWallet must be used inside CardWalletProvider");
  }
  return ctx;
}

const STORAGE_KEY = "onestop_user_card_ids";
const PREF_KEY = "onestop_redemption_pref";
const MILE_KEY = "onestop_inr_per_mile";
const PRIME_KEY = "onestop_is_prime";

const PREF_OPTIONS: Array<{ value: RedemptionPreference; label: string; desc: string }> = [
  { value: "typical", label: "Typical", desc: "Balanced default" },
  { value: "conservative", label: "Conservative", desc: "Lowest cash value" },
  { value: "cash", label: "Cash", desc: "Statement credit" },
  { value: "vouchers", label: "Vouchers", desc: "Brand gift cards" },
  { value: "travel", label: "Travel", desc: "Portal bookings" },
  { value: "miles", label: "Miles", desc: "Partner transfer" },
];

export function CardWalletProvider({ children }: { children: React.ReactNode }) {
  const [cards, setCards] = React.useState<CreditCard[]>([]);
  const [selectedIds, setSelectedIds] = React.useState<string[]>([]);
  const [redemptionPref, setPrefState] = React.useState<RedemptionPreference>("typical");
  const [inrPerMile, setMileState] = React.useState<number | null>(null);
  const [isPrimeMember, setPrimeState] = React.useState<boolean | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [sheetOpen, setSheetOpen] = React.useState(false);
  const [search, setSearch] = React.useState("");
  const [onTop, setOnTop] = React.useState<string[]>([]); // cards saved when the sheet opened, so rows do not jump while picking
  const words = search.toLowerCase().split(/\s+/).filter(Boolean);
  // Saved cards stay on top; "any card of a bank" comes after the cards we know by name
  const listed = cards
    .filter((c) => words.every((w) => `${c.bank_name} ${c.card_name}`.toLowerCase().includes(w)))
    .sort((a, b) => Number(onTop.includes(b.id)) - Number(onTop.includes(a.id)) || Number(a.any_card) - Number(b.any_card));

  React.useEffect(() => {
    let active = true;
    async function init() {
      const allCards = await fetchCards();
      if (!active) return;
      setCards(allCards);

      try {
        const saved = localStorage.getItem(STORAGE_KEY);
        if (saved !== null) {
          const parsed = JSON.parse(saved);
          if (Array.isArray(parsed)) setSelectedIds(parsed);
        }
        const savedPref = localStorage.getItem(PREF_KEY) as RedemptionPreference | null;
        if (savedPref && PREF_OPTIONS.some((p) => p.value === savedPref)) {
          setPrefState(savedPref);
        }
        const savedMile = localStorage.getItem(MILE_KEY);
        if (savedMile && Number(savedMile) > 0) setMileState(Number(savedMile));
        const savedPrime = localStorage.getItem(PRIME_KEY);
        if (savedPrime === "true") setPrimeState(true);
        else if (savedPrime === "false") setPrimeState(false);
      } catch {
        // ignore storage errors
      } finally {
        if (active) setLoading(false);
      }
    }
    init();
    return () => {
      active = false;
    };
  }, []);

  // The extension just copied a newer card list here
  React.useEffect(() => {
    const reload = () => {
      try {
        setSelectedIds(JSON.parse(localStorage.getItem(STORAGE_KEY) || "[]"));
      } catch {}
    };
    window.addEventListener("onestop:cards", reload);
    return () => window.removeEventListener("onestop:cards", reload);
  }, []);

  const persist = (ids: string[]) => {
    setSelectedIds(ids);
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(ids));
      localStorage.setItem("onestop_cards_at", String(Date.now())); // lets the extension tell which list is newer
    } catch {}
  };

  const setRedemptionPref = (pref: RedemptionPreference) => {
    setPrefState(pref);
    try {
      localStorage.setItem(PREF_KEY, pref);
    } catch {}
  };

  const setInrPerMile = (val: number | null) => {
    setMileState(val);
    try {
      if (val && val > 0) localStorage.setItem(MILE_KEY, String(val));
      else localStorage.removeItem(MILE_KEY);
    } catch {}
  };

  const setIsPrimeMember = (val: boolean | null) => {
    setPrimeState(val);
    try {
      if (val === null) localStorage.removeItem(PRIME_KEY);
      else localStorage.setItem(PRIME_KEY, String(val));
    } catch {}
  };

  const toggleCard = (id: string) => {
    const next = selectedIds.includes(id)
      ? selectedIds.filter((c) => c !== id)
      : [...selectedIds, id];
    persist(next);
  };

  const clearAll = () => persist([]);

  return (
    <CardWalletContext.Provider
      value={{
        cards,
        selectedIds,
        redemptionPref,
        inrPerMile,
        isPrimeMember,
        loading,
        sheetOpen,
        openWallet: () => {
          setOnTop(selectedIds);
          setSearch("");
          setSheetOpen(true);
        },
        closeWallet: () => setSheetOpen(false),
        toggleCard,
        clearAll,
        setRedemptionPref,
        setInrPerMile,
        setIsPrimeMember,
      }}
    >
      {children}

      <Sheet
        open={sheetOpen}
        onClose={() => setSheetOpen(false)}
        title="My cards"
        description="Pick the cards you have. We never ask for card numbers."
      >
        <div className="space-y-5">
              <label className="flex items-center gap-2 text-[14px] text-text cursor-pointer min-h-[44px]">
                <input
                  type="checkbox"
                  checked={isPrimeMember === true}
                  onChange={(e) => setIsPrimeMember(e.target.checked ? true : false)}
                  className="rounded border-border accent-[var(--accent)]"
                />
                <span>I have Amazon Prime</span>
              </label>

          <div className="space-y-3">
            <div className="flex items-center justify-between text-[13px]">
              <span className="text-muted tabular-nums">
                {selectedIds.length} selected
              </span>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={clearAll}
                  className="min-h-[36px] px-2 text-[13px] font-medium text-muted hover:text-text"
                >
                  Clear
                </button>
              </div>
            </div>

            <input
              type="search"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Search your bank or card"
              aria-label="Search your bank or card"
              className="min-h-[44px] w-full rounded-[12px] border border-border bg-surface px-3.5 text-[15px] text-text"
            />

            {loading ? (
              <div className="space-y-2">
                {[1, 2, 3, 4].map((n) => (
                  <Skeleton key={n} className="h-14 w-full" />
                ))}
              </div>
            ) : cards.length === 0 ? (
              <div className="rounded-[12px] bg-surface-2 p-6 text-center space-y-2">
                <CardIcon strokeWidth={1.5} className="w-5 h-5 text-muted mx-auto" />
                <p className="text-[13px] text-muted">
                  No cards available right now. Check that the backend is running.
                </p>
              </div>
            ) : (
              <div className="space-y-2">
                {listed.length === 0 && <p className="text-[13px] text-muted">No card found. Try only the bank name.</p>}
                {listed.map((card) => {
                  const checked = selectedIds.includes(card.id);
                  return (
                    <button
                      key={card.id}
                      type="button"
                      role="checkbox"
                      aria-checked={checked}
                      onClick={() => toggleCard(card.id)}
                      className={`w-full min-h-[54px] px-3.5 py-2.5 rounded-[12px] text-left flex items-center justify-between gap-3 transition-colors duration-150 ${
                        checked
                          ? "bg-accent-subtle/80 ring-1 ring-accent/40"
                          : "bg-surface-2/70 hover:bg-surface-2"
                      }`}
                    >
                      <div className="flex items-center gap-3 min-w-0">
                        <BrandMark name={`${card.bank_name} ${card.card_name}`} size="sm" />
                        <div className="min-w-0">
                          <div className="text-[14px] font-medium text-text leading-snug">
                            {card.card_name}
                          </div>
                          <div className="text-[12px] text-muted">
                            {card.any_card ? "Any card of this bank" : `${card.bank_name} · ${card.card_network.toUpperCase()}`}
                          </div>
                        </div>
                      </div>
                      <span
                        className={`w-5 h-5 rounded-[6px] border flex items-center justify-center flex-shrink-0 transition-colors duration-150 ${
                          checked
                            ? "bg-accent border-accent text-accent-fg"
                            : "border-border bg-surface"
                        }`}
                      >
                        {checked && <Check strokeWidth={2.5} className="w-3.5 h-3.5" />}
                      </span>
                    </button>
                  );
                })}
              </div>
            )}
          </div>

          {/* Redemption preference */}
          <div className="space-y-2 border-t border-border pt-4">
            <div className="text-[13px] font-semibold text-text">How do you use card points?</div>
            <p className="text-[12px] text-muted">Only changes what your points are worth in the notes. It never changes a price.</p>
            <div className="grid grid-cols-2 sm:grid-cols-3 gap-2">
              {PREF_OPTIONS.map((opt) => {
                const active = redemptionPref === opt.value;
                return (
                  <button
                    key={opt.value}
                    type="button"
                    onClick={() => setRedemptionPref(opt.value)}
                    className={`min-h-[46px] px-3 py-2 rounded-[10px] text-left transition-colors ${
                      active
                        ? "bg-accent-subtle text-accent ring-1 ring-accent/40"
                        : "bg-surface-2 text-text hover:bg-surface-3"
                    }`}
                  >
                    <div className="text-[13px] font-semibold">{opt.label}</div>
                    <div className="text-[11px] text-muted">{opt.desc}</div>
                  </button>
                );
              })}
            </div>
            <div className="flex flex-wrap items-center gap-3 pt-1 text-[12px]">
              <label className="flex items-center gap-2 text-muted">
                <span>₹ per mile (optional):</span>
                <input
                  type="number"
                  step="0.1"
                  min="0.1"
                  max="10"
                  placeholder="Default"
                  value={inrPerMile ?? ""}
                  onChange={(e) => {
                    const v = e.target.value;
                    setInrPerMile(v ? Number(v) : null);
                  }}
                  className="w-20 min-h-[34px] px-2 rounded-[8px] border border-border bg-surface text-text money text-[12px]"
                />
              </label>
            </div>
          </div>

          <div className="pt-1">
            <Button className="w-full min-h-[44px]" onClick={() => setSheetOpen(false)}>
              Done
            </Button>
          </div>
        </div>
      </Sheet>
    </CardWalletContext.Provider>
  );
}
