'use client';
import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from 'react';
import { api, ApiError } from '@/lib/api';
import type { FileHit, TreeNode } from '@/lib/types';
import { useDebounced } from '@/lib/hooks';
import { ErrorBanner, Icon, Spinner } from './ui';

function flatten(node: TreeNode, out: string[] = []): string[] {
  for (const c of node.children ?? []) { if (c.type === 'file') out.push(c.path); else flatten(c, out); }
  return out;
}

function ancestors(path: string): string[] {
  const parts = path.split('/');
  return parts.slice(0, -1).map((_, i) => parts.slice(0, i + 1).join('/'));
}

function Row({ node, level, expanded, selected, onToggle, onOpen }: {
  node: TreeNode; level: number; expanded: Set<string>; selected: string | null;
  onToggle: (p: string) => void; onOpen: (p: string) => void;
}) {
  const isDir = node.type === 'dir';
  const open = isDir && expanded.has(node.path);
  return (
    <>
      <button type="button" role="treeitem" className="tree-row" aria-level={level} aria-expanded={isDir ? open : undefined}
        aria-selected={!isDir && selected === node.path} data-path={node.path} data-dir={isDir ? '1' : undefined}
        style={{ paddingLeft: 8 + (level - 1) * 14 }} tabIndex={-1} title={node.path}
        onClick={() => (isDir ? onToggle(node.path) : onOpen(node.path))}>
        {isDir ? <Icon name="chevron" className="tree-chev" /> : <span style={{ width: 14 }} />}
        <Icon name={isDir ? 'folder' : 'file'} />
        <span className="name">{node.name}</span>
        {isDir ? <span className="count">{node.file_count}</span> : null}
      </button>
      {open ? (
        <div role="group">
          {(node.children ?? []).map((c) => <Row key={c.path} node={c} level={level + 1} expanded={expanded} selected={selected} onToggle={onToggle} onOpen={onOpen} />)}
        </div>
      ) : null}
    </>
  );
}

