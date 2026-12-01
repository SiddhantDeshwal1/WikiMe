import type { Metadata } from 'next';
import { RegisterForm } from '@/components/auth/RegisterForm';

export const metadata: Metadata = {
  title: 'Create Account — WikiMe',
  description: 'Create your account to start your autonomous second brain',
};

export default function RegisterPage() {
  return <RegisterForm />;
}
