'use client';
import { useEffect, useMemo, useState } from 'react';
import { Link, useParams, useRouter } from '@/lib/nav';
import { api, ApiError } from '@/lib/api';
import { formatBytes, formatNumber, shortSha } from '@/lib/format';
import { usePolling } from '@/lib/hooks';
import type { ArchitectureResponse, Job, PreviewResponse, Repository, ServerConfig } from '@/lib/types';
import AppHeader from '../AppHeader';
import ArchitectureGraph from '../ArchitectureGraph';
import JobProgress from '../JobProgress';
import { ErrorBanner, Icon, Spinner, StatusBadge, useToast } from '../ui';

const STEPS = ['Repository', 'File filtering', 'Chunking', 'Embeddings', 'Indexing', 'Architecture', 'Chat'];
const lines = (s: string) => s.split('\n').map((x) => x.trim()).filter(Boolean);
const REASONS: Record<string, string> = {
  ignored_dir: 'Ignored directory', binary: 'Binary file', ignored_pattern: 'Ignored pattern (lock files, minified…)', secret_file: 'Secret / credentials file',
  too_large: 'Larger than the size limit', empty: 'Empty file', unsupported_type: 'Unsupported file type', not_included: 'Not matched by include patterns',
  generated: 'Generated code', over_file_limit: 'Over the file-count limit', symlink: 'Symbolic link', not_text: 'Not text', unreadable: 'Unreadable',
};

