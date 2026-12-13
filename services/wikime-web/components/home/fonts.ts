import localFont from 'next/font/local';

export const marketingNewsreader = localFont({
  src: [
    {
      path: '../../app/fonts/newsreader-latin.woff2',
      weight: '400 500',
      style: 'normal',
    },
    {
      path: '../../app/fonts/newsreader-italic-latin.woff2',
      weight: '400 500',
      style: 'italic',
    },
  ],
  variable: '--font-marketing-serif',
  display: 'swap',
  fallback: ['Georgia', 'serif'],
});

export const marketingInter = localFont({
  src: '../../app/fonts/inter-latin.woff2',
  weight: '400 600',
  style: 'normal',
  variable: '--font-marketing-sans',
  display: 'swap',
  fallback: ['ui-sans-serif', 'system-ui', '-apple-system', 'sans-serif'],
});

export const marketingFooterOutfit = localFont({
  src: '../../app/fonts/outfit-latin.woff2',
  weight: '400 900',
  style: 'normal',
  variable: '--font-footer-sans',
  display: 'swap',
  fallback: ['Outfit', 'Poppins', 'Urbanist', 'sans-serif'],
});
