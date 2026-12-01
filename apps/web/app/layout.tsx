import type { Metadata, Viewport } from "next";
import { Inter } from "next/font/google";
import { connection } from "next/server";
import "./globals.css";

const inter = Inter({ subsets: ["latin"], variable: "--font-inter", display: "swap" });

export const metadata: Metadata = {
  title: { default: "COS AI", template: "%s · COS AI" },
  description: "COS AI, your autonomous chief of staff: conversation, memory and action across your work.",
  applicationName: "COS AI",
  robots: { index: false, follow: false },
};

export const viewport: Viewport = { width: "device-width", initialScale: 1, themeColor: "#faf9f7", colorScheme: "light" };

export default async function RootLayout({ children }: { children: React.ReactNode }) {
  // Render per request, so every page carries the nonce from proxy.ts (see its CSP).
  await connection();
  return (
    <html lang="en" className={inter.variable}>
      <body className="min-h-screen font-sans">{children}</body>
    </html>
  );
}
