"use client";

import * as React from "react";

export interface ToggleOption<T extends string | number> {
  value: T;
  label: string;
}

export interface ToggleProps<T extends string | number> {
  options: ToggleOption<T>[];
  value: T;
  onChange: (value: T) => void;
  ariaLabel: string;
}

export function Toggle<T extends string | number>({
  options,
  value,
  onChange,
  ariaLabel,
}: ToggleProps<T>) {
  return (
    <div
      role="tablist"
      aria-label={ariaLabel}
      className="inline-flex items-center rounded-full bg-surface-3/60 p-1"
    >
      {options.map((opt) => {
        const active = opt.value === value;
        return (
          <button
            key={String(opt.value)}
            type="button"
            role="tab"
            aria-selected={active}
            onClick={() => onChange(opt.value)}
            className={`min-h-[36px] rounded-full px-4 text-[13px] font-semibold transition-all duration-300 ${
              active
                ? "bg-surface text-text shadow-card"
                : "text-muted hover:text-text"
            }`}
          >
            {opt.label}
          </button>
        );
      })}
    </div>
  );
}
