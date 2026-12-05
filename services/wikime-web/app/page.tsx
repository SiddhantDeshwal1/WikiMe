import type { Metadata } from 'next';
import { LandingPage } from '@/components/home/LandingPage';
import { AuthGuard } from '@/providers/AuthGuard';

export const metadata: Metadata = {
  title: 'WikiMe — Personal Knowledge & Verifiable Recall',
  description:
    'Save links, notes, and transcripts in one structured index with verifiable recall, source provenance, and conflict-aware curation.',
  openGraph: {
    title: 'WikiMe — Personal Knowledge & Verifiable Recall',
    description:
      'Save links, notes, and transcripts in one structured index with verifiable recall, source provenance, and conflict-aware curation.',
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
