import type { NextConfig } from 'next';

const nextConfig: NextConfig = {
  output: 'standalone',
  async rewrites() {
    const backendInternalUrl = process.env.BACKEND_INTERNAL_URL;
    if (!backendInternalUrl && process.env.NODE_ENV !== 'development') {
      return [];
    }

    const target = (backendInternalUrl || 'http://127.0.0.1:8100').replace(/\/+$/, '');
    return [
      {
        source: '/api/v1/:path*',
        destination: `${target}/api/v1/:path*`,
      },
    ];
  },
};

export default nextConfig;
