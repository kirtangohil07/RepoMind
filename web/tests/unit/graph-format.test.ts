import test from 'node:test';
import assert from 'node:assert/strict';
import { NODE_H, NODE_W, layoutGraph } from '../../src/lib/graph-layout';
import { describeError, formatBytes, formatDuration, languageShares, plural, relativeTime, shortSha, statusMeta } from '../../src/lib/format';
import { validateGithubUrl } from '../../src/lib/validation';
import type { ArchEdge, ArchNode } from '../../src/lib/types';

const node = (id: string, layer: number): ArchNode => ({ id, label: id, role: id, kind: 'component', layer, file_count: 3, loc: 10, languages: {}, key_files: [] });
const edge = (from: string, to: string, inferred = false): ArchEdge => ({ from, to, weight: 2, kind: 'imports', inferred, evidence: [] });

const overlaps = (a: any, b: any) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;

test('layout: layers become rows, nothing overlaps, everything is inside the canvas, numbers are finite', () => {
  const nodes = [node('frontend', 0), node('api', 1), node('middleware', 1), node('services', 2), node('data', 3), node('ext_db', 3), node('utils', 4)];
  const edges = [edge('frontend', 'api'), edge('api', 'services'), edge('services', 'data'), edge('services', 'api'), edge('data', 'ext_db', true), edge('api', 'middleware'), edge('frontend', 'utils')];
  const g = layoutGraph(nodes, edges);
  assert.equal(g.nodes.length, 7);
  for (const a of g.nodes) {
    assert.ok(a.x >= 0 && a.y >= 0 && a.x + a.w <= g.width && a.y + a.h <= g.height, `${a.id} inside canvas`);
    for (const b of g.nodes) if (a !== b) assert.ok(!overlaps(a, b), `${a.id} overlaps ${b.id}`);
  }
  const row = (id: string) => g.nodes.find((n) => n.id === id)!.row;
  assert.ok(row('frontend') < row('api') && row('api') < row('services') && row('services') < row('data'));
  assert.equal(row('api'), row('middleware'));
  for (const e of g.edges) assert.ok(!/NaN|undefined|Infinity/.test(e.path + JSON.stringify(e.label)), e.id);
  const back = g.edges.find((e) => e.id === 'services->api')!;
  assert.equal(back.back, true); // the cycle is routed around, not through, the nodes
  assert.equal(g.edges.find((e) => e.id === 'data->ext_db')!.inferred, true);
  assert.equal(g.edges.filter((e) => e.back).length, 1);
});

// Walk every segment (M / L / C) of an edge path and report sampled points that fall inside a node that is not an endpoint.
function crossings(g: ReturnType<typeof layoutGraph>) {
  const hits: string[] = [];
  for (const e of g.edges) {
    const segs = [...e.path.matchAll(/([MLC])\s*([^MLC]*)/g)].map((m) => ({ cmd: m[1], n: (m[2].match(/-?\d+(\.\d+)?/g) ?? []).map(Number) }));
    let cx = 0, cy = 0, sampled = 0;
    const check = (x: number, y: number) => {
      for (const nd of g.nodes) {
        if (nd.id === e.from || nd.id === e.to) continue;
        if (x > nd.x + 1 && x < nd.x + nd.w - 1 && y > nd.y + 1 && y < nd.y + nd.h - 1) hits.push(`${e.id} crosses ${nd.id}`);
      }
    };
    for (const { cmd, n } of segs) {
      if (cmd === 'M') { [cx, cy] = n; continue; }
      for (let i = 1; i <= 60; i++) {
        const t = i / 60, u = 1 - t;
        let x: number, y: number;
        if (cmd === 'L') { x = cx + (n[0] - cx) * t; y = cy + (n[1] - cy) * t; }
        else { x = u ** 3 * cx + 3 * u * u * t * n[0] + 3 * u * t * t * n[2] + t ** 3 * n[4]; y = u ** 3 * cy + 3 * u * u * t * n[1] + 3 * u * t * t * n[3] + t ** 3 * n[5]; }
        check(x, y); sampled++;
      }
      [cx, cy] = cmd === 'L' ? [n[0], n[1]] : [n[4], n[5]];
    }
    assert.ok(sampled >= 60, `${e.id}: the sampler really walked the whole path (${sampled} samples)`);
  }
  return [...new Set(hits)];
}

test('layout: no edge is drawn through a node it does not connect (skip-level, same-row and back edges)', () => {
  const nodes = [node('frontend', 0), node('api', 1), node('middleware', 1), node('services', 2), node('data', 3), node('ext', 3), node('config', 4), node('utils', 4), node('other', 4)];
  const edges = [edge('frontend', 'api'), edge('frontend', 'utils'), edge('frontend', 'data'), edge('api', 'services'), edge('middleware', 'services'),
    edge('api', 'middleware'), edge('services', 'data'), edge('services', 'utils'), edge('data', 'config'), edge('config', 'api'), edge('data', 'ext', true),
    edge('config', 'other'), edge('services', 'api')];
  const laid = layoutGraph(nodes, edges);
  assert.ok(laid.edges.some((e) => (e.path.match(/[MLC]/g) ?? []).length >= 4), 'scenario includes multi-segment skip-level routes');
  assert.deepEqual(crossings(laid), []);
  const row = Array.from({ length: 4 }, (_, i) => node(`n${i}`, 2));
  assert.deepEqual(crossings(layoutGraph(row, [edge('n0', 'n3'), edge('n3', 'n0'), edge('n0', 'n1'), edge('n1', 'n3')])), []); // non-adjacent nodes in one row
});

