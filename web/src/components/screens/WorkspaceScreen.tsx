'use client';
import { useCallback, useEffect, useState } from 'react';
import { Link, useParams, useSearchParams } from '@/lib/nav';
import { api, ApiError } from '@/lib/api';
import { relativeTime, shortSha, statusMeta, plural } from '@/lib/format';
import { isTypingTarget, usePolling } from '@/lib/hooks';
import type { ArchitectureResponse, Repository, SourceRef } from '@/lib/types';
import AppHeader from '../AppHeader';
import ArchitectureGraph from '../ArchitectureGraph';
import Chat, { type AskRequest } from '../Chat';
import CommandPalette, { ShortcutsDialog } from '../CommandPalette';
import FileTree from '../FileTree';
import FileViewer, { type AskContext, type FileTarget } from '../FileViewer';
import JobProgress from '../JobProgress';
import SourcesPanel from '../SourcesPanel';
import { ErrorBanner, Icon, Spinner, StatusBadge, useToast } from '../ui';

type Tab = 'sources' | 'file' | 'arch';
type Pane = 'files' | 'chat' | 'context';

function ArchitectureTab({ repo }: { repo: Repository }) {
  const [res, setRes] = useState<ArchitectureResponse | null>(null);
  const [err, setErr] = useState<ApiError | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  useEffect(() => {
    const ctrl = new AbortController();
    api.architecture(repo.id, ctrl.signal).then(setRes).catch((e) => { if (e?.name !== 'AbortError') setErr(e); });
    return () => ctrl.abort();
  }, [repo.id, repo.last_indexed_at]);
  if (err) return <div className="panel-pad"><ErrorBanner title="Could not load the architecture">{err.message}</ErrorBanner></div>;
  if (!res) return <p className="help panel-pad"><Spinner label="Loading" /> Loading architecture…</p>;
  if (!res.ready || !res.architecture) return <div className="panel-pad"><p className="help">The architecture view is available once indexing has finished.</p></div>;
  const a = res.architecture;
  const node = a.nodes.find((n) => n.id === selected);
  return (
    <div className="panel-pad">
      <ArchitectureGraph architecture={a} selected={selected} onSelect={setSelected} compact />
      {node ? (
        <div style={{ marginTop: 12 }}>
          <h3 style={{ fontSize: 15 }}>{node.label}</h3>
          <p className="help">{node.kind === 'external' ? node.evidence : `${plural(node.file_count, 'file')} · ${node.loc.toLocaleString('en-US')} lines`}</p>
          {node.key_files.length ? <ul className="detail-list">{node.key_files.slice(0, 5).map((f) => <li key={f}><Link href={`/repos/${repo.id}?file=${encodeURIComponent(f)}`}>{f}</Link></li>)}</ul> : null}
        </div>
      ) : <p className="help" style={{ marginTop: 10 }}>Select a component to see its key files.</p>}
      <Link href={`/repos/${repo.id}/architecture`} className="btn btn-sm" style={{ marginTop: 10 }}><Icon name="layers" />Open full architecture view</Link>
    </div>
  );
}

