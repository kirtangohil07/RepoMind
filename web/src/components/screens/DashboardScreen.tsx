'use client';
import { useMemo, useState } from 'react';
import { Link } from '@/lib/nav';
import { api, ApiError } from '@/lib/api';
import { formatNumber, languageShares, relativeTime, shortSha, statusMeta } from '@/lib/format';
import type { Repository } from '@/lib/types';
import { usePolling } from '@/lib/hooks';
import AppHeader from '../AppHeader';
import AnalyzeForm from '../AnalyzeForm';
import { Dialog, ErrorBanner, Icon, Spinner, StatusBadge, useToast } from '../ui';

const LANG_COLORS = ['#7c8cff', '#c084fc', '#4ade80', '#fbbf24', '#f472b6', '#7dd3fc'];

function RepoCard({ repo, onReindex, onDelete, busy }: { repo: Repository; onReindex: (r: Repository) => void; onDelete: (r: Repository) => void; busy: boolean }) {
  const meta = statusMeta(repo.status);
  const shares = languageShares(repo.languages, 4);
  const href = meta.usable || meta.active ? `/repos/${repo.id}` : repo.status === 'pending' ? `/repos/${repo.id}/setup` : `/repos/${repo.id}`;
  return (
    <article className="card repo-card" aria-label={repo.full_name}>
      <div style={{ display: 'flex', justifyContent: 'space-between', gap: 10, alignItems: 'flex-start' }}>
        <h2><span className="owner">{repo.owner} / </span><Link href={`/repos/${repo.id}`}>{repo.name}</Link></h2>
        <StatusBadge status={repo.status} />
      </div>
      <p className="repo-desc">{repo.description || 'No description provided.'}</p>

      {meta.active ? (
        <div>
          <div className="progress" role="progressbar" aria-label={`Indexing ${repo.full_name}`} aria-valuemin={0} aria-valuemax={100} aria-valuenow={repo.job?.progress ?? 0}><span style={{ width: `${repo.job?.progress ?? 3}%` }} /></div>
          <p className="help" style={{ marginTop: 6 }}>{repo.job?.current_step ? `Step: ${repo.job.current_step}` : 'Queued'} · {repo.job?.progress ?? 0}%</p>
        </div>
      ) : repo.error && !meta.usable ? (
        <p className="error-text">{repo.error.message}</p>
      ) : (
        <>
          <div className="lang-bar" role="img" aria-label={`Languages: ${shares.map((s) => `${s.name} ${s.pct}%`).join(', ') || 'none detected'}`}>
            {shares.map((s, i) => <span key={s.name} style={{ width: `${s.pct}%`, background: LANG_COLORS[i % LANG_COLORS.length] }} />)}
          </div>
          <div className="lang-legend">{shares.map((s, i) => <span key={s.name}><i style={{ background: LANG_COLORS[i % LANG_COLORS.length] }} />{s.name} {s.pct}%</span>)}</div>
        </>
      )}

      {repo.frameworks.length ? <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>{repo.frameworks.slice(0, 5).map((f) => <span key={f} className="chip">{f}</span>)}</div> : null}
      <div className="meta">
        <span title="Last indexed commit">Commit <b><code>{shortSha(repo.indexed_commit_sha)}</code></b></span>
        <span>Files <b>{formatNumber(repo.file_count)}</b></span>
        <span>Chunks <b>{formatNumber(repo.chunk_count)}</b></span>
        <span title={repo.last_indexed_at ?? ''}>Indexed <b>{relativeTime(repo.last_indexed_at)}</b></span>
        {repo.status === 'ready' && !repo.up_to_date && repo.commit_sha ? <span className="chip" title="The repository has new commits">update available</span> : null}
      </div>
      <div className="card-actions">
        <Link href={href} className="btn btn-primary btn-sm"><Icon name="message" />{meta.usable ? 'Open' : 'View'}</Link>
        <button type="button" className="btn btn-sm" onClick={() => onReindex(repo)} disabled={busy || meta.active} aria-label={`Re-index ${repo.full_name}`}>
          {busy ? <Spinner /> : <Icon name="refresh" />}Re-index
        </button>
        <button type="button" className="btn btn-sm btn-danger btn-icon" onClick={() => onDelete(repo)} disabled={busy} aria-label={`Delete ${repo.full_name}`}><Icon name="trash" /></button>
      </div>
    </article>
  );
}

