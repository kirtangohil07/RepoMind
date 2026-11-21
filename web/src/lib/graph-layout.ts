/** Deterministic layered layout for the architecture diagram (pure, no DOM). */
import type { ArchEdge, ArchNode } from './types';

export const NODE_W = 188;
export const NODE_H = 68;
const GAP_X = 36;
const GAP_Y = 84;
const PAD = 28;
const MAX_PER_ROW = 4;

export interface PlacedNode { id: string; x: number; y: number; w: number; h: number; row: number }
export interface PlacedEdge {
  id: string; from: string; to: string; path: string; weight: number; inferred: boolean;
  label: { x: number; y: number }; back: boolean;
}
export interface GraphLayout { width: number; height: number; nodes: PlacedNode[]; edges: PlacedEdge[] }

export function layoutGraph(nodes: ArchNode[], edges: ArchEdge[]): GraphLayout {
  if (!nodes.length) return { width: 0, height: 0, nodes: [], edges: [] };

  // 1. rows from the "layer" of each node (wide layers wrap so the diagram stays narrow)
  const byLayer = new Map<number, ArchNode[]>();
  for (const n of nodes) byLayer.set(n.layer, [...(byLayer.get(n.layer) ?? []), n]);
  const rows: ArchNode[][] = [];
  for (const layer of [...byLayer.keys()].sort((a, b) => a - b)) {
    const group = byLayer.get(layer)!.sort((a, b) => a.id.localeCompare(b.id));
    for (let i = 0; i < group.length; i += MAX_PER_ROW) rows.push(group.slice(i, i + MAX_PER_ROW));
  }

  // 2. order nodes inside rows by the barycenter of their neighbours (few passes -> fewer crossings)
  const rowOf = new Map<string, number>();
  rows.forEach((r, i) => r.forEach((n) => rowOf.set(n.id, i)));
  const pos = new Map<string, number>();
  const refresh = () => rows.forEach((r) => r.forEach((n, i) => pos.set(n.id, i)));
  refresh();
  const neighbours = (id: string) => edges.flatMap((e) => (e.from === id ? [e.to] : e.to === id ? [e.from] : []))
    .filter((x) => rowOf.has(x) && x !== id);
  for (let pass = 0; pass < 4; pass++) {
    rows.forEach((r, ri) => {
      const score = (n: ArchNode) => {
        const ns = neighbours(n.id).filter((x) => rowOf.get(x) !== ri);
        return ns.length ? ns.reduce((a, x) => a + (pos.get(x) ?? 0), 0) / ns.length : pos.get(n.id)!;
      };
      r.sort((a, b) => score(a) - score(b) || a.id.localeCompare(b.id));
    });
    refresh();
  }

  // 3. coordinates (rows centred on the widest row)
  const rowWidth = (n: number) => n * NODE_W + (n - 1) * GAP_X;
  const width = Math.max(...rows.map((r) => rowWidth(r.length))) + PAD * 2;
  const placed: PlacedNode[] = [];
  rows.forEach((r, ri) => {
    const start = (width - rowWidth(r.length)) / 2;
    r.forEach((n, i) => placed.push({ id: n.id, x: start + i * (NODE_W + GAP_X), y: PAD + ri * (NODE_H + GAP_Y), w: NODE_W, h: NODE_H, row: ri }));
  });
  const height = PAD * 2 + rows.length * NODE_H + (rows.length - 1) * GAP_Y;
  const byId = new Map(placed.map((p) => [p.id, p]));

  // 4. edges. They are routed so that no edge is ever drawn through a node it does not connect:
  //    - next row down: a short S-curve in the gap between the rows
  //    - skipping rows or pointing upwards: travel down a margin lane at the side of the diagram
  //    - same row: an arc above the nodes (so it cannot cut through nodes standing in between)
  const placedEdges: PlacedEdge[] = [];
  const lane = (nx: number) => (nx + NODE_W / 2 > width / 2 ? width - PAD / 2 : PAD / 2);
  for (const e of edges) {
    const a = byId.get(e.from), b = byId.get(e.to);
    if (!a || !b || a === b) continue;
    const rowDiff = b.row - a.row;
    let path: string, label: { x: number; y: number };
    if (rowDiff === 1) {
      const x1 = a.x + a.w / 2, y1 = a.y + a.h, x2 = b.x + b.w / 2, y2 = b.y;
      const my = (y1 + y2) / 2;
      path = `M ${x1} ${y1} C ${x1} ${my}, ${x2} ${my}, ${x2} ${y2}`;
      label = { x: (x1 + x2) / 2, y: my };
    } else if (rowDiff === 0) {
      const x1 = a.x + a.w / 2, x2 = b.x + b.w / 2, y = a.y, rise = 38 + Math.min(40, Math.abs(x2 - x1) / 8);
      path = `M ${x1} ${y} C ${x1} ${y - rise}, ${x2} ${y - rise}, ${x2} ${y}`;
      label = { x: (x1 + x2) / 2, y: y - rise * 0.75 };
    } else {
      const down = rowDiff > 0;
      const x1 = down ? a.x + a.w / 2 : a.x + (lane(a.x) > a.x ? a.w : 0), y1 = down ? a.y + a.h : a.y + a.h / 2;
      const x2 = b.x + b.w / 2, y2 = b.y;
      const side = down ? (lane(Math.min(a.x, b.x)) + lane(Math.max(a.x, b.x))) / 2 < width / 2 ? PAD / 2 : width - PAD / 2 : lane(a.x);
      path = down
        ? `M ${x1} ${y1} C ${x1} ${y1 + GAP_Y * 0.55}, ${side} ${y1 + GAP_Y * 0.55}, ${side} ${y1 + GAP_Y}` // leave the source, reach the lane
          + ` L ${side} ${y2 - GAP_Y} C ${side} ${y2 - GAP_Y * 0.55}, ${x2} ${y2 - GAP_Y * 0.55}, ${x2} ${y2}`
        : `M ${x1} ${y1} C ${side} ${y1}, ${side} ${y2 - 30}, ${x2} ${y2}`;
      label = { x: side, y: (y1 + y2) / 2 };
    }
    placedEdges.push({ id: `${e.from}->${e.to}`, from: e.from, to: e.to, path, weight: e.weight, inferred: e.inferred, label, back: rowDiff < 0 });
  }
  return { width, height, nodes: placed, edges: placedEdges };
}
