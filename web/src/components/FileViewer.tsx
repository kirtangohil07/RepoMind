'use client';
import { memo, useEffect, useMemo, useRef, useState } from 'react';
import { api, ApiError } from '@/lib/api';
import { highlight } from '@/lib/highlight';
import { formatBytes, formatNumber } from '@/lib/format';
import type { FileView } from '@/lib/types';
import { CopyButton, ErrorBanner, Icon, Spinner } from './ui';
import { TokenSpans } from './CodeBlock';

export interface FileTarget { path: string; start?: number; end?: number }
export interface AskContext { file: string; selection?: { text: string; file: string; start_line: number; end_line: number } }

const CHUNK = 100;

const Lines = memo(function Lines({ lines, hl }: { lines: ReturnType<typeof highlight>; hl: [number, number] | null }) {
  const chunks = [];
  for (let c = 0; c < lines.length; c += CHUNK) {
    chunks.push(
      <div key={c} className="code-chunk">
        {lines.slice(c, c + CHUNK).map((tokens, j) => {
          const n = c + j + 1;
          const on = hl && n >= hl[0] && n <= hl[1];
          return (
            <div key={n} className={`code-line${on ? ' hl' : ''}`} data-line={n}>
              <span className="ln" aria-hidden="true">{n}</span>
              <span className="lc"><TokenSpans tokens={tokens} />{tokens.length === 0 ? ' ' : ''}</span>
            </div>
          );
        })}
      </div>,
    );
  }
  return <>{chunks}</>;
});

function lineOf(node: Node | null): number | null {
  let el: Node | null = node;
  while (el && !(el instanceof HTMLElement && el.dataset.line)) el = el.parentNode;
  return el instanceof HTMLElement ? Number(el.dataset.line) : null;
}

