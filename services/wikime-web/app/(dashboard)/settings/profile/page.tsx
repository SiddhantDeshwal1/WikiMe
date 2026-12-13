import type { Metadata } from 'next';
import { ProfileView } from '@/components/profile/ProfileView';

export const metadata: Metadata = {
  title: 'Profile — Settings — WikiMe',
  description: 'Inspect your account profile and daily AI chat token usage.',
};

export default function SettingsProfilePage() {
  return <ProfileView />;
}
