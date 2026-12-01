import type { Metadata } from 'next';
import { LoginForm } from '@/components/auth/LoginForm';

export const metadata: Metadata = {
  title: 'Sign In — WikiMe',
  description: 'Sign in to access your autonomous second brain',
};

export default function LoginPage() {
  return <LoginForm />;
}
