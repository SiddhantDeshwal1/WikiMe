'use client';

import React, { useState } from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { Brain, AlertCircle, ArrowRight, Loader2 } from 'lucide-react';
import { authStore } from '@/stores/authStore';

export function RegisterForm() {
  const router = useRouter();
  const [name, setName] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [isLoading, setIsLoading] = useState(false);

  const validateForm = () => {
    if (!name.trim()) {
      setError('Name is required');
      return false;
    }
    if (name.trim().length < 2) {
      setError('Name must be at least 2 characters');
      return false;
    }
    if (!email.trim()) {
      setError('Email is required');
      return false;
    }
    const emailRegex = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
    if (!emailRegex.test(email.trim())) {
      setError('Please enter a valid email address');
      return false;
    }
    if (!password) {
      setError('Password is required');
      return false;
    }
    if (password.length < 6) {
      setError('Password must be at least 6 characters');
      return false;
    }
    setError(null);
    return true;
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!validateForm()) return;

    setIsLoading(true);
    try {
      // Simulate account registration
      await new Promise((resolve) => setTimeout(resolve, 350));
      authStore.setAuth(
        'mock_jwt_token',
        {
          id: 'usr_' + Math.random().toString(36).substring(2, 9),
          name: name.trim(),
        },
        { id: 'ws_default' }
      );
      router.push('/chat');
    } catch {
      setError('Account creation failed. Please try again.');
    } finally {
      setIsLoading(false);
    }
  };

  const handleGuestBypass = () => {
    authStore.setAuth(
      'mock_jwt_token',
      { id: 'usr_man37', name: 'Man37' },
      { id: 'ws_default' }
    );
    router.push('/chat');
  };

  return (
    <div className="w-full max-w-md bg-[#0D0D0D] border border-[#1A1A1A] rounded-[16px] p-8 shadow-2xl">
      {/* Header */}
      <div className="flex flex-col items-center text-center mb-6">
        <div className="w-8 h-8 rounded-lg bg-[#161616] border border-[#242424] flex items-center justify-center mb-3 text-[#EDEDED]">
          <Brain className="w-5 h-5 text-[#EDEDED]" />
        </div>
        <h1 className="text-[22px] font-medium text-[#EDEDED] tracking-tight">
          Create an account
        </h1>
        <p className="text-[14px] text-[#B4B4B4] mt-1">
          Start building your autonomous second brain
        </p>
      </div>

      {/* Inline Error Alert */}
      {error && (
        <div
          role="alert"
          className="mb-5 p-3 rounded-lg bg-[#1B1212] border border-[#3E1A1A] text-[#F87171] text-xs flex items-center gap-2.5 animate-in fade-in duration-200"
        >
          <AlertCircle className="w-4 h-4 shrink-0 text-[#F87171]" />
          <span>{error}</span>
        </div>
      )}

      {/* Registration Form */}
      <form onSubmit={handleSubmit} className="space-y-4">
        <div>
          <label
            htmlFor="name"
            className="block text-xs font-medium text-[#B4B4B4] mb-1.5"
          >
            Name
          </label>
          <input
            id="name"
            type="text"
            value={name}
            onChange={(e) => {
              setName(e.target.value);
              if (error) setError(null);
            }}
            placeholder="Man37"
            disabled={isLoading}
            className="w-full h-11 px-3.5 rounded-lg bg-[#1B1B1B] border border-[#292929] text-[#EDEDED] text-sm placeholder:text-[#666666] focus:border-[#444444] focus:outline-none transition-colors disabled:opacity-50"
          />
        </div>

        <div>
          <label
            htmlFor="email"
            className="block text-xs font-medium text-[#B4B4B4] mb-1.5"
          >
            Email
          </label>
          <input
            id="email"
            type="email"
            value={email}
            onChange={(e) => {
              setEmail(e.target.value);
              if (error) setError(null);
            }}
            placeholder="name@example.com"
            disabled={isLoading}
            className="w-full h-11 px-3.5 rounded-lg bg-[#1B1B1B] border border-[#292929] text-[#EDEDED] text-sm placeholder:text-[#666666] focus:border-[#444444] focus:outline-none transition-colors disabled:opacity-50"
          />
        </div>

        <div>
          <label
            htmlFor="password"
            className="block text-xs font-medium text-[#B4B4B4] mb-1.5"
          >
            Password
          </label>
          <input
            id="password"
            type="password"
            value={password}
            onChange={(e) => {
              setPassword(e.target.value);
              if (error) setError(null);
            }}
            placeholder="••••••••"
            disabled={isLoading}
            className="w-full h-11 px-3.5 rounded-lg bg-[#1B1B1B] border border-[#292929] text-[#EDEDED] text-sm placeholder:text-[#666666] focus:border-[#444444] focus:outline-none transition-colors disabled:opacity-50"
          />
        </div>

        <button
          type="submit"
          disabled={isLoading}
          className="w-full h-[44px] rounded-lg bg-[#EDEDED] text-[#000000] font-semibold text-sm hover:bg-[#D0D0D0] transition-colors flex items-center justify-center gap-2 cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed mt-2"
        >
          {isLoading ? (
            <>
              <Loader2 className="w-4 h-4 animate-spin" />
              <span>Creating account...</span>
            </>
          ) : (
            <>
              <span>Create Account</span>
              <ArrowRight className="w-4 h-4" />
            </>
          )}
        </button>
      </form>

      {/* Separator */}
      <div className="relative my-6 flex items-center justify-center">
        <div className="absolute inset-0 flex items-center">
          <div className="w-full border-t border-[#1F1F1F]" />
        </div>
        <span className="relative bg-[#0D0D0D] px-3 text-xs uppercase tracking-wider text-[#666666]">
          or
        </span>
      </div>

      {/* Dev Bypass Button */}
      <button
        type="button"
        onClick={handleGuestBypass}
        className="w-full h-[44px] rounded-lg bg-[#1B1B1B] border border-[#292929] text-[#B4B4B4] font-medium text-sm hover:bg-[#252525] hover:text-[#EDEDED] transition-colors flex items-center justify-center gap-2 cursor-pointer"
      >
        Continue as Guest (Dev Bypass)
      </button>

      {/* Footer Link */}
      <div className="mt-6 text-center text-xs text-[#666666]">
        Already have an account?{' '}
        <Link
          href="/login"
          className="text-[#EDEDED] font-medium underline underline-offset-4 hover:text-white transition-colors"
        >
          Sign in
        </Link>
      </div>
    </div>
  );
}
