import path from "node:path";
import type { NextConfig } from "next";

// In development the Next server proxies /api to FastAPI so the browser sees one origin (session
// cookie, CSRF). In deployment Nginx routes /api to FastAPI directly and this rewrite is unused.
const apiOrigin = process.env.API_INTERNAL_URL ?? "http://localhost:8000";

// The Content-Security-Policy is set per request in proxy.ts (it carries a fresh script nonce).
const securityHeaders = [
  { key: "Strict-Transport-Security", value: "max-age=31536000; includeSubDomains" },
  { key: "X-Frame-Options", value: "DENY" },
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
  // Microphone and screen/tab sharing only for this site (voice input in the chat, the browser
  // meeting recorder); camera and location stay off.
  { key: "Permissions-Policy", value: "camera=(), microphone=(self), display-capture=(self), geolocation=()" },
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
