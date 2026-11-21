'use client';
import { useEffect, useRef, useState } from 'react';
import { api } from '@/lib/api';
import type { FileHit } from '@/lib/types';
import { useDebounced } from '@/lib/hooks';
import { Dialog, Spinner } from './ui';

/** Ctrl/Cmd+K quick file open. */
export default function CommandPalette({ repoId, open, onClose, onOpen }: { repoId: string; open: boolean; onClose: () => void; onOpen: (path: string) => void }) {
  const [q, setQ] = useState('');
  const dq = useDebounced(q.trim(), 120);
  const [hits, setHits] = useState<FileHit[]>([]);
  const [busy, setBusy] = useState(false);
  const [active, setActive] = useState(0);
  const listRef = useRef<HTMLDivElement>(null);

  useEffect(() => { if (open) { setQ(''); setHits([]); setActive(0); } }, [open]);
  useEffect(() => {
    if (!open || !dq) { setHits([]); return; }
    const ctrl = new AbortController();
    setBusy(true);
    api.searchFiles(repoId, dq, ctrl.signal).then((r) => { if ('results' in r) { setHits(r.results.slice(0, 30)); setActive(0); } setBusy(false); })
      .catch((e) => { if (e?.name !== 'AbortError') setBusy(false); });
    return () => ctrl.abort();
  }, [dq, open, repoId]);
  useEffect(() => { listRef.current?.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: 'nearest' }); }, [active]);

  const choose = (p: string) => { onOpen(p); onClose(); };
  return (
    <Dialog open={open} onClose={onClose} title="Open file" wide>
      <label className="sr-only" htmlFor="palette-input">File name or path</label>
      <input id="palette-input" data-autofocus className="input" role="combobox" aria-expanded="true" aria-controls="palette-list" aria-activedescendant={hits[active] ? `pal-${active}` : undefined}
        placeholder="Type a file name or path…" value={q} onChange={(e) => setQ(e.target.value)} autoComplete="off"
        onKeyDown={(e) => {
          if (e.key === 'ArrowDown') { e.preventDefault(); setActive((a) => Math.min(a + 1, hits.length - 1)); }
          else if (e.key === 'ArrowUp') { e.preventDefault(); setActive((a) => Math.max(a - 1, 0)); }
          else if (e.key === 'Enter' && hits[active]) { e.preventDefault(); choose(hits[active].path); }
        }} />
      <div className="palette-list" id="palette-list" role="listbox" ref={listRef} aria-label="Matching files">
        {busy && !hits.length ? <p className="help" style={{ padding: 10 }}><Spinner /> Searching…</p> : null}
        {!busy && dq && !hits.length ? <p className="help" style={{ padding: 10 }}>No files match “{dq}”.</p> : null}
        {!dq ? <p className="help" style={{ padding: 10 }}>Start typing to search all indexed files.</p> : null}
        {hits.map((h, i) => (
          <div key={h.path} id={`pal-${i}`} role="option" aria-selected={i === active} className="search-hit" onMouseMove={() => setActive(i)} onClick={() => choose(h.path)}>
            <span className="p">{h.path}</span> <span className="s">{h.language ?? 'text'} · {h.lines} lines</span>
          </div>
        ))}
      </div>
      <div className="dialog-actions"><button type="button" className="btn" onClick={onClose}>Close</button></div>
    </Dialog>
  );
}

export function ShortcutsDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const rows: Array<[string, string]> = [['/', 'Focus the message box'], ['Ctrl / ⌘ + K', 'Open a file by name'], ['Enter', 'Send message'], ['Shift + Enter', 'New line in the message'],
    ['Esc', 'Stop generating / close a dialog'], ['↑ ↓ ← →', 'Navigate the file tree'], ['?', 'Show this help']];
  return (
    <Dialog open={open} onClose={onClose} title="Keyboard shortcuts">
      <table style={{ width: '100%', borderCollapse: 'collapse' }}>
        <tbody>{rows.map(([k, d]) => <tr key={k}><td style={{ padding: '6px 0', width: 150 }}><kbd>{k}</kbd></td><td>{d}</td></tr>)}</tbody>
      </table>
      <div className="dialog-actions"><button type="button" className="btn btn-primary" onClick={onClose} data-autofocus>Done</button></div>
    </Dialog>
  );
}
