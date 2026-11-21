'use client';
import { useEffect, useState } from 'react';
import { applyTheme, THEME_EVENT } from '@/lib/theme';
import { Icon } from './ui';

export default function ThemeToggle() {
  const [theme, setTheme] = useState<'dark' | 'light'>('dark');
  useEffect(() => {
    const sync = () => setTheme(document.documentElement.dataset.theme === 'light' ? 'light' : 'dark');
    sync();
    window.addEventListener(THEME_EVENT, sync); // the account menu can change the theme too
    return () => window.removeEventListener(THEME_EVENT, sync);
  }, []);
  const next = theme === 'dark' ? 'light' : 'dark';
  return (
    <button type="button" className="btn btn-ghost btn-icon" onClick={() => applyTheme(next)} aria-label={`Switch to ${next} theme`} title="Toggle theme">
      <Icon name={theme === 'dark' ? 'sun' : 'moon'} />
    </button>
  );
}
