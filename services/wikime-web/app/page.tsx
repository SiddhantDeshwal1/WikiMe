import type { Metadata } from 'next';
import { LandingPage } from '@/components/home/LandingPage';
import { AuthGuard } from '@/providers/AuthGuard';

export const metadata: Metadata = {
  title: 'WikiMe — Personal knowledge and verifiable recall',
  description:
    'Save links, notes, and transcripts in one structured index with source citations and conflict review',
  openGraph: {
    title: 'WikiMe — Personal knowledge and verifiable recall',
    description:
      'Save links, notes, and transcripts in one structured index with source citations and conflict review',
    type: 'website',
  },
};

export default function HomePage() {
  return (
    <AuthGuard>
      <LandingPage />
    </AuthGuard>
  );
}
