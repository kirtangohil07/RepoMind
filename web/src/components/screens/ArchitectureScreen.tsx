'use client';
import { useEffect, useState } from 'react';
import { Link, useParams, useRouter } from '@/lib/nav';
import { api, ApiError } from '@/lib/api';
import { plural } from '@/lib/format';
import type { ArchNodeDetail, ArchitectureResponse } from '@/lib/types';
import AppHeader from '../AppHeader';
import ArchitectureGraph from '../ArchitectureGraph';
import { CopyButton, ErrorBanner, Icon, Spinner, StatusBadge } from '../ui';

export default function ArchitectureScreen() {
  const { id } = useParams() as { id: string };
  const router = useRouter();
  const [res, setRes] = useState<ArchitectureResponse | null>(null);
  const [err, setErr] = useState<ApiError | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [detail, setDetail] = useState<ArchNodeDetail | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const ctrl = new AbortController();
    setErr(null);
    api.architecture(id, ctrl.signal).then(setRes).catch((e) => { if (e?.name !== 'AbortError') setErr(e); });
    return () => ctrl.abort();
  }, [id, attempt]);

  useEffect(() => {
    if (!selected) { setDetail(null); return; }
    let alive = true;
    api.architectureNode(id, selected).then((d) => { if (alive) setDetail(d); }).catch(() => { if (alive) setDetail(null); });
    return () => { alive = false; };
  }, [id, selected]);

  const openFile = (p: string) => router.push(`/repos/${id}?file=${encodeURIComponent(p)}`);
  const a = res?.architecture;
  return (
    <div className="app">
      <AppHeader />
      <main id="main" className="container">
        <div className="page-head">
          <h1>Architecture</h1>
          {res ? <span className="help">{res.repository.full_name}</span> : null}
          {res ? <StatusBadge status={res.status} /> : null}
          <span className="spacer" />
          <Link href={`/repos/${id}`} className="btn btn-sm"><Icon name="message" />Back to chat</Link>
        </div>
        {err ? <ErrorBanner title="Could not load the architecture" onRetry={() => setAttempt((n) => n + 1)}>{err.message}</ErrorBanner> : null}
        {!res && !err ? <p className="help"><Spinner label="Loading" /> Loading architecture…</p> : null}
        {res && !a ? <div className="card empty"><Icon name="layers" size={30} /><h2>No architecture yet</h2><p>The architecture is derived once indexing has finished (status: {res.status}).</p><Link href={`/repos/${id}`} className="btn">Go to repository</Link></div> : null}
        {a ? (
          <>
            <p className="help" style={{ maxWidth: 780 }}>
              {a.stats.components} components and {a.stats.cross_component_imports} imports between them, derived from the real import graph across {a.stats.files} files. Nothing here is inferred by a model unless it is labelled as AI-generated.
            </p>
            <div className="arch-layout">
              <div><ArchitectureGraph architecture={a} selected={selected} onSelect={setSelected} /></div>
              <aside className="card" aria-live="polite" aria-label="Component details">
                {!selected || !detail ? (
                  <>
                    <h2 style={{ fontSize: 16 }}>Inspect a component</h2>
                    <p className="help">Click a box in the diagram to see its files and how it connects to the rest of the project.</p>
                    {a.most_imported.length ? <><h3 style={{ fontSize: 14 }}>Most imported files</h3>
                      <ul className="detail-list">{a.most_imported.slice(0, 6).map((m) => <li key={m.path}><button type="button" onClick={() => openFile(m.path)}>{m.path}</button> <span className="help">× {m.imported_by}</span></li>)}</ul></> : null}
                    {a.entry_points.length ? <><h3 style={{ fontSize: 14 }}>Entry points</h3>
                      <ul className="detail-list">{a.entry_points.slice(0, 6).map((p) => <li key={p}><button type="button" onClick={() => openFile(p)}>{p}</button></li>)}</ul></> : null}
                  </>
                ) : (
                  <>
                    <h2 style={{ fontSize: 17 }}>{detail.node.label}</h2>
                    <p className="help">{detail.node.kind === 'external' ? detail.node.evidence : `${plural(detail.node.file_count, 'file')} · ${detail.node.loc.toLocaleString('en-US')} lines`}</p>
                    {detail.files.length ? <><h3 style={{ fontSize: 14 }}>Files</h3>
                      <ul className="detail-list" style={{ maxHeight: 220, overflow: 'auto' }}>{detail.files.slice(0, 60).map((f) => <li key={f.path}><button type="button" onClick={() => openFile(f.path)}>{f.path}</button></li>)}</ul></> : null}
                    {detail.outgoing.length ? <><h3 style={{ fontSize: 14 }}>Depends on</h3>
                      <ul className="detail-list">{detail.outgoing.map((e) => <li key={e.to}><strong>{e.to}</strong> {e.inferred ? <span className="chip">declared</span> : <span className="help">{e.weight} imports</span>}
                        {e.evidence.slice(0, 2).map((ev, i) => <div key={i} className="help">{ev.note ?? `${ev.from_file} → ${ev.to_file}`}</div>)}</li>)}</ul></> : null}
                    {detail.incoming.length ? <><h3 style={{ fontSize: 14 }}>Used by</h3>
                      <ul className="detail-list">{detail.incoming.map((e) => <li key={e.from}><strong>{e.from}</strong> <span className="help">{e.weight} imports</span></li>)}</ul></> : null}
                  </>
                )}
              </aside>
            </div>

            {a.ai ? (
              <section className="card" style={{ marginTop: 22 }} aria-label="AI-generated summary">
                <h2 style={{ fontSize: 18 }}><Icon name="sparkles" /> AI summary <span className="chip">generated{a.ai.model ? ` by ${a.ai.model}` : ''}</span></h2>
                <p className="help">Written by a language model from the facts above. Only components that reference files which exist in this repository are shown.</p>
                {a.ai.summary ? <p>{a.ai.summary}</p> : null}
                {a.ai.components.map((c) => <div key={c.name} style={{ marginBottom: 10 }}><strong>{c.name}</strong> <span className="chip">{c.role}</span><div className="help">{c.description}</div>
                  <div>{c.files.map((f) => <button key={f} type="button" className="filelink" style={{ marginRight: 6 }} onClick={() => openFile(f)}>{f}</button>)}</div></div>)}
                {a.ai.flows.map((f) => <div key={f.name}><strong>{f.name}</strong><ol>{f.steps.map((s, i) => <li key={i}>{s}</li>)}</ol></div>)}
                {a.ai.notes.length ? <ul>{a.ai.notes.map((n, i) => <li key={i} className="help">{n}</li>)}</ul> : null}
              </section>
            ) : null}

            <details style={{ marginTop: 22 }}>
              <summary style={{ cursor: 'pointer', fontWeight: 600 }}>Mermaid source</summary>
              <div style={{ margin: '10px 0' }}><CopyButton text={a.mermaid} label="Copy Mermaid" className="btn btn-sm" /></div>
              <pre className="codeblock" style={{ padding: 12, overflow: 'auto', fontSize: 12.5 }}><code>{a.mermaid}</code></pre>
            </details>
          </>
        ) : null}
      </main>
    </div>
  );
}
