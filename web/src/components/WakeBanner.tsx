'use client';
import { useEffect, useState } from 'react';
import { wakeBackend } from '@/lib/api';

/**
 * Free hosting puts the backend to sleep when idle. On page load we start waking it right away, and while any
 * request is waiting for it (see fetchWaking in lib/api.ts) this banner explains the pause instead of an error.
 */
export default function WakeBanner() {
  const [waking, setWaking] = useState(false);
  const [seconds, setSeconds] = useState(0);

  useEffect(() => {
    const onWaking = (e: Event) => setWaking(Boolean((e as CustomEvent<boolean>).detail));
    window.addEventListener('repomind:waking', onWaking);
    wakeBackend();
    return () => window.removeEventListener('repomind:waking', onWaking);
  }, []);

  useEffect(() => {
    if (!waking) { setSeconds(0); return; }
    const t = setInterval(() => setSeconds((s) => s + 1), 1000);
    return () => clearInterval(t);
  }, [waking]);

  if (!waking) return null;
  return (
    <div role="status" aria-live="polite" style={{
      position: 'fixed', left: '50%', bottom: 20, transform: 'translateX(-50%)', zIndex: 1000,
      maxWidth: 'calc(100vw - 32px)', display: 'flex', alignItems: 'center', gap: 10,
      padding: '10px 16px', borderRadius: 10, background: 'var(--bg-elev)', color: 'var(--text)',
      border: '1px solid var(--border-strong)', boxShadow: '0 8px 24px rgba(0,0,0,.25)', fontSize: 14,
    }}>
      <span aria-hidden style={{
        width: 14, height: 14, flex: 'none', borderRadius: '50%', border: '2px solid var(--accent)',
        borderTopColor: 'transparent', animation: 'repomind-spin 0.8s linear infinite',
      }} />
      <span>
        Waking up the server{seconds > 0 ? ` (${seconds}s)` : ''}. It sleeps when idle and takes up to 2 minutes to start;
        your request will continue automatically.
      </span>
      <style>{'@keyframes repomind-spin{to{transform:rotate(360deg)}}'}</style>
    </div>
  );
}
