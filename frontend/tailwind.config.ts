import type { Config } from "tailwindcss";

/** Lets `bg-accent/40` work: Tailwind cannot fade a plain var() colour. */
const c = (name: string) => `color-mix(in srgb, var(--${name}) calc(<alpha-value> * 100%), transparent)`;

const config: Config = {
  content: [
    "./src/pages/**/*.{js,ts,jsx,tsx,mdx}",
    "./src/components/**/*.{js,ts,jsx,tsx,mdx}",
    "./src/app/**/*.{js,ts,jsx,tsx,mdx}",
  ],
  darkMode: "class",
  theme: {
    extend: {
      colors: {
        bg: c("bg"),
        surface: c("surface"),
        "surface-2": c("surface-2"),
        "surface-3": c("surface-3"),
        border: c("border"),
        text: c("text"),
        muted: c("muted"),
        accent: {
          DEFAULT: c("accent"),
          hover: c("accent-hover"),
          fg: c("accent-fg"),
          subtle: c("accent-subtle"),
        },
        warn: {
          DEFAULT: c("warn"),
          subtle: c("warn-subtle"),
        },
        danger: {
          DEFAULT: c("danger"),
          subtle: c("danger-subtle"),
        },
        save: c("save"),
        "chart-label": "var(--chart-label)",
        "chart-tooltip-background": "var(--chart-tooltip-background)",
        "chart-tooltip-foreground": "var(--chart-tooltip-foreground)",
        "chart-tooltip-muted": "var(--chart-tooltip-muted)",
        mark: {
          DEFAULT: c("mark"),
          fg: c("mark-fg"),
        },
        info: {
          DEFAULT: c("info"),
          subtle: c("info-subtle"),
        },
      },
      fontFamily: {
        display: ["var(--font-sans)", "system-ui", "sans-serif"],
        sans: ["var(--font-sans)", "system-ui", "sans-serif"],
        mono: ["var(--font-sans)", "system-ui", "sans-serif"],
      },
      borderRadius: {
        DEFAULT: "10px",
        md: "10px",
        lg: "14px",
        xl: "18px",
      },
      boxShadow: {
        card: "var(--shadow-card)",
        popover: "var(--shadow-popover)",
      },
    },
  },
  plugins: [],
};
export default config;
