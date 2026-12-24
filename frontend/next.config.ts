import type { NextConfig } from "next";

const rawBackendUrl = process.env.BACKEND_URL?.trim() || "http://127.0.0.1:8000";
const backendUrl = /^https?:\/\//i.test(rawBackendUrl)
  ? rawBackendUrl
  : `https://${rawBackendUrl}`;

const nextConfig: NextConfig = {
  output: "standalone",
  reactStrictMode: true,
  async rewrites() {
    return [
      { source: "/v1/:path*", destination: `${backendUrl}/v1/:path*` },
      { source: "/health/:path*", destination: `${backendUrl}/health/:path*` },
    ];
  },
};

export default nextConfig;