export default function DashboardScreen() {
  const toast = useToast();
  const [q, setQ] = useState('');
  const [busyId, setBusyId] = useState<string | null>(null);
  const [confirm, setConfirm] = useState<Repository | null>(null);
  const { data, error, loading, refresh } = usePolling((s) => api.listRepositories(s), {
    intervalMs: (d) => (d?.repositories.some((r) => statusMeta(r.status).active) ? 1800 : 8000),
  });
  const repos = data?.repositories ?? [];
  const shown = useMemo(() => {
    const needle = q.trim().toLowerCase();
    return repos.filter((r) => !needle || `${r.full_name} ${r.description ?? ''} ${r.frameworks.join(' ')}`.toLowerCase().includes(needle));
  }, [repos, q]);

  async function reindex(r: Repository) {
    setBusyId(r.id);
    try {
      const res = await api.startIndex(r.id);
      toast.push('ok', res.already_running ? 'Indexing is already running.' : `Re-indexing ${r.full_name}…`);
      refresh();
    } catch (e) { toast.push('bad', (e as ApiError).message); }
    setBusyId(null);
  }
  async function remove(r: Repository) {
    setBusyId(r.id);
    try {
      await api.deleteRepository(r.id);
      toast.push('ok', `Deleted ${r.full_name}.`);
      setConfirm(null);
      refresh();
    } catch (e) { toast.push('bad', (e as ApiError).message); }
    setBusyId(null);
  }

  return (
    <div className="app">
      <AppHeader />
      <main id="main" className="container">
        <div className="page-head">
          <h1>Repositories</h1>
          <span className="help">{repos.length ? `${repos.length} indexed` : ''}</span>
        </div>
        {error && !data ? <ErrorBanner title="Could not load your repositories" onRetry={refresh}>{(error as ApiError).message}</ErrorBanner> : null}
        {repos.length > 0 && (
          <div className="toolbar">
            <label className="sr-only" htmlFor="repo-filter">Filter repositories</label>
            <input id="repo-filter" className="input" type="search" placeholder="Filter by name, description or framework…" value={q} onChange={(e) => setQ(e.target.value)} />
          </div>
        )}
        {loading && !data ? <p className="help"><Spinner label="Loading" /> Loading repositories…</p> : null}
        {data && repos.length === 0 ? (
          <div className="empty card">
            <Icon name="github" size={34} />
            <h2>No repositories yet</h2>
            <p>Paste a public GitHub URL to index a codebase and start asking questions about it.</p>
            <div style={{ marginTop: 20 }}><AnalyzeForm compact /></div>
          </div>
        ) : null}
        {repos.length > 0 && shown.length === 0 ? <p className="empty">No repositories match “{q}”.</p> : null}
        <div className="repo-grid">
          {shown.map((r) => <RepoCard key={r.id} repo={r} busy={busyId === r.id} onReindex={reindex} onDelete={setConfirm} />)}
        </div>
      </main>

      <Dialog open={confirm !== null} onClose={() => setConfirm(null)} title="Delete repository?">
        <p>This permanently removes <strong>{confirm?.full_name}</strong>, its search index and all conversations about it. The GitHub repository itself is not affected.</p>
        <div className="dialog-actions">
          <button type="button" className="btn" onClick={() => setConfirm(null)} data-autofocus>Cancel</button>
          <button type="button" className="btn btn-danger" onClick={() => confirm && void remove(confirm)} disabled={busyId !== null}>
            {busyId ? <Spinner /> : <Icon name="trash" />}Delete
          </button>
        </div>
      </Dialog>
    </div>
  );
}