test('layout: deterministic, wraps wide layers, ignores dangling edges, handles empty and single node', () => {
  const wide = Array.from({ length: 9 }, (_, i) => node(`n${i}`, 1));
  const g1 = layoutGraph(wide, []);
  assert.deepEqual(g1, layoutGraph([...wide].reverse(), []));
  assert.ok(g1.width <= 4 * NODE_W + 3 * 36 + 56 + 1, `width ${g1.width}`); // at most 4 per row
  assert.equal(new Set(g1.nodes.map((n) => n.row)).size, 3);
  const g2 = layoutGraph([node('a', 0), node('b', 1)], [edge('a', 'ghost'), edge('a', 'a'), edge('a', 'b')]);
  assert.deepEqual(g2.edges.map((e) => e.id), ['a->b']);
  assert.deepEqual(layoutGraph([], []), { width: 0, height: 0, nodes: [], edges: [] });
  const one = layoutGraph([node('solo', 3)], []);
  assert.deepEqual([one.nodes[0].w, one.nodes[0].h, one.height > NODE_H], [NODE_W, NODE_H, true]);
});

test('relativeTime / bytes / sha / durations / language shares / status', () => {
  const now = new Date('2026-06-15T12:00:00Z');
  assert.equal(relativeTime(null, now), 'never');
  assert.equal(relativeTime('garbage', now), 'unknown');
  assert.equal(relativeTime('2026-06-15T11:59:50Z', now), 'just now');
  assert.equal(relativeTime('2026-06-15T11:55:00Z', now), '5 minutes ago');
  assert.equal(relativeTime('2026-06-15T11:00:00Z', now), '1 hour ago');
  assert.equal(relativeTime('2026-06-12T12:00:00Z', now), '3 days ago');
  assert.equal(relativeTime('2026-03-15T12:00:00Z', now), '3 months ago');
  assert.equal(relativeTime('2024-06-15T12:00:00Z', now), '2 years ago');
  assert.deepEqual([shortSha('a'.repeat(40)), shortSha(null)], ['aaaaaaa', '—']);
  assert.deepEqual([formatBytes(0), formatBytes(1023), formatBytes(1536), formatBytes(5 * 1024 * 1024)], ['0 B', '1023 B', '1.5 KB', '5.0 MB']);
  assert.deepEqual([formatDuration(0.2), formatDuration(42), formatDuration(125)], ['<1s', '42s', '2m 5s']);
  assert.equal(plural(1, 'file'), '1 file');
  const shares = languageShares({ python: 600, typescript: 300, go: 60, rust: 30, c: 5, ruby: 5 }, 3);
  assert.deepEqual(shares.map((s) => s.name), ['python', 'typescript', 'go', 'other']);
  assert.ok(Math.abs(shares.reduce((a, s) => a + s.pct, 0) - 100) <= 2);
  assert.deepEqual(languageShares({}), []);
  assert.deepEqual([statusMeta('ready').usable, statusMeta('indexing').active, statusMeta('stale').usable, statusMeta('nonsense').label], [true, true, true, 'Not indexed']);
  assert.equal(describeError('repository_not_found', 'x').title, 'Repository not found');
  assert.equal(describeError('weird', 'Server said no').title, 'Server said no');
});

// The same cases the Python server tests use (shared/tests/test_part1_foundation.py) so client and server agree.
test('GitHub URL validation matches the server rules', () => {
  for (const good of ['https://github.com/pallets/click', 'http://www.github.com/pallets/click/', 'github.com/pallets/click.git', 'pallets/click',
    '  https://github.com/pallets/click  ', 'https://github.com/vercel/next.js']) {
    const r = validateGithubUrl(good);
    assert.ok(r.ok, good);
    if (r.ok) assert.equal(r.normalized.startsWith('https://github.com/'), true);
  }
  const r = validateGithubUrl('github.com/pallets/click.git');
  assert.deepEqual(r.ok && [r.owner, r.repo, r.normalized], ['pallets', 'click', 'https://github.com/pallets/click']);
  const tree = validateGithubUrl('https://github.com/o/r/tree/feature/login');
  assert.equal(tree.ok && tree.normalized, 'https://github.com/o/r/tree/feature/login');
  for (const bad of ['', '   ', 'https://gitlab.com/a/b', 'https://github.com/a', 'https://github.com/', 'https://u:p@github.com/a/b',
    'javascript:alert(1)', 'ftp://github.com/a/b', 'https://github.com/a/..', 'https://github.com.evil.io/a/b', 'https://evil.io/github.com/a/b',
    'https://github.com/-bad/repo', 'https://github.com/a/b c', 'not a url']) {
    const v = validateGithubUrl(bad);
    assert.equal(v.ok, false, `should reject ${JSON.stringify(bad)}`);
    if (!v.ok) assert.ok(v.message.length > 5);
  }
});
