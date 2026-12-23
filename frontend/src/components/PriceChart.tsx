"use client";

import { useEffect, useState } from "react";
import { curveStepAfter } from "d3-shape";
import { Area, AreaChart } from "@/components/charts/area-chart";
import { Grid } from "@/components/charts/grid";
import { ChartShaderReveal } from "@/components/charts/shader-reveal";
import { ChartTooltip } from "@/components/charts/tooltip";
import { XAxis } from "@/components/charts/x-axis";
import { formatINR } from "@/lib/utils";

export interface PricePoint {
  date: Date;
  price: number;
  store: string;
  [key: string]: unknown;
}

/** Bklit "shader reveal" chart: a warm light runs along the price line as it draws, and follows the pointer. */
export function PriceChart({ points }: { points: PricePoint[] }) {
  const [dark, setDark] = useState(false);
  useEffect(() => {
    const root = document.documentElement;
    const read = () => setDark(root.classList.contains("dark"));
    read();
    const watch = new MutationObserver(read);
    watch.observe(root, { attributes: true, attributeFilter: ["class"] });
    return () => watch.disconnect();
  }, []);
  return (
    <AreaChart data={points} aspectRatio="auto" className="h-60" margin={{ top: 24, right: 32, bottom: 36, left: 32 }}>
      <Grid horizontal numTicksRows={3} />
      <Area dataKey="price" curve={curveStepAfter} fillOpacity={0.22} />
      <XAxis numTicks={4} />
      <ChartTooltip rows={(p) => [{ color: "var(--chart-line-primary)", label: String(p.store), value: formatINR(Number(p.price)) }]} />
      <ChartShaderReveal
        palette="ember"
        intensity={2.35}
        hoverRadius={188}
        blend={dark ? "plus-lighter" : "normal"}
        fx={{ hueSpeed: 0.32, hueScale: 2.95, coreWhite: 1, glow: 1.2, shimmer: 2 }}
      />
    </AreaChart>
  );
}
