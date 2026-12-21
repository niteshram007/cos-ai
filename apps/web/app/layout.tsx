import type { Metadata, Viewport } from "next";
import { Inter } from "next/font/google";
import { connection } from "next/server";
import "./globals.css";

const inter = Inter({ subsets: ["latin"], variable: "--font-inter", display: "swap" });

export const metadata: Metadata = {
  title: { default: "Chief of Staff", template: "%s · Chief of Staff" },
  description: "Chief of Staff, Mindteck's AI assistant for mail, meetings and commitments.",
  applicationName: "Chief of Staff",
  robots: { index: false, follow: false },
};

export const viewport: Viewport = { width: "device-width", initialScale: 1, themeColor: "#f6f7f9", colorScheme: "light" };

export default async function RootLayout({ children }: { children: React.ReactNode }) {
  // Render per request, so every page carries the nonce from proxy.ts (see its CSP).
  await connection();
  return (
    <html lang="en" className={inter.variable}>
      <body className="min-h-screen font-sans">{children}</body>
    </html>
  );
}
