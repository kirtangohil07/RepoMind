import type { Repository, RepoStatus } from './types';

export const shortSha = (sha: string | null | undefined): string => (sha ? sha.slice(0, 7) : '—');

export function formatBytes(n: number | null | undefined): string {
  if (!n || n < 0) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB'];
  let v = n, i = 0;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return `${v >= 100 || i === 0 ? Math.round(v) : v.toFixed(1)} ${units[i]}`;
}

export function formatNumber(n: number | null | undefined): string {
  return new Intl.NumberFormat('en-US').format(n ?? 0);
}

export function relativeTime(iso: string | null | undefined, now: Date = new Date()): string {
  if (!iso) return 'never';
  const t = new Date(iso).getTime();
  if (Number.isNaN(t)) return 'unknown';
  const s = Math.round((now.getTime() - t) / 1000);
  if (s < 45) return 'just now';
  const steps: Array<[number, string]> = [[60, 'minute'], [3600, 'hour'], [86400, 'day'], [2592000, 'month'], [31536000, 'year']];
  if (s < 3600) return plural(Math.round(s / 60), 'minute') + ' ago';
  if (s < 86400) return plural(Math.round(s / 3600), 'hour') + ' ago';
  if (s < 2592000) return plural(Math.round(s / 86400), 'day') + ' ago';
  if (s < 31536000) return plural(Math.round(s / 2592000), 'month') + ' ago';
  return plural(Math.round(s / steps[4][0]), 'year') + ' ago';
}

export const plural = (n: number, word: string): string => `${n} ${word}${n === 1 ? '' : 's'}`;

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds == null) return '';
  if (seconds < 1) return '<1s';
  if (seconds < 60) return `${Math.round(seconds)}s`;
  return `${Math.floor(seconds / 60)}m ${Math.round(seconds % 60)}s`;
}

export interface StatusMeta { label: string; tone: 'ok' | 'busy' | 'warn' | 'bad' | 'idle'; active: boolean; usable: boolean }

const STATUS: Record<RepoStatus, StatusMeta> = {
  ready: { label: 'Ready', tone: 'ok', active: false, usable: true },
  stale: { label: 'Needs re-index', tone: 'warn', active: false, usable: true },
  queued: { label: 'Queued', tone: 'busy', active: true, usable: false },
  indexing: { label: 'Indexing', tone: 'busy', active: true, usable: false },
  pending: { label: 'Not indexed', tone: 'idle', active: false, usable: false },
  failed: { label: 'Failed', tone: 'bad', active: false, usable: false },
  cancelled: { label: 'Cancelled', tone: 'idle', active: false, usable: false },
};

export const statusMeta = (s: string): StatusMeta => STATUS[s as RepoStatus] ?? STATUS.pending;

/** Top languages as percentages (largest first). */
export function languageShares(languages: Record<string, number> | undefined, top = 4): Array<{ name: string; pct: number }> {
  const entries = Object.entries(languages ?? {}).filter(([, v]) => v > 0).sort((a, b) => b[1] - a[1]);
  const total = entries.reduce((a, [, v]) => a + v, 0);
  if (!total) return [];
  const shown = entries.slice(0, top).map(([name, v]) => ({ name, pct: Math.round((v / total) * 100) }));
  const rest = entries.slice(top).reduce((a, [, v]) => a + v, 0);
  if (rest) shown.push({ name: 'other', pct: Math.max(1, Math.round((rest / total) * 100)) });
  return shown;
}

/** Friendly wording for API error codes (the server message is still shown as detail where useful). */
export function describeError(code: string, fallback: string): { title: string; hint?: string } {
  switch (code) {
    case 'invalid_github_url': return { title: 'That is not a valid GitHub repository URL', hint: 'Use the form https://github.com/owner/repository' };
    case 'repository_not_found': return { title: 'Repository not found', hint: 'Check the spelling, and make sure the repository is public.' };
    case 'repository_inaccessible': return { title: 'This repository cannot be accessed', hint: 'It may be private. Only public repositories are supported.' };
    case 'repository_empty': return { title: 'This repository is empty' };
    case 'repository_too_large': return { title: 'This repository is too large to index', hint: fallback };
    case 'unsupported_repository': return { title: 'No supported source files found', hint: fallback };
    case 'github_rate_limited': return { title: 'GitHub rate limit reached', hint: 'Wait a few minutes and try again.' };
    case 'rate_limited': return { title: 'Slow down a little', hint: fallback };
    case 'network_error': return { title: 'Cannot reach the server', hint: 'Check that the backend is running.' };
    case 'provider_not_configured': return { title: 'AI provider not configured', hint: fallback };
    case 'queue_unavailable': return { title: 'Background queue unavailable', hint: 'Please try again in a moment.' };
    case 'indexing_failed': return { title: 'Indexing failed', hint: fallback };
    default: return { title: fallback || 'Something went wrong' };
  }
}

export const repoPath = (r: Pick<Repository, 'id'>): string => `/repos/${r.id}`;