/** Source viewer: highlighted code with line numbers, cited-range highlighting, symbol outline and "ask AI" actions. */
export default function FileViewer({ repoId, target, onAsk, onOpenFile }: {
  repoId: string; target: FileTarget | null; onAsk: (ctx: AskContext) => void; onOpenFile: (path: string) => void;
}) {
  const [data, setData] = useState<FileView | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [loading, setLoading] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [sel, setSel] = useState<{ text: string; start: number; end: number; x: number; y: number } | null>(null);
  const [jump, setJump] = useState<[number, number] | null>(null); // range chosen from the symbol outline
  const scroller = useRef<HTMLDivElement>(null);
  const path = target?.path;
  useEffect(() => setJump(null), [path, target?.start, target?.end]);

  useEffect(() => {
    if (!path) { setData(null); return; }
    const ctrl = new AbortController();
    setLoading(true);
    setError(null);
    api.file(repoId, path, undefined, ctrl.signal).then((d) => { setData(d); setLoading(false); })
      .catch((e) => { if (e?.name === 'AbortError') return; setError(e as ApiError); setData(null); setLoading(false); });
    return () => ctrl.abort();
  }, [repoId, path, attempt]);

  const lines = useMemo(() => (data ? highlight(data.content, data.language) : []), [data]);
  const range: [number, number] | null = jump ?? (target?.start ? [target.start, target.end ?? target.start] : null);

  useEffect(() => { // scroll the cited range into view
    if (!data || !range) return;
    const el = scroller.current?.querySelector<HTMLElement>(`[data-line="${range[0]}"]`);
    el?.scrollIntoView({ block: 'center' });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [data, target?.start, target?.end, jump]);

  function captureSelection() {
    const s = window.getSelection();
    if (!s || s.isCollapsed || !scroller.current || !s.anchorNode || !scroller.current.contains(s.anchorNode)) { setSel(null); return; }
    const a = lineOf(s.anchorNode), b = lineOf(s.focusNode);
    const text = s.toString();
    if (!a || !b || !text.trim()) { setSel(null); return; }
    const r = s.getRangeAt(0).getBoundingClientRect();
    setSel({ text: text.slice(0, 8000), start: Math.min(a, b), end: Math.max(a, b), x: Math.max(8, Math.min(r.right - 150, window.innerWidth - 190)), y: Math.max(8, r.bottom + 8) });
  }

  if (!target) {
    return <div className="empty" style={{ padding: 28 }}><Icon name="code" size={28} /><p>Select a file in the tree, or click a citation in the chat, to read the source here.</p></div>;
  }
  return (
    <>
      <div className="fv-head">
        <div className="fv-path">{target.path}</div>
        <div className="fv-actions">
          {data ? <>
            <span className="chip">{data.language ?? 'text'}</span>
            <span className="chip">{formatNumber(data.line_count)} lines</span>
            <span className="chip">{formatBytes(data.size_bytes)}</span>
            {data.role ? <span className="chip">{data.role}</span> : null}
          </> : null}
          <span className="spacer" />
          <CopyButton text={target.path} label="Copy path" />
          <button type="button" className="btn btn-sm btn-primary" onClick={() => onAsk({ file: target.path })}><Icon name="sparkles" />Ask AI about this file</button>
        </div>
        {data && data.secrets_redacted ? <p className="help"><Icon name="info" /> {data.secrets_redacted} possible secret{data.secrets_redacted === 1 ? '' : 's'} redacted in this file.</p> : null}
      </div>

      {loading && !data ? <p className="help" style={{ padding: 16 }}><Spinner label="Loading file" /> Loading {target.path}…</p> : null}
      {error ? <div style={{ padding: 12 }}><ErrorBanner title={error.code === 'file_not_found' ? 'This file is not in the index' : 'Could not load this file'} onRetry={error.code === 'file_not_found' ? undefined : () => setAttempt((n) => n + 1)}>
        {error.code === 'file_not_found' ? 'It may be excluded by the file filters (binary, generated, ignored directory or secret file).' : error.message}</ErrorBanner></div> : null}

      {data ? (
        <>
          {data.truncated ? <div className="banner banner-warn" style={{ margin: 10 }}><Icon name="info" />Large file: showing the first {formatNumber(data.end_line)} of {formatNumber(data.total_lines)} lines.</div> : null}
          <div className="code-view" ref={scroller} tabIndex={0} role="region" aria-label={`Source of ${data.path}`} onMouseUp={captureSelection} onKeyUp={captureSelection}
            onScroll={() => sel && setSel(null)}>
            <Lines lines={lines} hl={range} />
          </div>
          {sel ? (
            <button type="button" className="btn btn-sm btn-primary sel-btn" style={{ left: sel.x, top: sel.y }} onMouseDown={(e) => e.preventDefault()}
              onClick={() => { onAsk({ file: data.path, selection: { text: sel.text, file: data.path, start_line: sel.start, end_line: sel.end } }); setSel(null); window.getSelection()?.removeAllRanges(); }}>
              <Icon name="sparkles" />Ask about lines {sel.start}{sel.end !== sel.start ? `–${sel.end}` : ''}
            </button>
          ) : null}
          {data.symbols.length || data.imports.length || data.imported_by.length ? (
            <div style={{ maxHeight: '34%', overflow: 'auto', flex: 'none' }}>
              {data.symbols.length ? (
                <details className="symbol-list">
                  <summary style={{ cursor: 'pointer', fontWeight: 600 }}>Symbols ({data.symbols.length})</summary>
                  {data.symbols.map((s, i) => (
                    <button key={i} type="button" style={{ paddingLeft: 6 + (s.parent ? 14 : 0) }} onClick={() => setJump([s.start_line, s.end_line])}>
                      <span className="kind">{s.route ? 'route' : s.kind}</span><code>{s.name}</code>
                    </button>
                  ))}
                </details>
              ) : null}
              {data.imports.length ? <details className="symbol-list"><summary style={{ cursor: 'pointer', fontWeight: 600 }}>Imports ({data.imports.length})</summary>
                <ul className="detail-list">{data.imports.map((p) => <li key={p}><button type="button" onClick={() => onOpenFile(p)}>{p}</button></li>)}</ul></details> : null}
              {data.imported_by.length ? <details className="symbol-list"><summary style={{ cursor: 'pointer', fontWeight: 600 }}>Imported by ({data.imported_by.length})</summary>
                <ul className="detail-list">{data.imported_by.map((p) => <li key={p}><button type="button" onClick={() => onOpenFile(p)}>{p}</button></li>)}</ul></details> : null}
            </div>
          ) : null}
        </>
      ) : null}
    </>
  );
}
