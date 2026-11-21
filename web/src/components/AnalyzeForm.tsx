'use client';
import { useId, useRef, useState, type FormEvent } from 'react';
import { useRouter } from '@/lib/nav';
import { api, ApiError } from '@/lib/api';
import { describeError } from '@/lib/format';
import { validateGithubUrl } from '@/lib/validation';
import { Icon, Spinner } from './ui';

type Mode = 'auto' | 'manual';

/** URL input shared by the landing page and the dashboard. Validates locally, then asks the server (which checks GitHub). */
export default function AnalyzeForm({ compact = false }: { compact?: boolean }) {
  const router = useRouter();
  const [url, setUrl] = useState('');
  const [busy, setBusy] = useState<Mode | null>(null);
  const [problem, setProblem] = useState<{ title: string; hint?: string } | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const errId = useId();

  async function submit(mode: Mode) {
    setProblem(null);
    const check = validateGithubUrl(url);
    if (!check.ok) {
      setProblem({ title: check.message, hint: url.trim() ? undefined : 'Example: https://github.com/pallets/click' });
      inputRef.current?.focus();
      return;
    }
    setBusy(mode);
    try {
      const res = await api.createRepository(check.normalized, mode);
      const id = res.repository.id;
      router.push(mode === 'manual' ? `/repos/${id}/setup` : `/repos/${id}`);
    } catch (e) {
      const err = e as ApiError;
      setProblem(describeError(err.code ?? 'error', err.message || 'Something went wrong. Please try again.'));
      setBusy(null);
    }
  }

  const onSubmit = (e: FormEvent) => { e.preventDefault(); void submit('auto'); };

  return (
    <form className="analyze" onSubmit={onSubmit} noValidate id="analyze" aria-label="Analyze a GitHub repository">
      <label className="sr-only" htmlFor="repo-url">GitHub repository URL</label>
      <div className="analyze-row">
        <input id="repo-url" ref={inputRef} className="input" type="text" inputMode="url" autoComplete="off" spellCheck={false}
          placeholder="https://github.com/owner/repository" value={url} disabled={busy !== null}
          onChange={(e) => { setUrl(e.target.value); if (problem) setProblem(null); }}
          aria-invalid={problem ? true : undefined} aria-describedby={problem ? errId : undefined} />
      </div>
      <div className="cta-row">
        <button type="submit" className="btn btn-primary btn-lg" disabled={busy !== null}>
          {busy === 'auto' ? <Spinner label="Checking repository" /> : <Icon name="sparkles" />}
          {busy === 'auto' ? 'Checking repository on GitHub…' : 'Analyze a GitHub Repository'}
        </button>
        {!compact && (
          <button type="button" className="btn btn-lg" disabled={busy !== null} onClick={() => void submit('manual')}>
            {busy === 'manual' ? <Spinner label="Checking repository" /> : <Icon name="sliders" />}Try manually
          </button>
        )}
      </div>
      <div id={errId} role="alert" aria-live="assertive" style={{ minHeight: 24, marginTop: 10, textAlign: 'center' }}>
        {problem ? (
          <>
            <p className="error-text" style={{ marginBottom: 2 }}><strong>{problem.title}</strong></p>
            {problem.hint ? <p className="help">{problem.hint}</p> : null}
          </>
        ) : null}
      </div>
    </form>
  );
}
