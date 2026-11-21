'use client';
import { useMemo, useState, type KeyboardEvent } from 'react';
import { layoutGraph, NODE_H, NODE_W } from '@/lib/graph-layout';
import { plural } from '@/lib/format';
import type { Architecture } from '@/lib/types';

function clip(s: string, n: number): string { return s.length > n ? s.slice(0, n - 1) + '…' : s; }

/** Layered SVG diagram of the repository's components. Nodes are keyboard-focusable buttons. */
export default function ArchitectureGraph({ architecture, selected, onSelect, compact = false }: {
  architecture: Architecture; selected: string | null; onSelect: (id: string) => void; compact?: boolean;
}) {
  const layout = useMemo(() => layoutGraph(architecture.nodes, architecture.edges), [architecture]);
  const nodes = useMemo(() => new Map(architecture.nodes.map((n) => [n.id, n])), [architecture]);
  const [hover, setHover] = useState<string | null>(null);
  const focus = hover ?? selected;
  if (!layout.nodes.length) return <p className="help">No components were detected for this repository.</p>;
  const onKey = (e: KeyboardEvent, id: string) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onSelect(id); } };

  return (
    <>
      <div className="arch-wrap">
        <svg className="arch-svg" viewBox={`0 0 ${layout.width} ${layout.height}`} width={compact ? undefined : layout.width} role="group"
          aria-label="Architecture diagram: components and the imports between them">
          <defs>
            <marker id="arch-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
              <path d="M0 0L10 5L0 10z" fill="var(--text-faint)" />
            </marker>
          </defs>
          {layout.edges.map((e) => {
            const hot = focus && (e.from === focus || e.to === focus);
            return (
              <g key={e.id}>
                <path d={e.path} className={`arch-edge${e.inferred ? ' inferred' : ''}${hot ? ' hot' : ''}${focus && !hot ? ' dim' : ''}`} markerEnd="url(#arch-arrow)" />
                {!compact && e.weight > 1 && !e.inferred ? <text className="arch-label" x={e.label.x} y={e.label.y} textAnchor="middle">{e.weight}</text> : null}
              </g>
            );
          })}
          {layout.nodes.map((p) => {
            const n = nodes.get(p.id)!;
            const ext = n.kind === 'external';
            return (
              <g key={p.id} className={`arch-node${ext ? ' ext' : ''}`} transform={`translate(${p.x},${p.y})`} role="button" tabIndex={0} aria-pressed={selected === p.id}
                aria-label={`${n.label}${ext ? ', external dependency' : `, ${plural(n.file_count, 'file')}`}`} onClick={() => onSelect(p.id)} onKeyDown={(e) => onKey(e, p.id)}
                onMouseEnter={() => setHover(p.id)} onMouseLeave={() => setHover(null)} onFocus={() => setHover(p.id)} onBlur={() => setHover(null)}>
                <rect width={NODE_W} height={NODE_H} rx={11} />
                <text className="t1" x={NODE_W / 2} y={29} textAnchor="middle">{clip(n.label, 22)}</text>
                <text className="t2" x={NODE_W / 2} y={49} textAnchor="middle">{ext ? 'declared dependency' : `${plural(n.file_count, 'file')} · ${n.loc.toLocaleString('en-US')} lines`}</text>
              </g>
            );
          })}
        </svg>
      </div>
      <ul className="sr-only" aria-label="Connections between components">
        {architecture.edges.map((e) => <li key={`${e.from}-${e.to}`}>{nodes.get(e.from)?.label} {e.inferred ? 'depends on' : 'imports'} {nodes.get(e.to)?.label}{e.inferred ? '' : ` (${e.weight} imports)`}</li>)}
      </ul>
      {!compact ? <p className="help" style={{ marginTop: 8 }}>Solid arrows are real imports between components (number = import count). Dashed arrows are dependencies declared in manifests. Click a component to inspect its files.</p> : null}
    </>
  );
}