function Workspace({ repo, onReindex, reindexing }: { repo: Repository; onReindex: () => void; reindexing: boolean }) {
  const search = useSearchParams();
  const initialFile = search.get('file');
  const [target, setTarget] = useState<FileTarget | null>(initialFile ? { path: initialFile, start: Number(search.get('start')) || undefined, end: Number(search.get('end')) || undefined } : null);
  const [tab, setTab] = useState<Tab>(initialFile ? 'file' : 'sources');
  const [pane, setPane] = useState<Pane>(initialFile ? 'context' : 'chat');
  const [known, setKnown] = useState<Set<string> | null>(null);
  const [sources, setSources] = useState<SourceRef[]>([]);
  const [degraded, setDegraded] = useState(false);
  const [ask, setAsk] = useState<AskRequest | null>(null);
  const [palette, setPalette] = useState(false);
  const [help, setHelp] = useState(false);

  const openFile = useCallback((path: string, start?: number, end?: number) => { setTarget({ path, start, end }); setTab('file'); setPane('context'); }, []);
  const onSources = useCallback((s: SourceRef[], d: boolean) => { setSources(s); setDegraded(d); }, []);
  const askAbout = useCallback((c: AskContext) => { setAsk({ id: Date.now(), file: c.file, selection: c.selection }); setPane('chat'); }, []);
  const consumed = useCallback(() => setAsk(null), []);
  const openFromTree = useCallback((p: string) => openFile(p), [openFile]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); setPalette(true); }
      else if (e.key === '?' && !isTypingTarget(e.target) && !document.querySelector('[role="dialog"]')) { e.preventDefault(); setHelp(true); }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  const tabs: Array<[Tab, string]> = [['sources', `Sources${sources.length ? ` (${sources.length})` : ''}`], ['file', 'File'], ['arch', 'Architecture']];
  return (
    <div className="workspace-wrap">
      <div className="ws-bar">
        <div className="ws-title"><Icon name="github" /><span className="owner">{repo.owner} /</span> {repo.name}</div>
        <StatusBadge status={repo.status} />
        <span className="chip" title="Last indexed commit"><code>{shortSha(repo.indexed_commit_sha)}</code></span>
        {repo.frameworks.slice(0, 3).map((f) => <span key={f} className="chip">{f}</span>)}
        <span className="help">indexed {relativeTime(repo.last_indexed_at)}</span>
        <span className="spacer" />
        <button type="button" className="btn btn-sm" onClick={() => setPalette(true)} aria-keyshortcuts="Control+K"><Icon name="search" />Find file <kbd>Ctrl K</kbd></button>
        <Link href={`/repos/${repo.id}/architecture`} className="btn btn-sm"><Icon name="layers" />Architecture</Link>
        <button type="button" className="btn btn-sm" onClick={onReindex} disabled={reindexing}>{reindexing ? <Spinner /> : <Icon name="refresh" />}Re-index</button>
        <button type="button" className="btn btn-ghost btn-sm btn-icon" onClick={() => setHelp(true)} aria-label="Keyboard shortcuts"><Icon name="keyboard" /></button>
      </div>
      {repo.status === 'stale' ? (
        <div className="banner banner-warn" style={{ margin: 0, borderRadius: 0, borderLeft: 0, borderRight: 0 }}><Icon name="alert" />
          <div style={{ flex: 1 }}>The index may be out of date{repo.error ? ` (${repo.error.message})` : ''}. Answers might not reflect the latest code.</div>
          <button type="button" className="btn btn-sm" onClick={onReindex}>Re-index now</button></div>
      ) : null}

      <div className="mobile-tabs" role="tablist" aria-label="Workspace panels">
        {([['files', 'Files'], ['chat', 'Chat'], ['context', 'Context']] as Array<[Pane, string]>).map(([p, l]) => (
          <button key={p} type="button" role="tab" aria-selected={pane === p} onClick={() => setPane(p)}>{l}</button>
        ))}
      </div>
      <div className="ws" data-mobile={pane}>
        <aside className="pane pane-left" aria-label="Repository files">
          <FileTree repoId={repo.id} selected={target?.path ?? null} onOpen={openFromTree} onFiles={setKnown} reloadKey={repo.last_indexed_at} />
        </aside>
        <main id="main" className="pane pane-center" aria-label="Chat">
          <Chat repo={repo} knownFiles={known} onOpenFile={openFile} onSources={onSources} ask={ask} onAskConsumed={consumed} />
        </main>
        <aside className="pane pane-right" aria-label="Context">
          <div className="tabs" role="tablist" aria-label="Context panels">
            {tabs.map(([t, label]) => <button key={t} type="button" role="tab" id={`tab-${t}`} aria-selected={tab === t} aria-controls={`panel-${t}`} onClick={() => setTab(t)}>{label}</button>)}
          </div>
          <div className="tabpanel" role="tabpanel" id={`panel-${tab}`} aria-labelledby={`tab-${tab}`}>
            {tab === 'sources' ? <SourcesPanel sources={sources} degraded={degraded} onOpen={openFile} /> : null}
            {tab === 'file' ? <FileViewer repoId={repo.id} target={target} onAsk={askAbout} onOpenFile={openFromTree} /> : null}
            {tab === 'arch' ? <ArchitectureTab repo={repo} /> : null}
          </div>
        </aside>
      </div>
      <CommandPalette repoId={repo.id} open={palette} onClose={() => setPalette(false)} onOpen={openFromTree} />
      <ShortcutsDialog open={help} onClose={() => setHelp(false)} />
    </div>
  );
}

