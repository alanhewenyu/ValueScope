import type { NextConfig } from "next";

const BACKEND_URL =
  process.env.BACKEND_URL || "https://valuescope-production.up.railway.app";

const nextConfig: NextConfig = {
  compress: true,
  poweredByHeader: false,
  productionBrowserSourceMaps: false,
  images: {
    remotePatterns: [
      { hostname: "jianshan.co" },
    ],
  },
  experimental: {
    // Local holdings and snapshot requests already allow 90s and 120s in the client.
    ...(BACKEND_URL.startsWith("http://127.0.0.1:") ? { proxyTimeout: 125_000 } : {}),
    optimizePackageImports: ["recharts", "lucide-react"],
  },
  async rewrites() {
    return [
      {
        source: "/api/:path*",
        destination: `${BACKEND_URL}/api/:path*`,
      },
    ];
  },
};

export default nextConfig;
