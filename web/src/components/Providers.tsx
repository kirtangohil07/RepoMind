'use client';
import type { ReactNode } from 'react';
import { AuthProvider } from './Auth';
import { ToastProvider } from './ui';
import WakeBanner from './WakeBanner';

export default function Providers({ children }: { children: ReactNode }) {
  // WakeBanner sits outside AuthProvider: the sign-in check is often the request waiting on a sleeping
  // backend, and AuthProvider shows only its loading screen until that check returns.
  return <ToastProvider><AuthProvider>{children}</AuthProvider><WakeBanner /></ToastProvider>;
}
