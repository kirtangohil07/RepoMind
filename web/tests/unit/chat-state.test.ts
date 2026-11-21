import test from 'node:test';
import assert from 'node:assert/strict';
import { canRegenerate, chatReducer, initialChatState, isBusy, lastQuestion, type ChatAction, type ChatState } from '../../src/lib/chat-state';
import type { ApiMessage, ChatEvent } from '../../src/lib/types';

const run = (actions: ChatAction[], from: ChatState = initialChatState) => actions.reduce(chatReducer, from);
const ev = (event: ChatEvent): ChatAction => ({ type: 'event', event });

const meta = ev({ event: 'meta', data: { conversation_id: 'c1', user_message_id: 'u1', assistant_message_id: 'a1', intent: 'qa', model: 'm', provider: 'p', generative: true, warnings: [] } });
const sources = ev({ event: 'sources', data: { count: 1, degraded: false, sources: [{ id: 'S1', file: 'a.py', start_line: 1, end_line: 5, symbol: 'f', kind: 'function', flagged: false }] } });
const delta = (text: string) => ev({ event: 'delta', data: { text } });
const cite = ev({ event: 'citations', data: { citations: [{ id: 'S1', file: 'a.py', start_line: 1, end_line: 5, symbol: 'f', kind: 'function', preview: 'def f' }], unknown_ids: [], unverified_paths: [], answer: null } });
const done = ev({ event: 'done', data: { message_id: 'a1', latency_ms: 42, warnings: ['no_citations'], usage: { input_tokens: 1, output_tokens: 2 } } });

test('a full answer: placeholder -> ids swapped -> sources -> streamed text -> citations -> done', () => {
  let s = run([{ type: 'send', question: 'How?' }]);
  assert.equal(s.phase, 'sending');
  assert.deepEqual(s.messages.map((m) => [m.role, m.status]), [['user', 'complete'], ['assistant', 'pending']]);
  s = run([meta], s);
  assert.equal(s.conversationId, 'c1');
  assert.deepEqual(s.messages.map((m) => m.id), ['u1', 'a1']);
  assert.equal(s.phase, 'retrieving');
  s = run([sources, delta('Hello '), delta('world'), cite], s);
  assert.equal(s.phase, 'generating');
  assert.equal(s.messages[1].content, 'Hello world');
  assert.equal(s.messages[1].status, 'streaming');
  assert.equal(s.sources.length, 1);
  assert.equal(s.messages[1].citations[0].id, 'S1');
  s = run([done], s);
  assert.equal(s.phase, 'idle');
  assert.equal(s.messages[1].status, 'complete');
  assert.equal(s.messages[1].latencyMs, 42);
  assert.deepEqual(s.messages[1].warnings, ['no_citations']);
  assert.ok(canRegenerate(s));
});

test('citations event can replace the streamed text (unknown markers removed) and add the unverified-path warning', () => {
  let s = run([{ type: 'send', question: 'q' }, meta, delta('See [S9]'),
    ev({ event: 'citations', data: { citations: [], unknown_ids: ['S9'], unverified_paths: ['x/y.py'], answer: 'See' } })]);
  assert.equal(s.messages[1].content, 'See');
  assert.ok(s.messages[1].warnings.includes('unverified_paths'));
  s = run([done], s);
  assert.equal(s.messages[1].warnings.filter((w) => w === 'unverified_paths').length, 1); // no duplicates
});

test('sending while busy is ignored; regenerate requires an idle conversation ending with an answer', () => {
  const busy = run([{ type: 'send', question: 'one' }]);
  assert.equal(run([{ type: 'send', question: 'two' }], busy).messages.length, 2);
  assert.equal(isBusy(busy), true);
  assert.equal(run([{ type: 'regenerate' }], busy), busy);
  assert.equal(canRegenerate(busy), false);
  assert.equal(chatReducer(initialChatState, { type: 'regenerate' }), initialChatState);
});

test('regenerate drops the last answer and keeps the question', () => {
  let s = run([{ type: 'send', question: 'Q' }, meta, sources, delta('old'), cite, done]);
  s = run([{ type: 'regenerate' }], s);
  assert.deepEqual(s.messages.map((m) => [m.role, m.content, m.status]), [['user', 'Q', 'complete'], ['assistant', '', 'pending']]);
  assert.equal(s.phase, 'sending');
  assert.equal(s.sources.length, 0);
});

test('abort keeps the partial answer as "stopped"', () => {
  let s = run([{ type: 'send', question: 'Q' }, meta, sources, delta('partial')]);
  s = run([{ type: 'abort' }], s);
  assert.equal(s.phase, 'idle');
  assert.deepEqual([s.messages[1].status, s.messages[1].content], ['stopped', 'partial']);
  assert.ok(canRegenerate(s));
  // abort after completion changes nothing
  const finished = run([{ type: 'send', question: 'Q' }, meta, delta('x'), done]);
  assert.equal(run([{ type: 'abort' }], finished).messages[1].status, 'complete');
});

test('stream error keeps partial text and records the error; request failure removes the empty placeholder', () => {
  let s = run([{ type: 'send', question: 'Q' }, meta, delta('half'), ev({ event: 'error', data: { code: 'llm_error', message: 'boom', message_id: 'a1', partial: true } })]);
  assert.deepEqual([s.messages[1].status, s.messages[1].content, s.messages[1].error?.code], ['error', 'half', 'llm_error']);
  assert.equal(s.phase, 'idle');

  s = run([{ type: 'send', question: 'Q2' }, { type: 'failed', code: 'rate_limited', message: 'Too many', retryAfter: 9 }]);
  assert.equal(s.messages.length, 0); // neither the question nor the empty placeholder stay behind
  assert.deepEqual(s.failure, { code: 'rate_limited', message: 'Too many', retryAfter: 9, question: 'Q2' });
  assert.equal(run([{ type: 'dismiss-failure' }], s).failure, null);
  assert.equal(run([{ type: 'send', question: 'again' }], s).failure, null);
  // after earlier turns, only the failed turn is removed
  const two = run([{ type: 'send', question: 'A' }, meta, delta('x'), done, { type: 'send', question: 'B' }, { type: 'failed', code: 'network_error', message: 'down' }]);
  assert.deepEqual(two.messages.map((m) => m.content), ['A', 'x']);
  assert.equal(two.failure?.question, 'B');
  assert.equal(lastQuestion(two), 'A');
});

test('loading history: stuck "streaming" messages become "stopped"; reset clears everything', () => {
  const api: ApiMessage[] = [
    { id: 'u', role: 'user', content: 'Q', citations: [], retrieval: [], model: null, latency_ms: null, status: 'complete', error: null, created_at: '' },
    { id: 'a', role: 'assistant', content: 'partial', citations: [], retrieval: [], model: 'm', latency_ms: null, status: 'streaming', error: null, created_at: '' },
  ];
  const s = run([{ type: 'load', conversationId: 'c9', messages: api }]);
  assert.equal(s.conversationId, 'c9');
  assert.equal(s.messages[1].status, 'stopped');
  assert.equal(run([{ type: 'reset' }], s).messages.length, 0);
  assert.equal(canRegenerate(s), true);
});

test('regenerating a conversation that was just created locally (temporary ids) is not offered', () => {
  const s = run([{ type: 'send', question: 'Q' }, { type: 'abort' }]);
  assert.equal(canRegenerate(s), false); // the server has no message to regenerate yet
});

test('events are no-ops when there is no assistant message to update', () => {
  assert.equal(chatReducer(initialChatState, delta('x')).messages.length, 0);
});
