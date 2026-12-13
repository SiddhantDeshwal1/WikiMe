import type { Metadata } from 'next';
import { PrivacySettingsView } from '@/components/settings/PrivacySettingsView';

export const metadata: Metadata = {
  title: 'Privacy — Settings — WikiMe',
  description: 'Manage testing data sharing preferences and temporary chat mode.',
};

export default function SettingsPrivacyPage() {
  return <PrivacySettingsView />;
}
