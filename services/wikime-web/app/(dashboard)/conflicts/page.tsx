import { Metadata } from 'next';
import { ConflictResolutionDrawer } from '@/components/conflict/ConflictResolutionDrawer';

export const metadata: Metadata = {
  title: 'Conflict Resolution — WikiMe',
  description: 'Reconcile overlapping or contradictory knowledge claims before indexing.',
};

export default function ConflictsPage() {
  return <ConflictResolutionDrawer />;
}
