import test from 'node:test';
import assert from 'node:assert/strict';
import { createSseParser, readSse, type SseMessage } from '../../src/lib/sse';
import { ApiError, api, encodePath, request, setFetch, setWakeDelays, streamChat } from '../../src/lib/api';
import type { ChatEvent } from '../../src/lib/types';

const STREAM =
  'event: meta\ndata: {"conversation_id":"c1"}\n\n: ping\n\nevent: delta\ndata: {"text":"Hel"}\n\n' +
  'event: delta\ndata: {"text":"lo\\nworld"}\n\nevent: done\ndata: {"ok":true}\n\n';
const EXPECTED = [
  { event: 'meta', data: { conversation_id: 'c1' } }, { event: 'delta', data: { text: 'Hel' } },
  { event: 'delta', data: { text: 'lo\nworld' } }, { event: 'done', data: { ok: true } },
];

test('SSE parser yields identical events for every possible chunk boundary', () => {
  for (let cut = 0; cut <= STREAM.length; cut++) {
    const got: SseMessage[] = [];
    const p = createSseParser((m) => got.push(m));
    p.push(STREAM.slice(0, cut));
    p.push(STREAM.slice(cut));
    p.flush();
    assert.deepEqual(got, EXPECTED, `split at ${cut}`);
  }
});

test('SSE parser: CRLF, heartbeats, multi-line data, raw text, trailing event without blank line', () => {
  const got: SseMessage[] = [];
  const p = createSseParser((m) => got.push(m));
  p.push('event: a\r\ndata: 1\r\n\r\n: ping\r\n\r\ndata: line1\ndata: line2\n\nevent: z\ndata: not json\n\nevent: tail\ndata: {"x":1}');
  assert.equal(got.length, 3);
  p.flush();
  assert.deepEqual(got, [{ event: 'a', data: 1 }, { event: 'message', data: 'line1\nline2' }, { event: 'z', data: 'not json' }, { event: 'tail', data: { x: 1 } }]);
});

const streamOf = (chunks: string[], delay = 0) =>
  new ReadableStream<Uint8Array>({
    async start(c) {
      const enc = new TextEncoder();
      for (const ch of chunks) { if (delay) await new Promise((r) => setTimeout(r, delay)); c.enqueue(enc.encode(ch)); }
      c.close();
    },
  });

test('readSse decodes multi-byte characters split across chunks', async () => {
  const bytes = new TextEncoder().encode('event: delta\ndata: {"text":"héllo ✓ 日本"}\n\n');
  const stream = new ReadableStream<Uint8Array>({ start(c) { for (let i = 0; i < bytes.length; i += 3) c.enqueue(bytes.slice(i, i + 3)); c.close(); } });
  const got: SseMessage[] = [];
  await readSse(stream, (m) => got.push(m));
  assert.deepEqual(got, [{ event: 'delta', data: { text: 'héllo ✓ 日本' } }]);
});

