'use client';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { api, ApiError, reviewsApi, type CommitInfo, type Finding, type PullInfo, type ReviewDetail, type ReviewSummary } from '@/lib/api';
import { relativeTime, shortSha, plural } from '@/lib/format';
import { useLocalStorage } from '@/lib/hooks';
import { Link } from '@/lib/nav';
import type { Repository } from '@/lib/types';
import AppHeader from '@/components/AppHeader';
import { ErrorBanner, Icon, Spinner, useToast } from '@/components/ui';

type ChangeTab = 'commits' | 'pulls';
const RISK_TONE = { low: 'ok', medium: 'warn', high: 'bad' } as const;
const SEV_ORDER = ['critical', 'high', 'medium', 'low', 'info'] as const;

export default function ReviewsPage() {
  const toast = useToast();
  const [repos, setRepos] = useState<Repository[] | null>(null);
  const [repoId, setRepoId] = useLocalStorage<string>('repomind:reviews:repo', '');
  const [tab, setTab] = useState<ChangeTab>('commits');
  const [changes, setChanges] = useState<{ commits: CommitInfo[]; pulls: PullInfo[] } | null>(null);
  const [changesError, setChangesError] = useState<ApiError | null>(null);
  const [reviews, setReviews] = useState<ReviewSummary[]>([]);
  const [selected, setSelected] = useState<ReviewDetail | null>(null);
  const [running, setRunning] = useState<string | null>(null); // ref being reviewed
  const [error, setError] = useState<ApiError | null>(null);

  useEffect(() => {
    api.listRepositories().then(({ repositories }) => {
      const usable = repositories.filter((r) => r.status === 'ready' || r.status === 'stale');
      setRepos(usable);
      if (!usable.some((r) => r.id === repoId) && usable[0]) setRepoId(usable[0].id);
    }).catch((e) => setError(e as ApiError));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const loadReviews = useCallback(() => {
    if (!repoId) return;
    reviewsApi.list(repoId).then(setReviews).catch(() => undefined);
  }, [repoId]);

  useEffect(() => {
    if (!repoId) return;
    setChanges(null); setChangesError(null); setSelected(null);
    reviewsApi.changes(repoId).then(setChanges).catch((e) => setChangesError(e as ApiError));
    loadReviews();
  }, [repoId, loadReviews]);

  const byRef = useMemo(() => {
    const m = new Map<string, ReviewSummary>();
    for (const r of reviews) m.set(r.kind === 'pr' ? `pr:${r.pr_number}` : `commit:${r.head_sha}`, r);
    return m;
  }, [reviews]);

  async function runReview(kind: 'commit' | 'pr', ref: string) {
    setRunning(`${kind}:${ref}`);
    try {
      const r = await reviewsApi.create(repoId, kind, ref);
      setSelected(r);
      loadReviews();
      toast.push(r.status === 'completed' ? 'ok' : 'bad', r.status === 'completed' ? `Review ready: ${plural(r.findings_count, 'finding')}.` : 'AI review failed; showing static checks only.');
    } catch (e) { toast.push('bad', (e as ApiError).message); } finally { setRunning(null); }
  }

  async function open(id: string) {
    try { setSelected(await reviewsApi.get(id)); } catch (e) { toast.push('bad', (e as ApiError).message); }
  }

  async function remove(id: string) {
    try { await reviewsApi.remove(id); if (selected?.id === id) setSelected(null); loadReviews(); toast.push('ok', 'Review deleted.'); }
    catch (e) { toast.push('bad', (e as ApiError).message); }
  }

  const repo = repos?.find((r) => r.id === repoId) ?? null;

  return (
    <div className="app">
      <AppHeader />
      <main id="main" className="container container-wide">
        <div className="page-head">
          <h1>Code reviews</h1>
          <span className="help">AI review of real commits and pull requests, checked against the indexed code</span>
          <span className="spacer" />
          {repos && repos.length ? (
            <label className="repo-pick"><span className="sr-only">Repository</span>
              <Icon name="github" />
              <select className="select" value={repoId} onChange={(e) => setRepoId(e.target.value)}>
                {repos.map((r) => <option key={r.id} value={r.id}>{r.full_name}</option>)}
              </select>
            </label>
          ) : null}
        </div>

        {error ? <ErrorBanner title="Could not load repositories">{error.message}</ErrorBanner> : null}
        {!repos && !error ? <p className="help"><Spinner label="Loading" /> Loading…</p> : null}
        {repos && repos.length === 0 ? (
          <div className="card empty"><h2>No indexed repositories</h2><p>Analyze a repository first, then review its commits and pull requests here.</p>
            <Link href="/#analyze" className="btn btn-primary"><Icon name="plus" />Analyze a repository</Link></div>
        ) : null}

        {repo ? (
          <div className={`review-layout${selected ? ' has-detail' : ''}`}>
            <section aria-label="Changes" className="review-col">
              <div className="card review-changes">
                <div className="tabs" role="tablist">
                  <button type="button" role="tab" aria-selected={tab === 'commits'} onClick={() => setTab('commits')}>Recent commits{changes ? ` (${changes.commits.length})` : ''}</button>
                  <button type="button" role="tab" aria-selected={tab === 'pulls'} onClick={() => setTab('pulls')}>Pull requests{changes ? ` (${changes.pulls.length})` : ''}</button>
                </div>
                {changesError ? <div style={{ padding: 12 }}><ErrorBanner title="Could not load changes from GitHub">{changesError.message}</ErrorBanner></div> : null}
                {!changes && !changesError ? <div className="skeleton-list">{[0, 1, 2, 3].map((i) => <div key={i} className="skeleton" />)}</div> : null}
                {changes ? (
                  <ul className="change-list">
                    {tab === 'commits' && changes.commits.map((c, i) => (
                      <ChangeRow key={c.sha} index={i} title={c.title} meta={<><code>{shortSha(c.sha)}</code> · {c.author ?? 'unknown'} · {relativeTime(c.date)}</>}
                        url={c.url} existing={byRef.get(`commit:${c.sha}`)} busy={running === `commit:${c.sha}`} disabled={!!running}
                        onReview={() => void runReview('commit', c.sha)} onOpen={open} />
                    ))}
                    {tab === 'pulls' && changes.pulls.map((p, i) => (
                      <ChangeRow key={p.number} index={i} title={`#${p.number} ${p.title}`} meta={<><span className={`badge badge-${p.state === 'open' ? 'ok' : p.state === 'merged' ? 'busy' : 'idle'}`}>{p.state}</span> {p.author ?? ''} · {relativeTime(p.date)}</>}
                        url={p.url} existing={byRef.get(`pr:${p.number}`)} busy={running === `pr:${p.number}`} disabled={!!running}
                        onReview={() => void runReview('pr', String(p.number))} onOpen={open} />
                    ))}
                    {tab === 'pulls' && changes.pulls.length === 0 ? <li className="help" style={{ padding: 16 }}>This repository has no pull requests on GitHub. Review a commit instead.</li> : null}
                    {tab === 'commits' && changes.commits.length === 0 ? <li className="help" style={{ padding: 16 }}>No commits found.</li> : null}
                  </ul>
                ) : null}
              </div>

              {reviews.length ? (
                <div className="card" style={{ marginTop: 16 }}>
                  <h2 className="rv-title">Past reviews</h2>
                  <ul className="change-list">
                    {reviews.map((r, i) => (
                      <li key={r.id} className={`change-row${selected?.id === r.id ? ' active' : ''}`} style={{ animationDelay: `${Math.min(i, 10) * 30}ms` }}>
                        <button type="button" className="change-main" onClick={() => void open(r.id)}>
                          <span className="change-title">{r.kind === 'pr' ? `#${r.pr_number} ` : ''}{r.pr_title}</span>
                          <span className="help">{r.kind === 'commit' ? <code>{shortSha(r.head_sha)}</code> : 'PR'} · {plural(r.findings_count, 'finding')}{r.risk ? ` · ${r.risk} risk` : ''} · {relativeTime(r.updated_at ?? r.created_at)}</span>
                        </button>
                        <button type="button" className="btn btn-ghost btn-sm btn-icon" onClick={() => void remove(r.id)} aria-label={`Delete review of ${r.pr_title}`}><Icon name="trash" /></button>
                      </li>
                    ))}
                  </ul>
                </div>
              ) : null}
            </section>

            {running && !selected ? <div className="card review-detail review-running"><Spinner /> Reviewing the change… this takes a few seconds.</div> : null}
            {selected ? <ReviewView review={selected} repoId={repoId} onClose={() => setSelected(null)} running={!!running} /> : null}
          </div>
        ) : null}
      </main>
    </div>
  );
}

function ChangeRow({ index, title, meta, url, existing, busy, disabled, onReview, onOpen }: {
  index: number; title: string; meta: React.ReactNode; url: string | null; existing?: ReviewSummary; busy: boolean; disabled: boolean;
  onReview: () => void; onOpen: (id: string) => void;
}) {
  return (
    <li className="change-row" style={{ animationDelay: `${Math.min(index, 12) * 30}ms` }}>
      <div className="change-main">
        <span className="change-title" title={title}>{title}</span>
        <span className="help">{meta}</span>
      </div>
      {url ? <a className="btn btn-ghost btn-sm btn-icon" href={url} target="_blank" rel="noreferrer" aria-label="Open on GitHub"><Icon name="external" /></a> : null}
      {existing ? <button type="button" className="btn btn-sm" onClick={() => onOpen(existing.id)}>View</button> : null}
      <button type="button" className={`btn btn-sm ${existing ? 'btn-ghost' : 'btn-primary'}`} onClick={onReview} disabled={disabled} aria-label={existing ? 'Review again' : 'Review this change'}>
        {busy ? <Spinner /> : existing ? <Icon name="refresh" /> : <Icon name="sparkles" />}{existing ? '' : 'Review'}
      </button>
    </li>
  );
}

function ReviewView({ review, repoId, onClose, running }: { review: ReviewDetail; repoId: string; onClose: () => void; running: boolean }) {
  const groups = SEV_ORDER.map((s) => [s, review.findings.filter((f) => f.severity === s)] as const).filter(([, f]) => f.length);
  const files = review.signals.files ?? [];
  return (
    <section className="review-detail" aria-live="polite" aria-busy={running}>
      <div className="card review-hero">
        <div style={{ display: 'flex', gap: 10, alignItems: 'flex-start' }}>
          <div style={{ flex: 1, minWidth: 0 }}>
            <p className="help" style={{ marginBottom: 4 }}>{review.kind === 'pr' ? `Pull request #${review.pr_number}` : <>Commit <code>{shortSha(review.head_sha)}</code></>}</p>
            <h2 style={{ fontSize: 19 }}>{review.pr_title}</h2>
          </div>
          {review.pr_url ? <a className="btn btn-sm" href={review.pr_url} target="_blank" rel="noreferrer"><Icon name="github" />GitHub</a> : null}
          <button type="button" className="btn btn-ghost btn-sm btn-icon" onClick={onClose} aria-label="Close review"><Icon name="x" /></button>
        </div>
        <div className="review-stats">
          {review.risk ? <span className={`badge badge-${RISK_TONE[review.risk]}`}>{review.risk} risk</span> : null}
          {review.status === 'partial' ? <span className="badge badge-warn">static checks only</span> : null}
          <span className="badge badge-idle">{plural(files.length, 'file')} changed</span>
          <span className="badge badge-idle">{plural(review.findings.length, 'finding')}</span>
          {review.security_findings.length ? <span className="badge badge-bad">{review.security_findings.length} security</span> : null}
        </div>
        {review.summary ? <p style={{ marginTop: 12 }}>{review.summary}</p> : null}
        <p className="help">{review.model_used ? `${review.model_used} · ` : ''}{review.latency_ms != null ? `${(review.latency_ms / 1000).toFixed(1)} s` : ''}{review.signals.truncated ? ' · large diff, only the first part was sent to the AI' : ''}</p>
      </div>

      {groups.length === 0 ? <div className="card empty" style={{ padding: 28 }}><Icon name="check" size={22} /><p style={{ marginTop: 8 }}>No problems found in this change.</p></div> : null}
      {groups.map(([sev, items]) => (
        <div key={sev} className="finding-group">
          <h3 className="rv-title">{sev} <span className="help">({items.length})</span></h3>
          {items.map((f, i) => <FindingCard key={i} f={f} repoId={repoId} index={i} />)}
        </div>
      ))}

      {review.test_gaps.length ? (
        <div className="finding-group"><h3 className="rv-title">Suggested tests</h3>
          {review.test_gaps.map((g, i) => <div key={i} className="finding info"><code>{g.file}</code> — {g.reason}</div>)}</div>
      ) : null}
      {review.breaking_changes.length ? (
        <div className="finding-group"><h3 className="rv-title">Possible breaking changes</h3>
          {review.breaking_changes.map((b, i) => <div key={i} className="finding medium">{b.description}</div>)}</div>
      ) : null}
      {files.length ? (
        <details className="card files-changed"><summary>Files changed ({files.length})</summary>
          <ul>{files.map((f) => <li key={f.path}><span className={`file-status s-${f.status}`}>{f.status[0].toUpperCase()}</span>
            {f.status === 'deleted' ? <code>{f.path}</code> : <Link href={`/repos/${repoId}?file=${encodeURIComponent(f.path)}`}><code>{f.path}</code></Link>}
            <span className="help"> <span className="add">+{f.added}</span> <span className="del">−{f.removed}</span></span></li>)}</ul>
        </details>
      ) : null}
    </section>
  );
}

function FindingCard({ f, repoId, index }: { f: Finding; repoId: string; index: number }) {
  const loc = f.file ? `${f.file}${f.line ? `:${f.line}` : ''}` : null;
  return (
    <div className={`finding ${f.severity}`} style={{ animationDelay: `${Math.min(index, 10) * 40}ms` }}>
      <div className="finding-head">
        {f.category ? <span className="chip">{f.category}</span> : null}
        <span className="chip chip-faint">{f.source === 'static' ? 'static check' : 'AI'}</span>
        {loc ? <Link href={`/repos/${repoId}?file=${encodeURIComponent(f.file!)}${f.line ? `&start=${f.line}&end=${f.line}` : ''}`} className="finding-loc"><code>{loc}</code></Link> : null}
      </div>
      <div>{f.message}</div>
      {f.suggestion ? <div className="help" style={{ marginTop: 4 }}><strong>Fix:</strong> {f.suggestion}</div> : null}
    </div>
  );
}
