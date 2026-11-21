'use client';
import { memo } from 'react';
import { WARNING_TEXT, type ChatMessage as Msg } from '@/lib/chat-state';
import { formatDuration } from '@/lib/format';
import Markdown from './Markdown';
import { CopyButton, Icon, Spinner } from './ui';

function Citations({ msg, onOpen }: { msg: Msg; onOpen: (p: string, s?: number, e?: number) => void }) {
  if (!msg.citations.length) return null;
  return (
    <details className="refs" open>
      <summary><Icon name="file" />Relevant files ({msg.citations.length})</summary>
      {msg.citations.map((c) => (
        <button key={c.id} type="button" className="ref" onClick={() => onOpen(c.file, c.start_line, c.end_line)}>
          <span className="rid">{c.id}</span>
          <span className="rp">{c.file}:{c.start_line}-{c.end_line}</span>
          {c.symbol ? <span className="rs">{c.kind} {c.symbol}</span> : null}
          {c.preview ? <pre>{c.preview}</pre> : null}
        </button>
      ))}
    </details>
  );
}

function ChatMessage({ msg, last, canRegenerate, onRegenerate, onOpenFile, onRetry }: {
  msg: Msg; last: boolean; canRegenerate: boolean; onRegenerate: () => void; onRetry?: () => void;
  onOpenFile: (p: string, s?: number, e?: number) => void;
}) {
  if (msg.role === 'user') {
    return <div className="msg msg-user"><div className="bubble">{msg.content}</div></div>;
  }
  const live = msg.status === 'pending' || msg.status === 'streaming';
  return (
    <article className="msg msg-ai" aria-label="Answer" data-status={msg.status}>
      <div className="who">
        <span className="brand-mark"><Icon name="logo" /></span>RepoMind
        {msg.model ? <span className="chip">{msg.model}</span> : null}
        {msg.status === 'stopped' ? <span className="badge badge-idle">Stopped</span> : null}
      </div>

      {msg.status === 'pending' ? (
        <div className="thinking" role="status"><Spinner /> Searching the repository…</div>
      ) : (
        <>
          {msg.content ? <Markdown text={msg.content} /> : live ? <div className="thinking" role="status"><Spinner />{msg.sources.length ? `Reading ${msg.sources.length} source${msg.sources.length === 1 ? '' : 's'}…` : 'Thinking…'}</div> : null}
          {live && msg.content ? <span className="caret" aria-hidden="true" /> : null}
        </>
      )}

      {msg.status === 'error' && msg.error ? (
        <div className="banner banner-bad" role="alert" style={{ marginTop: 10 }}><Icon name="alert" />
          <div style={{ flex: 1 }}><strong>{msg.content ? 'The answer was interrupted' : 'No answer was generated'}</strong><div className="help">{msg.error.message}</div></div>
          {last && canRegenerate ? <button type="button" className="btn btn-sm" onClick={onRegenerate}><Icon name="refresh" />Try again</button> : null}
        </div>
      ) : null}
      {msg.warnings.filter((w) => WARNING_TEXT[w]).map((w) => (
        <div key={w} className="banner banner-warn" style={{ marginTop: 10, fontSize: 13.5 }}><Icon name="alert" />{WARNING_TEXT[w]}</div>
      ))}

      {!live ? <Citations msg={msg} onOpen={onOpenFile} /> : null}

      {!live && msg.content ? (
        <div className="msg-actions">
          <CopyButton text={msg.content} label="Copy answer" />
          {last && canRegenerate && msg.status !== 'error' ? <button type="button" className="btn btn-ghost btn-sm" onClick={onRegenerate}><Icon name="refresh" />Regenerate</button> : null}
          {msg.latencyMs ? <span>{formatDuration(msg.latencyMs / 1000)}</span> : null}
        </div>
      ) : null}
    </article>
  );
}
export default memo(ChatMessage);
