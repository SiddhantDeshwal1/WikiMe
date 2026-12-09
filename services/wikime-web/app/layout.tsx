import type { Metadata } from 'next';
import { IBM_Plex_Sans, IBM_Plex_Mono } from 'next/font/google';
import './globals.css';
import { ThemeProvider } from '@/providers/ThemeProvider';
import { QueryProvider } from '@/providers/QueryProvider';

const ibmPlexSans = IBM_Plex_Sans({
  subsets: ['latin'],
  weight: ['300', '400', '500', '600'],
  variable: '--font-ibm-plex-sans',
  display: 'swap',
});

const ibmPlexMono = IBM_Plex_Mono({
  subsets: ['latin'],
  weight: ['400', '500'],
  variable: '--font-ibm-plex-mono',
  display: 'swap',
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
      className={`${ibmPlexSans.variable} ${ibmPlexMono.variable}`}
    >
      <body
        suppressHydrationWarning
        className="font-sans antialiased bg-[var(--bg-page,#141415)] text-[var(--text-primary,#EDEDED)]"
      >
        <ThemeProvider>
          <QueryProvider>{children}</QueryProvider>
        </ThemeProvider>
      </body>
    </html>
  );
}
