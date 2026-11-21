/** Pure state machine for the chat. All streaming/abort/regenerate behaviour lives here so it can be tested. */
import type { ApiMessage, ChatEvent, Citation, SourceRef } from './types';

export type MessageStatus = 'pending' | 'streaming' | 'complete' | 'stopped' | 'error';
export type Phase = 'idle' | 'sending' | 'retrieving' | 'generating';

export interface ChatMessage {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  status: MessageStatus;
  citations: Citation[];
  sources: SourceRef[];
  warnings: string[];
  error: { code: string; message: string } | null;
  model: string | null;
  latencyMs: number | null;
}

export interface ChatState {
  conversationId: string | null;
  messages: ChatMessage[];
  phase: Phase;
  /** Request-level failure (rate limit, not ready, network) that produced no assistant message. */
  failure: { code: string; message: string; retryAfter?: number | null; question: string | null } | null;
  /** What the retriever returned for the latest answer (shown in the Sources tab). */
  sources: SourceRef[];
  degraded: boolean;
  seq: number;
}

export type ChatAction =
  | { type: 'load'; conversationId: string | null; messages: ApiMessage[] }
  | { type: 'send'; question: string }
  | { type: 'regenerate' }
  | { type: 'event'; event: ChatEvent }
  | { type: 'abort' }
  | { type: 'failed'; code: string; message: string; retryAfter?: number | null }
  | { type: 'dismiss-failure' }
  | { type: 'reset' };

export const initialChatState: ChatState = {
  conversationId: null, messages: [], phase: 'idle', failure: null, sources: [], degraded: false, seq: 0,
};

const blank = (id: string, role: 'user' | 'assistant', content = '', status: MessageStatus = 'complete'): ChatMessage => ({
  id, role, content, status, citations: [], sources: [], warnings: [], error: null, model: null, latencyMs: null,
});

export function fromApi(m: ApiMessage): ChatMessage {
  // A message still marked "streaming" on load means the connection died: treat it as stopped.
  const status: MessageStatus = m.status === 'streaming' ? 'stopped' : m.status;
  return {
    ...blank(m.id, m.role, m.content, status), citations: m.citations ?? [], model: m.model, latencyMs: m.latency_ms,
    error: m.status === 'error' && m.error ? { code: 'error', message: m.error } : null,
  };
}

const lastIndex = (s: ChatState) => s.messages.length - 1;
const isActive = (p: Phase) => p !== 'idle';

function patchLast(state: ChatState, patch: (m: ChatMessage) => ChatMessage): ChatState {
  const i = lastIndex(state);
  if (i < 0 || state.messages[i].role !== 'assistant') return state;
  const messages = state.messages.slice();
  messages[i] = patch(messages[i]);
  return { ...state, messages };
}

