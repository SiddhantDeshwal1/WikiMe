import { Inter, Newsreader } from 'next/font/google';

export const marketingNewsreader = Newsreader({
  subsets: ['latin'],
  weight: ['400', '500'],
  style: ['normal', 'italic'],
  variable: '--font-marketing-serif',
  display: 'swap',
});

export const marketingInter = Inter({
  subsets: ['latin'],
  weight: ['400', '500', '600'],
  variable: '--font-marketing-sans',
  display: 'swap',
});
