'use client';
import type { Job, JobStep } from '@/lib/types';
import { formatDuration, formatNumber, plural } from '@/lib/format';
import { Icon, Spinner } from './ui';

const ICON: Record<JobStep['status'], string> = { done: '✓', skipped: '–', pending: '', running: '', failed: '!' };

function StepRow({ s }: { s: JobStep }) {
  return (
    <li className={`step-${s.status}`} aria-current={s.status === 'running' ? 'step' : undefined}>
      <span className="step-icon" aria-hidden="true">{s.status === 'running' ? <Spinner /> : ICON[s.status]}</span>
      <div>
        <div className="step-label">
          {s.label}
          <span className="sr-only"> — {s.status}</span>
        </div>
        {s.detail ? <div className="step-detail">{s.detail}</div> : null}
      </div>
    </li>
  );
}

/** Live checklist for an indexing job: ✓ Repository found, ✓ Files analyzed … */
export default function JobProgress({ job, onCancel, onRetry, cancelling = false, title }: {
  job: Job | null; onCancel?: () => void; onRetry?: () => void; cancelling?: boolean; title?: string;
}) {
  if (!job) {
    return <div className="job" aria-busy="true"><p className="help"><Spinner label="Waiting" /> Waiting for the indexing worker to pick up the job…</p></div>;
  }
  const failed = job.status === 'failed';
  const cancelled = job.status === 'cancelled';
  const done = job.status === 'completed';
  const s = job.stats || {};
  const embedding = s.embedding as { model?: string; failed?: number } | undefined;
  return (
    <section className="job" aria-label={title ?? 'Indexing progress'}>
      <div style={{ display: 'flex', alignItems: 'baseline', justifyContent: 'space-between', gap: 12 }}>
        <h2 style={{ margin: 0 }}>
          {done ? (job.stage === 'scan' ? 'Scan complete' : s.reused ? 'Already up to date' : 'Repository ready')
            : failed ? 'Indexing failed' : cancelled ? 'Indexing cancelled' : (title ?? 'Indexing repository')}
        </h2>
        <span className="help" aria-live="off">{job.progress}%</span>
      </div>
      <div className="progress" role="progressbar" aria-label="Overall progress" aria-valuemin={0} aria-valuemax={100} aria-valuenow={job.progress} style={{ margin: '12px 0 4px' }}>
        <span style={{ width: `${job.progress}%` }} />
      </div>
      <ol className="steps-list">{job.steps.map((st) => <StepRow key={st.key} s={st} />)}</ol>

      {/* Politely announced milestone for screen-reader users (not every percent). */}
      <p className="sr-only" role="status" aria-live="polite">
        {done ? 'Indexing finished.' : failed ? 'Indexing failed.' : job.current_step ? `Now: ${job.steps.find((x) => x.key === job.current_step)?.label ?? job.current_step}` : ''}
      </p>

      {failed && job.error ? (
        <div className="banner banner-bad" role="alert"><Icon name="alert" /><div><strong>{job.error.message}</strong>
          <div className="help">Error code: <code>{job.error.code}</code>. Progress is kept, so retrying continues where it stopped.</div></div></div>
      ) : null}
      {s.truncated || s.truncated_chunks ? (
        <div className="banner banner-warn"><Icon name="info" /><div>This repository exceeds the configured limits, so only the most important files were indexed.</div></div>
      ) : null}
      {Array.isArray(s.warnings) && s.warnings.length ? (
        <div className="banner banner-warn"><Icon name="info" /><div>{(s.warnings as string[]).join(' ')}</div></div>
      ) : null}

      {done && !s.reused && job.stage !== 'scan' ? (
        <div className="stat-grid" aria-label="Indexing summary">
          <div className="stat"><b>{formatNumber(s.files_indexed)}</b><span>files indexed</span></div>
          <div className="stat"><b>{formatNumber(s.chunks_total)}</b><span>code chunks</span></div>
          <div className="stat"><b>{s.files_unchanged ? formatNumber(s.files_unchanged) : '0'}</b><span>unchanged (reused)</span></div>
          <div className="stat"><b>{formatDuration(s.duration_s) || '—'}</b><span>duration</span></div>
          {embedding?.model ? <div className="stat"><b style={{ fontSize: 14, wordBreak: 'break-all' }}>{embedding.model}</b><span>embedding model</span></div> : null}
        </div>
      ) : null}
      {s.files_skipped && Object.keys(s.files_skipped).length && done ? (
        <p className="help">Skipped: {Object.entries(s.files_skipped as Record<string, number>).map(([k, v]) => `${plural(v, 'file')} (${k.replace(/_/g, ' ')})`).join(', ')}.</p>
      ) : null}

      <div style={{ display: 'flex', gap: 10, marginTop: 16 }}>
        {job.is_active && onCancel ? (
          <button type="button" className="btn" onClick={onCancel} disabled={cancelling || job.cancel_requested}>
            {cancelling || job.cancel_requested ? <><Spinner /> Cancelling…</> : <><Icon name="stop" />Cancel</>}
          </button>
        ) : null}
        {(failed || cancelled) && onRetry ? <button type="button" className="btn btn-primary" onClick={onRetry}><Icon name="refresh" />{failed ? 'Retry indexing' : 'Start again'}</button> : null}
      </div>
    </section>
  );
}