export function chatReducer(state: ChatState, action: ChatAction): ChatState {
  switch (action.type) {
    case 'load':
      return { ...initialChatState, conversationId: action.conversationId, messages: action.messages.map(fromApi),
        sources: [], seq: state.seq + 1 };

    case 'reset':
      return { ...initialChatState, seq: state.seq + 1 };

    case 'send': {
      if (isActive(state.phase)) return state;
      const n = state.seq + 1;
      return { ...state, seq: n, phase: 'sending', failure: null, sources: [], degraded: false, messages: [
        ...state.messages, blank(`tmp-u-${n}`, 'user', action.question), blank(`tmp-a-${n}`, 'assistant', '', 'pending')] };
    }

    case 'regenerate': {
      if (isActive(state.phase)) return state;
      const i = lastIndex(state);
      if (i < 1 || state.messages[i].role !== 'assistant') return state;
      const n = state.seq + 1;
      const messages = state.messages.slice(0, i);
      return { ...state, seq: n, phase: 'sending', failure: null, sources: [], degraded: false,
        messages: [...messages, blank(`tmp-a-${n}`, 'assistant', '', 'pending')] };
    }

    case 'event': {
      const ev = action.event;
      switch (ev.event) {
        case 'meta': {
          const m = ev.data;
          const messages = state.messages.map((msg, i, arr) => {
            if (msg.role === 'assistant' && i === arr.length - 1) {
              return { ...msg, id: m.assistant_message_id, model: m.model || null, warnings: m.warnings ?? [], status: 'streaming' as const };
            }
            if (msg.role === 'user' && i === arr.length - 2 && msg.id.startsWith('tmp-')) return { ...msg, id: m.user_message_id };
            return msg;
          });
          return { ...state, conversationId: m.conversation_id, messages, phase: 'retrieving' };
        }
        case 'sources':
          return { ...patchLast(state, (m) => ({ ...m, sources: ev.data.sources })), sources: ev.data.sources,
            degraded: ev.data.degraded, phase: 'generating' };
        case 'delta':
          return { ...patchLast(state, (m) => ({ ...m, content: m.content + ev.data.text, status: 'streaming' })), phase: 'generating' };
        case 'model': // the primary model was busy and a fallback model is answering
          return patchLast(state, (m) => ({ ...m, model: ev.data.model }));
        case 'citations':
          return patchLast(state, (m) => ({
            ...m, citations: ev.data.citations, content: ev.data.answer ?? m.content,
            warnings: ev.data.unverified_paths.length && !m.warnings.includes('unverified_paths') ? [...m.warnings, 'unverified_paths'] : m.warnings,
          }));
        case 'done':
          return { ...patchLast(state, (m) => ({
            ...m, id: ev.data.message_id || m.id, status: 'complete', latencyMs: ev.data.latency_ms,
            warnings: Array.from(new Set([...m.warnings, ...ev.data.warnings])) })), phase: 'idle' };
        case 'error': {
          const error = { code: ev.data.code, message: ev.data.message };
          return { ...patchLast(state, (m) => ({ ...m, id: ev.data.message_id || m.id, status: 'error', error })), phase: 'idle' };
        }
      }
      return state;
    }

    case 'abort':
      return { ...patchLast(state, (m) => (m.status === 'pending' || m.status === 'streaming' ? { ...m, status: 'stopped' } : m)),
        phase: 'idle' };

    case 'failed': {
      // The request never produced an answer: remove the question and the empty placeholder from the log and carry
      // the question inside the failure, so "Retry" can re-send it without leaving a duplicate behind.
      const msgs = state.messages.slice();
      if (msgs.length && msgs[msgs.length - 1].role === 'assistant' && msgs[msgs.length - 1].status === 'pending') msgs.pop();
      let question: string | null = null;
      if (msgs.length && msgs[msgs.length - 1].role === 'user' && msgs[msgs.length - 1].id.startsWith('tmp-')) question = msgs.pop()!.content;
      return { ...state, messages: msgs, phase: 'idle',
        failure: { code: action.code, message: action.message, retryAfter: action.retryAfter ?? null, question } };
    }

    case 'dismiss-failure':
      return { ...state, failure: null };
  }
}

export const isBusy = (s: ChatState): boolean => s.phase !== 'idle';

export function canRegenerate(s: ChatState): boolean {
  const n = s.messages.length;
  return s.phase === 'idle' && n >= 2 && s.messages[n - 1].role === 'assistant' && s.messages[n - 2].role === 'user'
    && !s.messages[n - 1].id.startsWith('tmp-');
}

/** The question to re-send after a failed request. */
export function lastQuestion(s: ChatState): string | null {
  for (let i = s.messages.length - 1; i >= 0; i--) if (s.messages[i].role === 'user') return s.messages[i].content;
  return null;
}

export const WARNING_TEXT: Record<string, string> = {
  unverified_paths: 'This answer mentions a file path that does not exist in the repository. Check it before relying on it.',
  no_citations: 'This answer has no citations, so it may not be grounded in the code.',
  no_sources: 'Nothing relevant was found in the index for this question.',
  index_stale: 'The index may be out of date. Re-index to include the latest changes.',
};
