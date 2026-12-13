import type { Metadata } from 'next';
import { SettingsView } from '@/components/settings/SettingsView';

export const metadata: Metadata = {
  title: 'Settings — WikiMe',
  description:
    'Manage your WikiMe profile, connected sign-in methods, privacy preferences, and workspace defaults.',
};

export default function SettingsPage() {
  return <SettingsView />;
}
