import type { Metadata } from 'next';
import { AccountSettingsView } from '@/components/settings/AccountSettingsView';

export const metadata: Metadata = {
  title: 'Accounts — Settings — WikiMe',
  description:
    'Manage your WikiMe display name, verified email identity, and connected sign-in methods.',
};

export default function SettingsAccountPage() {
  return <AccountSettingsView />;
}