const json = (body: unknown, status = 200, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json', ...headers } });

test('request: typed API errors, legacy detail, validation lists, non-JSON, network failure', async () => {
  setFetch(async () => json({ error: { code: 'repository_not_found', message: 'Nope', details: { retry_after: 7 } }, detail: 'Nope' }, 404));
  await assert.rejects(request('/x'), (e: ApiError) => e.code === 'repository_not_found' && e.status === 404 && e.message === 'Nope' && e.retryAfter === 7);
  setFetch(async () => json({ detail: 'Not found' }, 404));
  await assert.rejects(request('/x'), (e: ApiError) => e.code === 'http_error' && e.message === 'Not found');
  setFetch(async () => json({ detail: [{ loc: ['body', 'url'], msg: 'too short' }] }, 422));
  await assert.rejects(request('/x'), (e: ApiError) => e.code === 'validation_failed');
  setWakeDelays([]); // no cold-start waiting: a gateway page surfaces as an error right away
  setFetch(async () => new Response('<html>Bad gateway</html>', { status: 502 }));
  await assert.rejects(request('/x'), (e: ApiError) => e.status === 502 && /error \(502\)/.test(e.message));
  setWakeDelays(null);
  setFetch(async () => { throw new TypeError('fetch failed'); });
  await assert.rejects(request('/x'), (e: ApiError) => e.code === 'network_error' && e.status === 0);
  setFetch(async () => { const e = new Error('aborted'); e.name = 'AbortError'; throw e; });
  await assert.rejects(request('/x'), (e: Error) => e.name === 'AbortError');
  setFetch(null);
});

test('request waits out a sleeping backend (host 502/503 pages), but not the API\'s own JSON 503', async () => {
  const waking: boolean[] = [];
  const g = globalThis as any;
  const prevWindow = g.window;
  g.window = { dispatchEvent: (e: CustomEvent) => { if (e.type === 'repomind:waking') waking.push(e.detail); return true; } };
  try {
    setWakeDelays([1, 1, 1, 1]);
    let calls = 0;
    setFetch(async (_u, init) => {
      calls++;
      if (calls === 2) throw new TypeError('connection reset'); // instance restarting
      if (calls < 4) return new Response('<html>Service waking up</html>', { status: calls === 1 ? 502 : 503 });
      return json({ ok: true, method: init?.method });
    });
    assert.deepEqual(await request('/api/repositories', { method: 'POST', body: { url: 'x' } }), { ok: true, method: 'POST' });
    assert.equal(calls, 4);
    assert.deepEqual(waking, [true, false]);

    calls = 0;
    setFetch(async () => { calls++; return json({ error: { code: 'provider_unavailable', message: 'LLM down' } }, 503); });
    await assert.rejects(request('/x'), (e: ApiError) => e.code === 'provider_unavailable' && e.status === 503);
    assert.equal(calls, 1);

    calls = 0;
    setFetch(async () => { calls++; return new Response('<html>Bad gateway</html>', { status: 502 }); });
    await assert.rejects(request('/x'), (e: ApiError) => e.status === 502);
    assert.equal(calls, 5); // first try + 4 retries, then the error is shown
    assert.deepEqual(waking, [true, false, true, false]);
  } finally {
    setWakeDelays(null);
    setFetch(null);
    g.window = prevWindow;
  }
});

test('request builds URLs, skips empty query values and sends JSON bodies', async () => {
  const seen: Array<{ url: string; init?: RequestInit }> = [];
  setFetch(async (url, init) => { seen.push({ url, init }); return json({ ok: true }); });
  await request('/api/x', { query: { q: 'a b&c', n: 0, empty: '', nothing: undefined, no: null } });
  assert.match(seen[0].url, /\/api\/x\?q=a%20b%26c&n=0$/);
  await api.createRepository('github.com/a/b', 'manual', { filters: { ignored_dirs: ['x'] } });
  assert.equal(seen[1].init?.method, 'POST');
  assert.deepEqual(JSON.parse(seen[1].init!.body as string), { url: 'github.com/a/b', mode: 'manual', settings: { filters: { ignored_dirs: ['x'] } } });
  await api.file('r1', 'src/my file#1.ts', { start: 3, end: 9 });
  assert.match(seen[2].url, /\/files\/src\/my%20file%231\.ts\?start=3&end=9$/);
  assert.equal(encodePath('a/b c/d?.py'), 'a/b%20c/d%3F.py');
  setFetch(null);
});

test('streamChat delivers events in order and sets stream:true', async () => {
  let sent: any;
  setFetch(async (_u, init) => { sent = JSON.parse(init!.body as string); return new Response(streamOf([STREAM.slice(0, 40), STREAM.slice(40)]), { status: 200 }); });
  const events: ChatEvent[] = [];
  await streamChat('r1', { message: 'hi' }, (e) => events.push(e));
  assert.deepEqual(events.map((e) => e.event), ['meta', 'delta', 'delta', 'done']);
  assert.equal(sent.stream, true);
  setFetch(null);
});

test('streamChat: HTTP errors before the stream are thrown (with retry-after) and nothing is emitted', async () => {
  setFetch(async () => json({ error: { code: 'rate_limited', message: 'Too many', details: { retry_after: 12 } } }, 429, { 'retry-after': '12' }));
  const events: ChatEvent[] = [];
  await assert.rejects(streamChat('r1', { message: 'hi' }, (e) => events.push(e)), (e: ApiError) => e.code === 'rate_limited' && e.retryAfter === 12);
  assert.equal(events.length, 0);
  setFetch(null);
});

test('streamChat: aborting stops reading and rejects/returns without further events', async () => {
  const ctrl = new AbortController();
  setFetch(async () => new Response(streamOf(['event: delta\ndata: {"text":"a"}\n\n', 'event: delta\ndata: {"text":"b"}\n\n', 'event: delta\ndata: {"text":"c"}\n\n'], 30), { status: 200 }));
  const got: string[] = [];
  const p = streamChat('r1', { message: 'x' }, (e) => { if (e.event === 'delta') got.push(e.data.text); if (got.length === 1) ctrl.abort(); }, ctrl.signal);
  await p.catch(() => undefined);
  await new Promise((r) => setTimeout(r, 120));
  assert.ok(got.length <= 2 && got[0] === 'a', `received ${got.join(',')}`);
  setFetch(null);
});
