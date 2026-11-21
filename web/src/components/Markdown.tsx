'use client';
import { createContext, Fragment, memo, useContext, useMemo, type ReactNode } from 'react';
import { parseMarkdown, type Block, type Inline } from '@/lib/markdown';
import type { Citation } from '@/lib/types';
import CodeBlock from './CodeBlock';

export interface MarkdownEnv {
  citations: Citation[];
  /** Paths known to exist in the repository; `inline code` that matches becomes a clickable file reference. */
  knownFiles: ReadonlySet<string> | null;
  onOpenFile: (path: string, start?: number, end?: number) => void;
}
const Env = createContext<MarkdownEnv>({ citations: [], knownFiles: null, onOpenFile: () => undefined });
export const MarkdownEnvProvider = Env.Provider;

const FILE_REF = /^([\w./@+-]+\.[A-Za-z0-9]{1,6})(?::(\d+)(?:-(\d+))?)?$/;

export function resolveKnownPath(path: string, known: ReadonlySet<string> | null): string | null {
  if (!known) return null;
  const p = path.replace(/^\.\//, '');
  if (known.has(p)) return p;
  if (!p.includes('/') && !p.includes('.')) return null;
  for (const k of known) if (k.endsWith('/' + p)) return k;
  return null;
}

function Cite({ ids }: { ids: string[] }) {
  const { citations, onOpenFile } = useContext(Env);
  return (
    <>
      {ids.map((id) => {
        const c = citations.find((x) => x.id === id);
        return c ? (
          <button key={id} type="button" className="cite" title={`${c.file}:${c.start_line}-${c.end_line}${c.symbol ? ` · ${c.symbol}` : ''}`}
            aria-label={`Source ${id}: ${c.file} lines ${c.start_line} to ${c.end_line}`} onClick={() => onOpenFile(c.file, c.start_line, c.end_line)}>{id}</button>
        ) : (
          <span key={id} className="cite cite-unknown" title="No matching source">{id}</span>
        );
      })}
    </>
  );
}

function InlineNodes({ nodes }: { nodes: Inline[] }): ReactNode {
  const { knownFiles, onOpenFile } = useContext(Env);
  return (
    <>
      {nodes.map((n, i) => {
        switch (n.t) {
          case 'text': return <Fragment key={i}>{n.v}</Fragment>;
          case 'br': return <br key={i} />;
          case 'strong': return <strong key={i}><InlineNodes nodes={n.c} /></strong>;
          case 'em': return <em key={i}><InlineNodes nodes={n.c} /></em>;
          case 'cite': return <Cite key={i} ids={n.ids} />;
          case 'link': return <a key={i} href={n.href} target="_blank" rel="noopener noreferrer nofollow"><InlineNodes nodes={n.c} /></a>;
          case 'code': {
            const m = FILE_REF.exec(n.v);
            const path = m ? resolveKnownPath(m[1], knownFiles) : null;
            if (m && path) {
              const start = m[2] ? parseInt(m[2], 10) : undefined;
              const end = m[3] ? parseInt(m[3], 10) : start;
              return <button key={i} type="button" className="filelink" title={`Open ${path}`} onClick={() => onOpenFile(path, start, end)}>{n.v}</button>;
            }
            return <code key={i}>{n.v}</code>;
          }
        }
      })}
    </>
  );
}

function BlockNodes({ blocks }: { blocks: Block[] }): ReactNode {
  return (
    <>
      {blocks.map((b, i) => {
        switch (b.t) {
          case 'p': return <p key={i}><InlineNodes nodes={b.c} /></p>;
          case 'heading': {
            const Tag = (`h${Math.min(b.level + 1, 6)}`) as 'h2';
            return <Tag key={i}><InlineNodes nodes={b.c} /></Tag>;
          }
          case 'code': return <CodeBlock key={i} lang={b.lang} code={b.v} open={b.open} />;
          case 'hr': return <hr key={i} />;
          case 'quote': return <blockquote key={i}><BlockNodes blocks={b.c} /></blockquote>;
          case 'list': {
            const items = b.items.map((it, j) => (
              <li key={j}><InlineNodes nodes={it.c} />{it.sub.length ? <BlockNodes blocks={it.sub} /> : null}</li>
            ));
            return b.ordered ? <ol key={i} start={b.start}>{items}</ol> : <ul key={i}>{items}</ul>;
          }
          case 'table':
            return (
              <table key={i}>
                <thead><tr>{b.head.map((h, j) => <th key={j} style={{ textAlign: b.align[j] ?? undefined }}><InlineNodes nodes={h} /></th>)}</tr></thead>
                <tbody>{b.rows.map((r, j) => <tr key={j}>{r.map((c, k) => <td key={k} style={{ textAlign: b.align[k] ?? undefined }}><InlineNodes nodes={c} /></td>)}</tr>)}</tbody>
              </table>
            );
        }
      })}
    </>
  );
}

/** Renders Markdown as React elements (never HTML strings). */
function Markdown({ text }: { text: string }) {
  const blocks = useMemo(() => parseMarkdown(text), [text]);
  return <div className="prose"><BlockNodes blocks={blocks} /></div>;
}
export default memo(Markdown);
