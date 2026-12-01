import { Metadata } from 'next';
import { TriageDashboard } from '@/components/triage/TriageDashboard';

export const metadata: Metadata = {
  title: 'Dead-Letter Scraping Triage — WikiMe',
  description:
    'Inspect failed scraping jobs and recover content via manual paste without CAPTCHA bypasses.',
};

export default function TriagePage() {
  return <TriageDashboard />;
}
