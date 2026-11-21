'use client';
import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from 'react';
import { relativeTime } from '@/lib/format';
import type { ConversationSummary } from '@/lib/types';
import { Icon } from './ui';

/** Group conversations like a chat app: Today, Yesterday, Previous 7 days, Previous 30 days, Older. */
export function groupConversations(convs: ConversationSummary[], now: Date = new Date()): Array<[string, ConversationSummary[]]> {
  const startOfDay = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const day = 86_400_000;
  const buckets: Array<[string, (t: number) => boolean]> = [
    ['Today', (t) => t >= startOfDay],
    ['Yesterday', (t) => t >= startOfDay - day],
    ['Previous 7 days', (t) => t >= startOfDay - 7 * day],
    ['Previous 30 days', (t) => t >= startOfDay - 30 * day],
    ['Older', () => true],
  ];
  const out = new Map<string, ConversationSummary[]>();
  for (const c of [...convs].sort((a, b) => Date.parse(b.updated_at) - Date.parse(a.updated_at))) {
    const t = Date.parse(c.updated_at);
    const label = buckets.find(([, test]) => test(t))![0];
    out.set(label, [...(out.get(label) ?? []), c]);
  }
  return [...out.entries()];
}

export default function ChatHistory({ conversations, activeId, busy, onOpen, onNew, onRename, onDelete, onClose }: {
  conversations: ConversationSummary[]; activeId: string | null; busy: boolean;
  onOpen: (id: string) => void; onNew: () => void; onRename: (id: string, title: string) => Promise<void>;
  onDelete: (id: string) => Promise<void>; onClose: () => void;
}) {
  const [query, setQuery] = useState('');
  const [editing, setEditing] = useState<string | null>(null);
  const [draft, setDraft] = useState('');
  const [confirming, setConfirming] = useState<string | null>(null);
  const editRef = useRef<HTMLInputElement>(null);

  useEffect(() => { if (editing) editRef.current?.select(); }, [editing]);

  const groups = useMemo(() => {
    const q = query.trim().toLowerCase();
    return groupConversations(q ? conversations.filter((c) => (c.title || 'Untitled').toLowerCase().includes(q)) : conversations);
  }, [conversations, query]);

  const startEdit = (c: ConversationSummary) => { setConfirming(null); setEditing(c.id); setDraft(c.title || ''); };
  const commit = async () => {
    const id = editing, title = draft.trim();
    setEditing(null);
    if (id && title) await onRename(id, title);
  };
  const onEditKey = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter') { e.preventDefault(); void commit(); }
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); setEditing(null); }
  };

  return (
    <nav className="history" aria-label="Chat history">
      <div className="history-head">
        <span className="pane-title">History</span>
        <span className="spacer" />
        <button type="button" className="btn btn-ghost btn-sm btn-icon" onClick={onNew} aria-label="New chat" title="New chat"><Icon name="plus" /></button>
        <button type="button" className="btn btn-ghost btn-sm btn-icon" onClick={onClose} aria-label="Hide history" title="Hide history"><Icon name="x" /></button>
      </div>
      <div className="history-search">
        <Icon name="search" />
        <label className="sr-only" htmlFor="history-q">Search conversations</label>
        <input id="history-q" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search chats" autoComplete="off" />
      </div>
      <div className="history-list">
        {conversations.length === 0 ? <p className="help history-empty">No conversations yet. Your chats with this repository will appear here.</p> : null}
        {conversations.length > 0 && groups.length === 0 ? <p className="help history-empty">No chats match “{query}”.</p> : null}
        {groups.map(([label, items]) => (
          <div key={label} className="history-group">
            <div className="history-label">{label}</div>
            <ul>
              {items.map((c, i) => (
                <li key={c.id} className={`history-item${c.id === activeId ? ' active' : ''}`} style={{ animationDelay: `${Math.min(i, 12) * 25}ms` }}>
                  {editing === c.id ? (
                    <input ref={editRef} className="history-edit" value={draft} maxLength={120} aria-label="Conversation title"
                      onChange={(e) => setDraft(e.target.value)} onKeyDown={onEditKey} onBlur={() => void commit()} />
                  ) : confirming === c.id ? (
                    <div className="history-confirm">
                      <span>Delete this chat?</span>
                      <button type="button" className="btn btn-sm btn-danger" onClick={() => { setConfirming(null); void onDelete(c.id); }}>Delete</button>
                      <button type="button" className="btn btn-sm btn-ghost" onClick={() => setConfirming(null)}>Cancel</button>
                    </div>
                  ) : (
                    <>
                      <button type="button" className="history-open" onClick={() => onOpen(c.id)} disabled={busy && c.id !== activeId}
                        aria-current={c.id === activeId ? 'true' : undefined} title={c.title || 'Untitled'}>
                        <span className="history-title">{c.title || 'Untitled'}</span>
                        <span className="history-meta">{relativeTime(c.updated_at)} · {c.message_count} msg</span>
                      </button>
                      <span className="history-actions">
                        <button type="button" className="btn btn-ghost btn-sm btn-icon" onClick={() => startEdit(c)} aria-label={`Rename ${c.title || 'chat'}`} title="Rename"><Icon name="pencil" size={14} /></button>
                        <button type="button" className="btn btn-ghost btn-sm btn-icon" onClick={() => { setEditing(null); setConfirming(c.id); }} disabled={busy && c.id === activeId} aria-label={`Delete ${c.title || 'chat'}`} title="Delete"><Icon name="trash" size={14} /></button>
                      </span>
                    </>
                  )}
                </li>
              ))}
            </ul>
          </div>
        ))}
      </div>
    </nav>
  );
}
