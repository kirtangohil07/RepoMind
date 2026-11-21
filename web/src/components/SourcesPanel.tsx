'use client';
import type { SourceRef } from '@/lib/types';
import { Icon } from './ui';

/** The code the retriever found for the latest answer. */
export default function SourcesPanel({ sources, degraded, onOpen }: {
  sources: SourceRef[]; degraded: boolean; onOpen: (path: string, start?: number, end?: number) => void;
}) {
  if (!sources.length) {
    return <div className="empty" style={{ padding: 24 }}><Icon name="search" size={26} /><p>Ask a question and the code that was retrieved to answer it will be listed here.</p></div>;
  }
  return (
    <div className="panel-pad">
      {degraded ? <div className="banner banner-warn"><Icon name="info" />Semantic search was unavailable, so keyword matching was used.</div> : null}
      <p className="help" style={{ marginBottom: 10 }}>{sources.length} source{sources.length === 1 ? '' : 's'} used for the last answer:</p>
      {sources.map((s) => (
        <button key={s.id} type="button" className="source-item" onClick={() => onOpen(s.file, s.start_line, s.end_line)}>
          <span className="rid" style={{ fontWeight: 700, color: 'var(--accent)', marginRight: 8 }}>{s.id}</span>
          <code style={{ fontSize: 12.5, wordBreak: 'break-all' }}>{s.file}:{s.start_line}-{s.end_line}</code>
          {s.symbol ? <div className="help">{s.kind} <code>{s.symbol}</code></div> : null}
          {s.flagged ? <div className="help" style={{ color: 'var(--warn)' }}><Icon name="alert" /> Contains instruction-like text; treated strictly as data.</div> : null}
        </button>
      ))}
    </div>
  );
}