export default function SetupScreen() {
  const { id } = useParams() as { id: string };
  const router = useRouter();
  const toast = useToast();
  const [repo, setRepo] = useState<Repository | null>(null);
  const [config, setConfig] = useState<ServerConfig | null>(null);
  const [loadErr, setLoadErr] = useState<ApiError | null>(null);
  const [step, setStep] = useState(0);
  const [reached, setReached] = useState(0);

  // form state (initialised from saved settings + server defaults)
  const [dirs, setDirs] = useState('');
  const [ignoreGlobs, setIgnoreGlobs] = useState('');
  const [includeGlobs, setIncludeGlobs] = useState('');
  const [maxKb, setMaxKb] = useState(512);
  const [maxChars, setMaxChars] = useState(1800);
  const [minChars, setMinChars] = useState(300);
  const [overlap, setOverlap] = useState(3);
  const [redact, setRedact] = useState(true);
  const [fileQuery, setFileQuery] = useState('');

  const [preview, setPreview] = useState<PreviewResponse | null>(null);
  const [watching, setWatching] = useState<{ jobId: string; kind: 'scan' | 'index' } | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [indexJob, setIndexJob] = useState<Job | null>(null);
  const [indexed, setIndexed] = useState(false);
  const [arch, setArch] = useState<ArchitectureResponse | null>(null);
  const [cancelling, setCancelling] = useState(false);

  useEffect(() => {
    const ctrl = new AbortController();
    Promise.all([api.getRepository(id, ctrl.signal), api.config(ctrl.signal)]).then(([r, c]) => {
      setRepo(r.repository);
      setConfig(c);
      const f = { ...c.defaults.filters, ...(r.repository.settings?.filters ?? {}) };
      const k = { ...c.defaults.chunking, ...(r.repository.settings?.chunking ?? {}) };
      setDirs(f.ignored_dirs.join('\n')); setIgnoreGlobs(f.ignored_globs.join('\n')); setIncludeGlobs((f.include_globs ?? []).join('\n')); setMaxKb(f.max_file_size_kb);
      setMaxChars(k.max_chars); setMinChars(k.min_chars); setOverlap(k.overlap_lines); setRedact(k.redact);
      if (r.repository.status === 'ready' || r.repository.status === 'stale') { setIndexed(true); setReached(6); }
    }).catch((e) => { if (e?.name !== 'AbortError') setLoadErr(e); });
    return () => ctrl.abort();
  }, [id]);

  const settings = useMemo(() => ({
    filters: { ignored_dirs: lines(dirs), ignored_globs: lines(ignoreGlobs), include_globs: lines(includeGlobs), max_file_size_kb: Number(maxKb) || 512 },
    chunking: { max_chars: Number(maxChars) || 1800, min_chars: Number(minChars) || 0, overlap_lines: Number(overlap) || 0, redact },
  }), [dirs, ignoreGlobs, includeGlobs, maxKb, maxChars, minChars, overlap, redact]);

  const poll = usePolling((s) => api.indexStatus(id, s), { key: watching?.jobId, enabled: watching !== null, intervalMs: (d) => (d?.job?.is_active || d?.job?.id !== watching?.jobId ? 800 : null) });
  useEffect(() => {
    const job = poll.data?.job;
    if (!watching || !job || job.id !== watching.jobId) return;
    if (watching.kind === 'index') setIndexJob(job);
    if (job.is_active) return;
    const kind = watching.kind;
    setWatching(null);
    if (job.status === 'completed') {
      if (kind === 'scan') api.preview(id).then(setPreview).catch((e) => setProblem((e as ApiError).message));
      else { setIndexed(true); setReached((r) => Math.max(r, 5)); api.architecture(id).then(setArch).catch(() => undefined); api.getRepository(id).then((r) => setRepo(r.repository)).catch(() => undefined); }
    } else if (job.status === 'failed') setProblem(job.error?.message ?? 'The job failed.');
  }, [poll.data, watching, id]);

  async function runScan() {
    setProblem(null); setPreview(null);
    try { const r = await api.scan(id, settings); setWatching({ jobId: r.job.id, kind: 'scan' }); }
    catch (e) { setProblem((e as ApiError).message); }
  }
  async function runIndex() {
    setProblem(null); setIndexJob(null); setIndexed(false);
    try { const r = await api.startIndex(id, { settings }); setWatching({ jobId: r.job.id, kind: 'index' }); setIndexJob(r.job); }
    catch (e) { setProblem((e as ApiError).message); }
  }
  async function cancel() {
    setCancelling(true);
    try { await api.cancelIndex(id); } catch (e) { toast.push('bad', (e as ApiError).message); }
    setCancelling(false);
  }
  useEffect(() => { if (step === 5 && indexed && !arch) api.architecture(id).then(setArch).catch(() => undefined); }, [step, indexed, arch, id]);

  const scanning = watching?.kind === 'scan';
  const indexing = watching?.kind === 'index';
  const go = (n: number) => { setStep(n); setReached((r) => Math.max(r, n)); setProblem(null); };
  const shownFiles = useMemo(() => (preview?.preview.filtering.files ?? []).filter((f) => !fileQuery || f.path.toLowerCase().includes(fileQuery.toLowerCase())).slice(0, 200), [preview, fileQuery]);

  if (loadErr) return <div className="app"><AppHeader /><main id="main" className="container"><ErrorBanner title="Could not load this repository">{loadErr.message}</ErrorBanner><Link href="/repos" className="btn">Back</Link></main></div>;
  if (!repo || !config) return <div className="app"><AppHeader /><main id="main" className="container"><p className="help"><Spinner label="Loading" /> Loading…</p></main></div>;

  const scanButton = (
    <button type="button" className="btn btn-primary" onClick={() => void runScan()} disabled={scanning || indexing}>
      {scanning ? <><Spinner label="Scanning" /> Scanning repository…</> : <><Icon name="search" />{preview ? 'Re-scan with these settings' : 'Scan & preview'}</>}
    </button>
  );

  return (
    <div className="app">
      <AppHeader />
      <main id="main" className="container container-narrow" style={{ maxWidth: 980 }}>
        <div className="page-head">
          <h1>Manual setup</h1><span className="help">{repo.full_name}</span><StatusBadge status={repo.status} />
          <span className="spacer" /><Link href="/repos" className="btn btn-ghost btn-sm">Exit</Link>
        </div>
        <ol className="stepper" aria-label="Setup steps">
          {STEPS.map((s, i) => (
            <li key={s}><button type="button" className={i < reached ? 'done' : ''} aria-current={i === step ? 'step' : undefined} disabled={i > reached} onClick={() => go(i)}>
              <span className="n">{i < reached ? '✓' : i + 1}</span>{s}</button></li>
          ))}
        </ol>
        {problem ? <ErrorBanner title="Something went wrong">{problem}</ErrorBanner> : null}

        <section className="card" aria-labelledby="step-title">
          {step === 0 ? (<>
            <h2 id="step-title">1. Repository</h2>
            <p>{repo.description || 'No description.'}</p>
            <div className="stat-grid">
              <div className="stat"><b>{repo.default_branch ?? '—'}</b><span>branch</span></div>
              <div className="stat"><b><code>{shortSha(repo.commit_sha)}</code></b><span>latest commit</span></div>
              <div className="stat"><b>{formatBytes(repo.size_kb * 1024)}</b><span>repository size</span></div>
              <div className="stat"><b>{formatNumber(repo.stars)}</b><span>stars</span></div>
            </div>
            <p className="help">You can review which files are indexed and how code is split before anything is embedded.</p>
            <div className="dialog-actions"><button type="button" className="btn btn-primary" onClick={() => go(1)}>Continue</button></div>
          </>) : null}

          {step === 1 ? (<>
            <h2 id="step-title">2. File filtering</h2>
            <p className="help">Binary files, lock files, generated code and secrets are always skipped. One entry per line.</p>
            <div className="two-col">
              <div className="field"><label htmlFor="f-dirs">Ignored directories</label><textarea id="f-dirs" className="textarea" rows={7} value={dirs} onChange={(e) => setDirs(e.target.value)} spellCheck={false} /></div>
              <div className="field"><label htmlFor="f-globs">Ignored file patterns</label><textarea id="f-globs" className="textarea" rows={7} value={ignoreGlobs} onChange={(e) => setIgnoreGlobs(e.target.value)} spellCheck={false} /></div>
              <div className="field"><label htmlFor="f-inc">Only include (optional)</label><textarea id="f-inc" className="textarea" rows={3} placeholder="src/*&#10;*.py" value={includeGlobs} onChange={(e) => setIncludeGlobs(e.target.value)} spellCheck={false} />
                <p className="help">When set, only matching files are indexed.</p></div>
              <div className="field"><label htmlFor="f-max">Maximum file size (KB)</label><input id="f-max" className="input" type="number" min={1} max={4096} value={maxKb} onChange={(e) => setMaxKb(Number(e.target.value))} /></div>
            </div>
            <div style={{ margin: '6px 0 14px' }}>{scanButton}</div>
            {preview ? (() => { const f = preview.preview.filtering; const max = Math.max(1, ...Object.values(f.excluded)); return (
              <div aria-live="polite">
                <div className="stat-grid">
                  <div className="stat"><b>{formatNumber(f.included)}</b><span>files will be indexed</span></div>
                  <div className="stat"><b>{formatNumber(Object.values(f.excluded).reduce((a, b) => a + b, 0))}</b><span>files excluded</span></div>
                  <div className="stat"><b>{formatBytes(f.included_bytes)}</b><span>of source</span></div>
                  <div className="stat"><b>{Object.keys(f.languages).length}</b><span>languages</span></div>
                </div>
                <div className="two-col">
                  <div><h3 style={{ fontSize: 14 }}>Why files are excluded</h3>
                    {Object.entries(f.excluded).sort((a, b) => b[1] - a[1]).map(([k, v]) => (
                      <div key={k} className="reason-row" title={(f.excluded_samples[k] ?? []).join('\n')}><span style={{ width: 230 }}>{REASONS[k] ?? k}</span><span className="bar"><span style={{ width: `${(v / max) * 100}%` }} /></span><b>{v}</b></div>))}
                    {f.ignored_dirs.length ? <p className="help">Skipped directories: {f.ignored_dirs.slice(0, 8).map((d) => (f.ignored_dir_files?.[d] != null ? `${d} (${formatNumber(f.ignored_dir_files[d])} files)` : d)).join(', ')}</p> : null}</div>
                  <div><h3 style={{ fontSize: 14 }}>Included files</h3>
                    <label className="sr-only" htmlFor="f-q">Filter included files</label>
                    <input id="f-q" className="input" type="search" placeholder="Filter…" value={fileQuery} onChange={(e) => setFileQuery(e.target.value)} style={{ marginBottom: 8 }} />
                    <div className="file-table" tabIndex={0} role="region" aria-label="Included files">{shownFiles.map((x) => <div key={x.path}><span>{x.path}</span><span className="help">{formatBytes(x.size)}</span></div>)}</div></div>
                </div></div>); })() : null}
            <div className="dialog-actions"><button type="button" className="btn" onClick={() => go(0)}>Back</button><button type="button" className="btn btn-primary" onClick={() => go(2)} disabled={!preview}>{preview ? 'Continue' : 'Scan first to continue'}</button></div>
          </>) : null}

          {step === 2 ? (<>
            <h2 id="step-title">3. Chunking</h2>
            <p className="help">Code is split along function and class boundaries; very large symbols are split into overlapping windows.</p>
            <div className="two-col">
              <div className="field"><label htmlFor="c-max">Maximum chunk size (characters)</label><input id="c-max" className="input" type="number" min={300} max={8000} value={maxChars} onChange={(e) => setMaxChars(Number(e.target.value))} /></div>
              <div className="field"><label htmlFor="c-min">Merge chunks smaller than</label><input id="c-min" className="input" type="number" min={0} max={2000} value={minChars} onChange={(e) => setMinChars(Number(e.target.value))} /></div>
              <div className="field"><label htmlFor="c-ov">Overlap between windows (lines)</label><input id="c-ov" className="input" type="number" min={0} max={20} value={overlap} onChange={(e) => setOverlap(Number(e.target.value))} /></div>
              <div className="field"><span className="label">Secrets</span><label style={{ display: 'flex', gap: 8, alignItems: 'center' }}><input type="checkbox" checked={redact} onChange={(e) => setRedact(e.target.checked)} />Redact detected secrets before indexing</label>
                {!redact ? <p className="error-text">Secrets in the code will be stored and may be sent to the AI provider.</p> : <p className="help">Recommended.</p>}</div>
            </div>
            <div style={{ margin: '6px 0 14px' }}>{scanButton}</div>
            {preview ? (() => { const c = preview.preview.chunking; return (
              <div aria-live="polite">
                <div className="stat-grid">
                  <div className="stat"><b>{formatNumber(c.estimated_total_chunks)}</b><span>estimated chunks</span></div>
                  <div className="stat"><b>{Math.round(c.avg_chunk_chars)}</b><span>average characters</span></div>
                  <div className="stat"><b>{formatNumber(c.estimated_embedding_tokens)}</b><span>≈ embedding tokens</span></div>
                  <div className="stat"><b>{c.files_sampled}</b><span>files sampled</span></div>
                </div>
                {c.examples.length ? <><h3 style={{ fontSize: 14 }}>Example chunks</h3><div className="file-table">{c.examples.map((x, i) => <div key={i}><span>{x.file}:{x.start_line}-{x.end_line} {x.symbol ? `· ${x.symbol}` : ''}</span><span className="help">{x.chars} chars</span></div>)}</div></> : null}
              </div>); })() : <p className="help">Run a scan to preview how the code will be split.</p>}
            <div className="dialog-actions"><button type="button" className="btn" onClick={() => go(1)}>Back</button><button type="button" className="btn btn-primary" onClick={() => go(3)}>Continue</button></div>
          </>) : null}

          {step === 3 ? (<>
            <h2 id="step-title">4. Embeddings</h2>
            <p className="help">Providers are configured on the server (API keys never reach the browser).</p>
            <div className="stat-grid">
              <div className="stat"><b style={{ fontSize: 15 }}>{config.embeddings.provider}</b><span>embedding provider</span></div>
              <div className="stat"><b style={{ fontSize: 15, wordBreak: 'break-all' }}>{config.embeddings.model}</b><span>embedding model · {config.embeddings.dim} dims</span></div>
              <div className="stat"><b style={{ fontSize: 15 }}>{config.llm.provider}</b><span>chat provider · {config.llm.model}</span></div>
            </div>
            {!config.embeddings.semantic ? <div className="banner banner-warn"><Icon name="info" /><div><strong>Offline lexical embeddings</strong><div className="help">Retrieval matches on identifiers and keywords. For true semantic search set <code>EMBEDDING_PROVIDER=openai</code> or <code>local</code> on the server.</div></div></div> : null}
            {!config.llm.generative ? <div className="banner banner-warn"><Icon name="info" /><div><strong>No chat model configured</strong><div className="help">Answers will show the retrieved code with citations instead of written explanations. Set <code>LLM_PROVIDER</code> to enable them.</div></div></div> : null}
            {!config.embeddings.configured || !config.llm.configured ? <div className="banner banner-bad" role="alert"><Icon name="alert" />A selected provider is missing its API key. Indexing will fail until it is configured.</div> : null}
            {config.error ? <div className="banner banner-bad" role="alert"><Icon name="alert" />{config.error}</div> : null}
            <div className="dialog-actions"><button type="button" className="btn" onClick={() => go(2)}>Back</button><button type="button" className="btn btn-primary" onClick={() => go(4)}>Continue</button></div>
          </>) : null}

          {step === 4 ? (<>
            <h2 id="step-title">5. Indexing</h2>
            {!indexJob && !indexed ? (<>
              <p>Ready to index <strong>{repo.full_name}</strong> with {preview ? `${formatNumber(preview.preview.filtering.included)} files` : 'the chosen filters'} and chunks of up to {maxChars} characters.</p>
              <button type="button" className="btn btn-primary btn-lg" onClick={() => void runIndex()}><Icon name="play" />Start indexing</button>
            </>) : <JobProgress job={indexJob} onCancel={() => void cancel()} cancelling={cancelling} onRetry={() => void runIndex()} />}
            <div className="dialog-actions"><button type="button" className="btn" onClick={() => go(3)} disabled={indexing}>Back</button><button type="button" className="btn btn-primary" onClick={() => go(5)} disabled={!indexed}>Continue</button></div>
          </>) : null}

          {step === 5 ? (<>
            <h2 id="step-title">6. Architecture</h2>
            {arch?.architecture ? (<>
              <p className="help">{arch.architecture.stats.components} components detected from {arch.architecture.stats.files} files.</p>
              <ArchitectureGraph architecture={arch.architecture} selected={null} onSelect={() => undefined} compact />
              <p><Link href={`/repos/${id}/architecture`}>Open the full architecture view →</Link></p>
            </>) : <p className="help"><Spinner label="Loading" /> Loading architecture…</p>}
            <div className="dialog-actions"><button type="button" className="btn" onClick={() => go(4)}>Back</button><button type="button" className="btn btn-primary" onClick={() => go(6)}>Continue</button></div>
          </>) : null}

          {step === 6 ? (<>
            <h2 id="step-title">7. Chat</h2>
            <p>Everything is ready. Ask questions about <strong>{repo.name}</strong>, browse files and explore the architecture.</p>
            <button type="button" className="btn btn-primary btn-lg" onClick={() => router.push(`/repos/${id}`)}><Icon name="message" />Open the workspace</button>
            <div className="dialog-actions"><button type="button" className="btn" onClick={() => go(5)}>Back</button></div>
          </>) : null}
        </section>
      </main>
    </div>
  );
}
