import path from "node:path";
import type { NextConfig } from "next";

// In development the Next server proxies /api to FastAPI so the browser sees one origin (session
// cookie, CSRF). In deployment Nginx routes /api to FastAPI directly and this rewrite is unused.
const apiOrigin = process.env.API_INTERNAL_URL ?? "http://localhost:8000";
const isDev = process.env.NODE_ENV !== "production";

// Everything is same-origin: the browser only ever talks to this site (the API is proxied), and
// the Microsoft sign-in is a full-page navigation, not a fetch. Next.js App Router emits inline
// hydration scripts and Tailwind/Next inject inline styles, so 'unsafe-inline' is needed for
// script/style without a per-request nonce; 'unsafe-eval' and websocket HMR only in development.
const csp = [
  "default-src 'self'",
  `script-src 'self' 'unsafe-inline'${isDev ? " 'unsafe-eval'" : ""}`,
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self' data:",
  "font-src 'self' data:",
  // Live events use a same-origin WebSocket ('self' covers ws/wss to this host); in development
  // the page on :3000 connects straight to the API on :8000.
  `connect-src 'self'${isDev ? " ws: wss: http://localhost:8000" : ""}`,
  "frame-ancestors 'none'",
  "frame-src 'none'",
  "object-src 'none'",
  "base-uri 'self'",
  "form-action 'self'",
  ...(isDev ? [] : ["upgrade-insecure-requests"]),
].join("; ");

const securityHeaders = [
  { key: "Content-Security-Policy", value: csp },
  { key: "Strict-Transport-Security", value: "max-age=31536000; includeSubDomains" },
  { key: "X-Frame-Options", value: "DENY" },
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
  // Microphone only for this site (voice input in the chat); camera and location stay off.
  { key: "Permissions-Policy", value: "camera=(), microphone=(self), geolocation=()" },
  { key: "Cross-Origin-Opener-Policy", value: "same-origin" },
];

const nextConfig: NextConfig = {
  output: "standalone",
  // Monorepo: trace dependencies from the repo root so the standalone build includes packages/*.
  outputFileTracingRoot: path.join(__dirname, "../.."),
  transpilePackages: ["@cos/api-client", "@cos/ui"],
  poweredByHeader: false,
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${apiOrigin}/api/:path*` }];
  },
  async headers() {
    return [{ source: "/:path*", headers: securityHeaders }];
  },
};

export default nextConfig;