/** Repository file explorer: nested tree with full keyboard support, plus fuzzy file search. */
export default function FileTree({ repoId, selected, onOpen, onFiles, reloadKey }: {
  repoId: string; selected: string | null; onOpen: (path: string) => void; onFiles?: (paths: Set<string>) => void; reloadKey?: unknown;
}) {
  const [tree, setTree] = useState<TreeNode | null>(null);
  const [total, setTotal] = useState(0);
  const [error, setError] = useState<ApiError | null>(null);
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [q, setQ] = useState('');
  const dq = useDebounced(q.trim(), 180);
  const [hits, setHits] = useState<FileHit[] | null>(null);
  const [searching, setSearching] = useState(false);
  const treeRef = useRef<HTMLDivElement>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const ctrl = new AbortController();
    setError(null);
    api.files(repoId, ctrl.signal).then((r) => {
      if (!('tree' in r)) return;
      setTree(r.tree);
      setTotal(r.total_files);
      onFiles?.(new Set(flatten(r.tree)));
      setExpanded((cur) => (cur.size ? cur : new Set(r.tree.children?.filter((c) => c.type === 'dir').map((c) => c.path) ?? [])));
    }).catch((e) => { if (e?.name !== 'AbortError') setError(e as ApiError); });
    return () => ctrl.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [repoId, reloadKey, attempt]);

  useEffect(() => { // reveal the open file
    if (selected) setExpanded((cur) => new Set([...cur, ...ancestors(selected)]));
  }, [selected]);

  useEffect(() => {
    if (!dq) { setHits(null); return; }
    const ctrl = new AbortController();
    setSearching(true);
    api.searchFiles(repoId, dq, ctrl.signal).then((r) => { if ('results' in r) setHits(r.results); setSearching(false); })
      .catch((e) => { if (e?.name !== 'AbortError') setSearching(false); });
    return () => ctrl.abort();
  }, [dq, repoId]);

  useEffect(() => { // roving tabindex: exactly one row is reachable with Tab
    const items = Array.from(treeRef.current?.querySelectorAll<HTMLElement>('[role="treeitem"]') ?? []);
    if (items.length && !items.some((x) => x.tabIndex === 0)) items[0].tabIndex = 0;
  });

  const toggle = (p: string) => setExpanded((cur) => { const n = new Set(cur); if (n.has(p)) n.delete(p); else n.add(p); return n; });
  const hitsList = useMemo(() => hits ?? [], [hits]);

  function onKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    const items = Array.from(treeRef.current?.querySelectorAll<HTMLElement>('[role="treeitem"]') ?? []);
    if (!items.length) return;
    const i = items.indexOf(document.activeElement as HTMLElement);
    const focus = (n: number) => { const el = items[Math.max(0, Math.min(items.length - 1, n))]; el?.focus(); items.forEach((x) => x.tabIndex = -1); if (el) el.tabIndex = 0; };
    const cur = items[i];
    switch (e.key) {
      case 'ArrowDown': e.preventDefault(); focus(i + 1); break;
      case 'ArrowUp': e.preventDefault(); focus(i - 1); break;
      case 'Home': e.preventDefault(); focus(0); break;
      case 'End': e.preventDefault(); focus(items.length - 1); break;
      case 'ArrowRight':
        if (cur?.dataset.dir && cur.getAttribute('aria-expanded') === 'false') { e.preventDefault(); toggle(cur.dataset.path!); }
        else if (cur?.dataset.dir) { e.preventDefault(); focus(i + 1); }
        break;
      case 'ArrowLeft':
        if (cur?.dataset.dir && cur.getAttribute('aria-expanded') === 'true') { e.preventDefault(); toggle(cur.dataset.path!); }
        else if (cur) { const lvl = Number(cur.getAttribute('aria-level')); for (let j = i - 1; j >= 0; j--) if (Number(items[j].getAttribute('aria-level')) < lvl) { e.preventDefault(); focus(j); break; } }
        break;
    }
  }

  return (
    <>
      <div className="pane-head">
        <span className="pane-title">Files{total ? ` · ${total}` : ''}</span>
      </div>
      <div style={{ padding: '8px 10px', flex: 'none' }}>
        <label className="sr-only" htmlFor="file-filter">Search files</label>
        <input id="file-filter" className="input" type="search" placeholder="Search files…" value={q} onChange={(e) => setQ(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'ArrowDown') { e.preventDefault(); (document.querySelector('.search-hit') as HTMLElement | null)?.focus(); } if (e.key === 'Escape') setQ(''); }}
          style={{ padding: '7px 10px', fontSize: 13.5 }} />
      </div>
      {error ? <div style={{ padding: 10 }}><ErrorBanner title="Could not load files" onRetry={() => setAttempt((n) => n + 1)}>{error.message}</ErrorBanner></div> : null}
      {!tree && !error ? <p className="help" style={{ padding: 14 }}><Spinner label="Loading files" /> Loading files…</p> : null}
      {hits !== null ? (
        <div className="tree" role="listbox" aria-label="File search results">
          {searching && !hitsList.length ? <p className="help" style={{ padding: 8 }}>Searching…</p> : null}
          {!searching && !hitsList.length ? <p className="help" style={{ padding: 8 }}>No files match “{dq}”.</p> : null}
          {hitsList.map((h) => (
            <button key={h.path} type="button" role="option" aria-selected={selected === h.path} className="search-hit" onClick={() => onOpen(h.path)}
              onKeyDown={(e) => {
                const items = Array.from(document.querySelectorAll<HTMLElement>('.search-hit')); const i = items.indexOf(e.currentTarget);
                if (e.key === 'ArrowDown') { e.preventDefault(); items[i + 1]?.focus(); }
                if (e.key === 'ArrowUp') { e.preventDefault(); (i === 0 ? document.getElementById('file-filter') : items[i - 1])?.focus(); }
              }}>
              <span className="p">{h.path}</span> <span className="s">{h.language ?? 'text'} · {h.lines} lines</span>
            </button>
          ))}
        </div>
      ) : tree ? (
        <div className="tree" ref={treeRef} role="tree" aria-label="Repository files" onKeyDown={onKeyDown}
          onFocus={(e) => { const t = e.target as HTMLElement; if (t.getAttribute('role') === 'treeitem') { treeRef.current?.querySelectorAll<HTMLElement>('[role="treeitem"]').forEach((x) => x.tabIndex = -1); t.tabIndex = 0; } }}>
          {(tree.children ?? []).map((c, i) => <Row key={c.path} node={c} level={1} expanded={expanded} selected={selected} onToggle={toggle} onOpen={onOpen} />)}
          {!tree.children?.length ? <p className="help" style={{ padding: 8 }}>No indexed files.</p> : null}
        </div>
      ) : null}
    </>
  );
}
