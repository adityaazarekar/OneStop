import type { Metadata } from "next";
import { Geist } from "next/font/google";
import "./globals.css";
import { CardWalletProvider } from "@/components/CardWalletProvider";
import { Navbar } from "@/components/Navbar";

const sans = Geist({ subsets: ["latin", "latin-ext"], variable: "--font-sans" });

export const metadata: Metadata = {
  title: "OneStop: the real price across Indian stores",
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
      className={sans.variable}
    >
      <head>
        <script dangerouslySetInnerHTML={{ __html: themeScript }} />
      </head>
      <body className="min-h-screen bg-bg text-text flex flex-col font-sans antialiased">
        <CardWalletProvider>
          <Navbar />
          <main className="flex-1 w-full max-w-[960px] mx-auto px-4 sm:px-6 py-6 sm:py-10">
            {children}
          </main>
          <footer className="px-4 py-10 text-center text-[13px] text-muted">Check the final price at the store before you pay.</footer>
        </CardWalletProvider>
      </body>
    </html>
  );
}
