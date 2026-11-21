'use client';
import { useCallback, useEffect, useRef, useState } from 'react';

export function useDebounced<T>(value: T, ms = 250): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return v;
}

/** localStorage-backed state that is safe during server rendering (reads after mount). */
export function useLocalStorage<T>(key: string, initial: T): [T, (v: T) => void] {
  const [value, setValue] = useState<T>(initial);
  useEffect(() => {
    try {
      const raw = window.localStorage.getItem(key);
      if (raw !== null) setValue(JSON.parse(raw) as T);
    } catch { /* storage unavailable or corrupt: keep the default */ }
  }, [key]);
  const set = useCallback((v: T) => {
    setValue(v);
    try { window.localStorage.setItem(key, JSON.stringify(v)); } catch { /* ignore quota/private mode */ }
  }, [key]);
  return [value, set];
}

export interface PollOptions<T> {
  /** ms between requests; return null/0 to stop polling (e.g. once a job has finished). */
  intervalMs: number | ((data: T | null) => number | null);
  enabled?: boolean;
  /** Changing the key restarts the loop (use for the resource id). */
  key?: unknown;
}

/** Fetch now, then keep re-fetching. Cancels in-flight requests on unmount / key change. */
export function usePolling<T>(fetcher: (signal: AbortSignal) => Promise<T>, opts: PollOptions<T>) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<Error | null>(null);
  const [loading, setLoading] = useState(true);
  const [nonce, setNonce] = useState(0);
  const fetcherRef = useRef(fetcher);
  const intervalRef = useRef(opts.intervalMs);
  const dataRef = useRef<T | null>(null);
  fetcherRef.current = fetcher;
  intervalRef.current = opts.intervalMs;
  const enabled = opts.enabled !== false;

  useEffect(() => {
    if (!enabled) return;
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const ctrl = new AbortController();
    const tick = async () => {
      let failed = false;
      try {
        const d = await fetcherRef.current(ctrl.signal);
        if (!alive) return;
        dataRef.current = d;
        setData(d);
        setError(null);
      } catch (e) {
        if (!alive || (e as Error)?.name === 'AbortError') return;
        failed = true;
        setError(e as Error);
      }
      if (alive) setLoading(false);
      if (!alive) return;
      const iv = typeof intervalRef.current === 'function' ? intervalRef.current(dataRef.current) : intervalRef.current;
      if (iv && iv > 0) timer = setTimeout(tick, failed ? Math.min(iv * 3, 15000) : iv);
    };
    tick();
    return () => { alive = false; ctrl.abort(); if (timer) clearTimeout(timer); };
  }, [enabled, opts.key, nonce]);

  const refresh = useCallback(() => setNonce((n) => n + 1), []);
  return { data, error, loading, refresh, setData };
}

/** True when the key press should be ignored because the user is typing somewhere. */
export function isTypingTarget(t: EventTarget | null): boolean {
  const el = t as HTMLElement | null;
  if (!el || !el.tagName) return false;
  return el.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(el.tagName);
}