export default function WorkspaceScreen() {
  const { id } = useParams() as { id: string };
  const toast = useToast();
  const [busy, setBusy] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const activeInterval = (active: boolean | undefined) => (active ? 1100 : null);
  const status = usePolling((s) => api.indexStatus(id, s), { key: id, intervalMs: (d) => activeInterval(d ? statusMeta(d.repository.status).active || d.job?.is_active : false) });
  const detail = usePolling((s) => api.getRepository(id, s), { key: id, intervalMs: (d) => activeInterval(d ? statusMeta(d.repository.status).active : false) });
  const refreshAll = () => { status.refresh(); detail.refresh(); };

  const repo: Repository | undefined = detail.data?.repository;
  const job = status.data?.job ?? null;
  const err = (detail.error ?? status.error) as ApiError | null;

  async function start(force = false) {
    setBusy(true);
    try { await api.startIndex(id, { force }); refreshAll(); }
    catch (e) { toast.push('bad', (e as ApiError).message); }
    setBusy(false);
  }
  async function cancel() {
    setCancelling(true);
    try { await api.cancelIndex(id); refreshAll(); } catch (e) { toast.push('bad', (e as ApiError).message); }
    setCancelling(false);
  }

  let body;
  if (!repo && err) {
    body = (
      <div className="container container-narrow">
        <ErrorBanner title={err.status === 404 ? 'Repository not found' : 'Could not load this repository'} onRetry={err.status === 404 ? undefined : refreshAll}>{err.message}</ErrorBanner>
        <Link href="/repos" className="btn">Back to repositories</Link>
      </div>
    );
  } else if (!repo) {
    body = <div className="container"><p className="help"><Spinner label="Loading" /> Loading repository…</p></div>;
  } else if (statusMeta(repo.status).usable) {
    body = <Workspace repo={repo} onReindex={() => void start(false)} reindexing={busy} />;
  } else {
    const neverIndexed = repo.status === 'pending' && (!job || job.stage === 'scan' || job.status === 'completed');
    body = (
      <main id="main" className="container container-narrow">
        <div className="page-head"><h1><span className="help" style={{ fontWeight: 500 }}>{repo.owner} / </span>{repo.name}</h1><StatusBadge status={repo.status} /></div>
        {repo.description ? <p className="help">{repo.description}</p> : null}
        {neverIndexed ? (
          <div className="card empty">
            <Icon name="database" size={30} /><h2>This repository has not been indexed yet</h2>
            <p>Index it automatically with sensible defaults, or review the file filters and chunking first.</p>
            <div style={{ display: 'flex', gap: 10, justifyContent: 'center' }}>
              <button type="button" className="btn btn-primary" onClick={() => void start(false)} disabled={busy}>{busy ? <Spinner /> : <Icon name="play" />}Index now</button>
              <Link href={`/repos/${id}/setup`} className="btn"><Icon name="sliders" />Configure manually</Link>
            </div>
          </div>
        ) : (
          <div className="card">
            <JobProgress job={job} onCancel={() => void cancel()} cancelling={cancelling} onRetry={() => void start(false)} />
          </div>
        )}
        <p style={{ marginTop: 16 }}><Link href="/repos">← All repositories</Link></p>
      </main>
    );
  }
  return (
    <div className="app">
      <AppHeader />
      {body}
    </div>
  );
}
