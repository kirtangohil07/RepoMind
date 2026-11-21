/** @type {import('next').NextConfig} */
// Deployed (e.g. on Vercel): set BACKEND_URL to the API's address. The browser then talks only to this
// site, which forwards /api/* to the backend, so the sign-in cookie stays first-party and no CORS is needed.
// Local Docker: BACKEND_URL is unset and the browser calls NEXT_PUBLIC_API_URL (http://localhost:8000) directly.
const backend = (process.env.BACKEND_URL || '').replace(/\/+$/, '');

const nextConfig = {
  output: process.env.VERCEL ? undefined : 'standalone',
  env: backend ? { NEXT_PUBLIC_API_URL: '' } : {},
  async rewrites() {
    if (!backend) return [];
    return [
      { source: '/api/:path*', destination: `${backend}/api/:path*` },
      { source: '/health', destination: `${backend}/health` },
    ];
  },
};

module.exports = nextConfig;
