"use client";

import { useEffect, useRef, useState } from "react";
import { formatINR } from "@/lib/utils";

export function AnimatedPrice({
  value,
  fromValue,
  className = "",
}: {
  value: number;
  fromValue?: number;
  className?: string;
}) {
  const [display, setDisplay] = useState<number>(value);
  const prevRef = useRef<number>(fromValue ?? value);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const prefersReduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const start = prevRef.current;
    const end = value;
    prevRef.current = end;
    if (prefersReduced || Math.abs(end - start) < 1) {
      setDisplay(end);
      return;
    }

    const duration = 520;
    const t0 = performance.now();
    let raf = 0;

    const tick = (now: number) => {
      const p = Math.min(1, (now - t0) / duration);
      const eased = 1 - Math.pow(1 - p, 3);
      setDisplay(Math.round(start + (end - start) * eased));
      if (p < 1) raf = requestAnimationFrame(tick);
    };

    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [value]);

  return <span className={`money ${className}`}>{formatINR(display)}</span>;
}
