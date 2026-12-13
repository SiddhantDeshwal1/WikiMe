import type { Metadata } from 'next';
import { ProfileView } from '@/components/profile/ProfileView';

export const metadata: Metadata = {
  title: 'Profile & Token Usage — WikiMe',
  description: 'Inspect your account identity, workspace context, and daily AI chat token usage.',
};

export default function ProfilePage() {
  return <ProfileView />;
}
