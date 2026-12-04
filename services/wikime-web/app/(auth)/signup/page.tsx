import type { Metadata } from 'next';
import { SignupFlow } from '@/components/auth/SignupFlow';

export const metadata: Metadata = {
  title: 'Create Account — WikiMe',
  description: 'Create your WikiMe account to start your personal knowledge and recall index',
};

export default function SignupPage() {
  return <SignupFlow />;
}
