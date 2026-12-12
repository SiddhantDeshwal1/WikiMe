import localFont from 'next/font/local';

export const authInter = localFont({
  src: '../../app/fonts/inter-latin.woff2',
  weight: '400 600',
  style: 'normal',
  variable: '--font-auth-sans',
  display: 'swap',
  fallback: ['ui-sans-serif', 'system-ui', '-apple-system', 'sans-serif'],
});
