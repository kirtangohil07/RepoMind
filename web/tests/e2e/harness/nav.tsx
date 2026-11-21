/**
 * Browser-test replacement for src/lib/nav.ts: the same primitives backed by a hash router, so the real screens run
 * unchanged in a plain static page (no Next.js server needed). Only used by tests/e2e.
 */
import { createContext, createElement, useContext, useEffect, useState, type AnchorHTMLAttributes, type ReactNode } from 'react';

const read = () => {
  const raw = window.location.hash.replace(/^#/, '') || '/';
  const [path, query = ''] = raw.split('?');
  return { path: path || '/', query };
};

function useLocation() {
  const [loc, setLoc] = useState(read());
  useEffect(() => {
    const on = () => setLoc(read());
    window.addEventListener('hashchange', on);
    return () => window.removeEventListener('hashchange', on);
  }, []);
  return loc;
}

const ParamsCtx = createContext<Record<string, string>>({});
export const ParamsProvider = ({ params, children }: { params: Record<string, string>; children?: ReactNode }) =>
  createElement(ParamsCtx.Provider, { value: params }, children);

export function matchRoute<T>(path: string, table: Array<[string, T]>): { value: T; params: Record<string, string> } | null {
  for (const [pattern, value] of table) {
    const names: string[] = [];
    const rx = new RegExp('^' + pattern.replace(/:(\w+)/g, (_, n) => { names.push(n); return '([^/]+)'; }) + '/?$');
    const m = rx.exec(path);
    if (m) return { value, params: Object.fromEntries(names.map((n, i) => [n, decodeURIComponent(m[i + 1])])) };
  }
  return null;
}

export function Link({ href, children, ...rest }: AnchorHTMLAttributes<HTMLAnchorElement> & { href: string }) {
  const [path, anchor] = href.split('#');
  const target = href.startsWith('/#') ? '/' : path;
  return createElement('a', {
    ...rest, href: '#' + target,
    onClick: (e: any) => {
      rest.onClick?.(e);
      if (anchor) setTimeout(() => document.getElementById(anchor)?.scrollIntoView(), 30);
    },
  }, children);
}

export function useRouter() {
  return {
    push: (p: string) => { window.location.hash = p; },
    replace: (p: string) => window.location.replace('#' + p),
    back: () => window.history.back(), refresh: () => undefined, prefetch: () => undefined, forward: () => window.history.forward(),
  };
}
export const usePathname = () => useLocation().path;
export const useSearchParams = () => new URLSearchParams(useLocation().query);
export const useParams = () => useContext(ParamsCtx);
