import type { Metadata } from "next";
import { Fraunces, Plus_Jakarta_Sans, JetBrains_Mono } from "next/font/google";
import "./globals.css";
import { CardWalletProvider } from "@/components/CardWalletProvider";
import { Navbar } from "@/components/Navbar";

const displayFont = Fraunces({
  subsets: ["latin"],
  weight: ["500", "600", "700"],
  variable: "--font-display",
});

const bodyFont = Plus_Jakarta_Sans({
  subsets: ["latin"],
  weight: ["400", "500", "600", "700"],
  variable: "--font-sans",
});

const monoFont = JetBrains_Mono({
  subsets: ["latin"],
  weight: ["400", "500"],
  variable: "--font-mono",
});

export const metadata: Metadata = {
  title: "OneStop — Real Checkout Prices Across India",
  description:
    "Compare exact variants across Indian stores, calculate bank offers and real card rewards, and see what you'll actually pay.",
};

const themeScript = `
(function() {
  try {
    var saved = localStorage.getItem('onestop_theme');
    var dark = saved === 'dark' || (!saved && window.matchMedia('(prefers-color-scheme: dark)').matches);
    if (dark) document.documentElement.classList.add('dark');
    else document.documentElement.classList.remove('dark');
  } catch (e) {}
})();
`;

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html
      lang="en"
      suppressHydrationWarning
      className={`${displayFont.variable} ${bodyFont.variable} ${monoFont.variable}`}
    >
      <head>
        <script dangerouslySetInnerHTML={{ __html: themeScript }} />
      </head>
      <body className="min-h-screen bg-bg text-text flex flex-col font-sans antialiased">
        <CardWalletProvider>
          <Navbar />
          <main className="flex-1 w-full max-w-[1100px] mx-auto px-4 sm:px-6 py-7 sm:py-11">
            {children}
          </main>
          <footer className="border-t border-border/80 py-6 text-center text-[13px] text-muted">
            <div className="max-w-[1100px] mx-auto px-4 sm:px-6">
              OneStop · Verified Indian store prices, offer terms &amp; reward math
            </div>
          </footer>
        </CardWalletProvider>
      </body>
    </html>
  );
}
