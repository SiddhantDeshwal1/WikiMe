import type { Metadata } from 'next';
import { SubscriptionSettingsView } from '@/components/settings/SubscriptionSettingsView';

export const metadata: Metadata = {
  title: 'Manage Subscriptions — Settings — WikiMe',
  description:
    'Review your workspace preview status, illustrative plan tiers, and invoice history.',
};

export default function SettingsSubscriptionPage() {
  return <SubscriptionSettingsView />;
}
