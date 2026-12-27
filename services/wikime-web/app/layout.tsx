import type { Metadata } from 'next';
import localFont from 'next/font/local';
import './globals.css';
import { ThemeProvider } from '@/providers/ThemeProvider';
import { QueryProvider } from '@/providers/QueryProvider';

const ibmPlexSans = localFont({
  src: './fonts/ibm-plex-sans-latin.woff2',
  weight: '300 600',
  style: 'normal',
  variable: '--font-ibm-plex-sans',
  display: 'swap',
  fallback: ['ui-sans-serif', 'system-ui', '-apple-system', 'sans-serif'],
});

const ibmPlexMono = localFont({
  src: [
    {
      path: './fonts/ibm-plex-mono-400-latin.woff2',
      weight: '400',
      style: 'normal',
    },
    {
      path: './fonts/ibm-plex-mono-500-latin.woff2',
      weight: '500',
      style: 'normal',
    },
  ],
  variable: '--font-ibm-plex-mono',
  display: 'swap',
  fallback: ['ui-monospace', 'SFMono-Regular', 'Menlo', 'monospace'],
});

const brandNewsreader = localFont({
  src: [
    {
      path: './fonts/newsreader-latin.woff2',
      weight: '400 500',
      style: 'normal',
    },
    {
      path: './fonts/newsreader-italic-latin.woff2',
      weight: '400 500',
      style: 'italic',
    },
  ],
  variable: '--font-brand-serif',
  display: 'swap',
  fallback: ['Georgia', 'serif'],
});

const siteUrl = process.env.PUBLIC_WEB_URL || 'https://wikime.dev';

export const metadata: Metadata = {
  metadataBase: new URL(siteUrl),
  title: 'WikiMe — External Knowledge Memory',
  description:
    'Capture links, transcripts, and notes with verifiable recall and source provenance.',
  openGraph: {
    type: 'website',
    url: siteUrl,
    siteName: 'WikiMe',
    title: 'WikiMe — External Knowledge Memory',
    description:
      'Capture links, transcripts, and notes with verifiable recall and source provenance.',
  },
  twitter: {
    card: 'summary_large_image',
    title: 'WikiMe — External Knowledge Memory',
    description:
      'Capture links, transcripts, and notes with verifiable recall and source provenance.',
  },
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html
      lang="en"
      suppressHydrationWarning
      className={`${ibmPlexSans.variable} ${ibmPlexMono.variable} ${brandNewsreader.variable}`}
    >
      <body
        suppressHydrationWarning
        className="font-sans antialiased bg-[var(--bg-page,#000000)] text-[var(--text-primary,#EDEDED)]"
      >
        <ThemeProvider>
          <QueryProvider>{children}</QueryProvider>
        </ThemeProvider>
      </body>
    </html>
  );
}
