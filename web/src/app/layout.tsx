import type { Metadata, Viewport } from 'next';
import type { ReactNode } from 'react';
import './globals.css';
import './features.css';
import Providers from '@/components/Providers';

export const metadata: Metadata = {
  title: { default: 'RepoMind — chat with any GitHub repository', template: '%s · RepoMind' },
  description: 'Index a public GitHub repository and ask questions about its code, architecture and dependencies, with citations to the real files.',
};

export const viewport: Viewport = {
  themeColor: [{ media: '(prefers-color-scheme: dark)', color: '#0b0d12' }, { media: '(prefers-color-scheme: light)', color: '#ffffff' }],
};

// Runs before first paint so the saved (or system) theme is applied without a flash. Static string, no user input.
const THEME_SCRIPT = `try{var t=localStorage.getItem('repomind-theme');if(t!=='light'&&t!=='dark'){t=window.matchMedia('(prefers-color-scheme: light)').matches?'light':'dark'}document.documentElement.dataset.theme=t}catch(e){}`;

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en" data-theme="dark" suppressHydrationWarning>
      <head><script dangerouslySetInnerHTML={{ __html: THEME_SCRIPT }} /></head>
      <body>
        <a className="skip-link" href="#main">Skip to content</a>
        <Providers>{children}</Providers>
      </body>
    </html>
  );
}
