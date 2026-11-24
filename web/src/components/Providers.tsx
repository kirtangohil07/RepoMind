'use client';
import type { ReactNode } from 'react';
import { AuthProvider } from './Auth';
import { ToastProvider } from './ui';
import WakeBanner from './WakeBanner';

export default function Providers({ children }: { children: ReactNode }) {
  return <ToastProvider><AuthProvider>{children}<WakeBanner /></AuthProvider></ToastProvider>;
}
