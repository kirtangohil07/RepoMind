'use client';
import { useCallback, useEffect, useMemo, useReducer, useRef, useState, type KeyboardEvent } from 'react';
import { api, ApiError, streamChat } from '@/lib/api';
import { canRegenerate, chatReducer, initialChatState, isBusy } from '@/lib/chat-state';
import { describeError } from '@/lib/format';
import { isTypingTarget, useLocalStorage } from '@/lib/hooks';
import type { ChatEvent, ConversationSummary, Repository, SourceRef } from '@/lib/types';
import ChatHistory from './ChatHistory';
import ChatMessage from './ChatMessage';
import { MarkdownEnvProvider } from './Markdown';
import { Icon, useToast } from './ui';

export interface Selection { text: string; file: string; start_line: number; end_line: number }
export interface AskRequest { id: number; file?: string; selection?: Selection }
const MAX = 4000;

function suggestions(repo: Repository): string[] {
  const base = ['Explain this repository to me like I’m a new developer', 'Explain the architecture of this project', 'How does authentication work?',
    'What dependencies does this project use?', 'Where are environment variables used?'];
  const roles = Object.keys(repo.analysis?.roles ?? {});
  if (roles.includes('frontend') && (roles.includes('api') || roles.includes('services'))) base.push('How does the frontend communicate with the backend?');
  if (roles.includes('data') || repo.frameworks.some((f) => /sql|prisma|mongo|django|sequelize/i.test(f))) base.push('Where is the database connection initialized?');
  return base.slice(0, 6);
}

export default function Chat({ repo, knownFiles, onOpenFile, onSources, ask, onAskConsumed }: {
  repo: Repository; knownFiles: ReadonlySet<string> | null;
  onOpenFile: (path: string, start?: number, end?: number) => void;
  onSources: (sources: SourceRef[], degraded: boolean) => void;
  ask: AskRequest | null; onAskConsumed: () => void;
}) {
  const toast = useToast();
  const [state, dispatch] = useReducer(chatReducer, initialChatState);
  const stateRef = useRef(state);
  stateRef.current = state;
  const abortRef = useRef<AbortController | null>(null);
  const [input, setInput] = useState('');
  const [ctx, setCtx] = useState<{ file?: string; selection?: Selection } | null>(null);
  const [convs, setConvs] = useState<ConversationSummary[]>([]);
  const [historyOpen, setHistoryOpen] = useLocalStorage<boolean>('repomind:history-open', true);
  const logRef = useRef<HTMLDivElement>(null);
  const taRef = useRef<HTMLTextAreaElement>(null);
  const stick = useRef(true);
  const [showJump, setShowJump] = useState(false);
  const storageKey = `repomind:conv:${repo.id}`;
  const busy = isBusy(state);
  const citations = useMemo(() => state.messages.flatMap((m) => m.citations), [state.messages]);
  const env = useMemo(() => ({ citations, knownFiles, onOpenFile }), [citations, knownFiles, onOpenFile]);

  const refreshConvs = useCallback(() => {
    api.conversations(repo.id).then((r) => setConvs(r.conversations)).catch(() => undefined);
  }, [repo.id]);

  // ---- restore the last conversation of this repository
  useEffect(() => {
    abortRef.current?.abort();
    dispatch({ type: 'reset' });
    refreshConvs();
    let saved: string | null = null;
    try { saved = localStorage.getItem(storageKey); } catch { /* storage unavailable */ }
    if (!saved) return;
    api.conversation(repo.id, saved).then((r) => dispatch({ type: 'load', conversationId: r.conversation.id, messages: r.messages }))
      .catch(() => { try { localStorage.removeItem(storageKey); } catch { /* ignore */ } });
    return () => abortRef.current?.abort();
  }, [repo.id, storageKey, refreshConvs]);

  useEffect(() => { onSources(state.sources, state.degraded); }, [state.sources, state.degraded, onSources]);

  // On a narrow pane (phone, or a squeezed chat column) start with the history closed so it does not cover the chat.
  useEffect(() => {
    const id = window.setTimeout(() => { if (narrow()) setHistoryOpen(false); }, 0);
    return () => window.clearTimeout(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // ---- "Ask AI about this file / selection" from the viewer
  useEffect(() => {
    if (!ask) return;
    setCtx({ file: ask.file, selection: ask.selection });
    setInput((cur) => cur.trim() ? cur : ask.selection ? 'Explain this code. Are there any bugs or edge cases?' : `Explain what ${ask.file} does and how it fits into the project.`);
    taRef.current?.focus();
    onAskConsumed();
  }, [ask, onAskConsumed]);

  // ---- auto-scroll (only while the reader is at the bottom)
  useEffect(() => {
    const el = logRef.current;
    if (!el) return;
    if (stick.current) { el.scrollTo({ top: el.scrollHeight, behavior: 'instant' }); setShowJump(false); }
    else if (busy) setShowJump(true);
  }, [state.messages, state.phase, busy]);

  const onScroll = () => {
    const el = logRef.current!;
    stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
    if (stick.current) setShowJump(false);
  };
  const jump = () => { stick.current = true; logRef.current?.scrollTo({ top: logRef.current.scrollHeight, behavior: 'smooth' }); setShowJump(false); };

  // ---- textarea auto-grow
  useEffect(() => {
    const t = taRef.current;
    if (!t) return;
    t.style.height = 'auto';
    t.style.height = Math.min(t.scrollHeight, 220) + 'px';
  }, [input]);

  const stop = useCallback(() => { abortRef.current?.abort(); }, []);

  // ---- global shortcuts: "/" focuses the composer, Esc stops generation
  useEffect(() => {
    const onKey = (e: globalThis.KeyboardEvent) => {
      if (e.key === '/' && !e.ctrlKey && !e.metaKey && !isTypingTarget(e.target) && !document.querySelector('[role="dialog"]')) { e.preventDefault(); taRef.current?.focus(); }
      if (e.key === 'Escape' && isBusy(stateRef.current) && !document.querySelector('[role="dialog"]')) stop();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [stop]);

  async function run(question: string, selection: Selection | undefined, file: string | undefined, regenerateId: string | null) {
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    let terminal = false;
    const isNew = !stateRef.current.conversationId;
    const onEvent = (event: ChatEvent) => {
      if (event.event === 'done' || event.event === 'error') terminal = true;
      dispatch({ type: 'event', event });
      if (event.event === 'meta' && isNew) refreshConvs(); // show a brand-new chat in the history right away
    };
    try {
      await streamChat(repo.id, { message: question, conversation_id: stateRef.current.conversationId, file: file ?? null,
        selection: selection ?? null, regenerate_message_id: regenerateId }, onEvent, ctrl.signal);
      if (ctrl.signal.aborted) dispatch({ type: 'abort' });
      else if (!terminal) dispatch({ type: 'event', event: { event: 'error', data: { code: 'connection_lost', message: 'The connection was lost before the answer finished.', partial: true } } });
    } catch (e) {
      if ((e as Error)?.name === 'AbortError') dispatch({ type: 'abort' });
      else if (e instanceof ApiError) dispatch({ type: 'failed', code: e.code, message: e.message, retryAfter: e.retryAfter });
      else dispatch({ type: 'failed', code: 'error', message: 'Something went wrong while contacting the server.' });
    } finally {
      abortRef.current = null;
      const id = stateRef.current.conversationId;
      if (id) { try { localStorage.setItem(storageKey, id); } catch { /* ignore */ } }
      refreshConvs();
    }
  }

  function send(text?: string) {
    const q = (text ?? input).trim();
    if (!q || busy) return;
    if (q.length > MAX) { toast.push('bad', `Questions are limited to ${MAX} characters.`); return; }
    const c = ctx;
    setInput('');
    setCtx(null);
    stick.current = true;
    dispatch({ type: 'send', question: q });
    void run(q, c?.selection, c?.file, null);
  }

  function regenerate() {
    const s = stateRef.current;
    if (!canRegenerate(s)) return;
    const last = s.messages[s.messages.length - 1];
    stick.current = true;
    dispatch({ type: 'regenerate' });
    void run('', undefined, undefined, last.id);
  }

  function retryFailed() {
    const q = stateRef.current.failure?.question;
    dispatch({ type: 'dismiss-failure' });
    if (q) send(q);
  }

  function newChat() {
    abortRef.current?.abort();
    dispatch({ type: 'reset' });
    try { localStorage.removeItem(storageKey); } catch { /* ignore */ }
    taRef.current?.focus();
  }

  async function openConversation(id: string) {
    if (!id) return newChat();
    abortRef.current?.abort();
    try {
      const r = await api.conversation(repo.id, id);
      dispatch({ type: 'load', conversationId: r.conversation.id, messages: r.messages });
      try { localStorage.setItem(storageKey, id); } catch { /* ignore */ }
    } catch (e) { toast.push('bad', (e as ApiError).message); refreshConvs(); }
  }

  async function removeConversation(id: string) {
    try {
      await api.deleteConversation(repo.id, id);
      if (id === stateRef.current.conversationId) newChat();
      setConvs((cs) => cs.filter((c) => c.id !== id));
      toast.push('ok', 'Conversation deleted.');
    } catch (e) { toast.push('bad', (e as ApiError).message); refreshConvs(); }
  }

  async function renameConversation(id: string, title: string) {
    try {
      const r = await api.renameConversation(repo.id, id, title);
      setConvs((cs) => cs.map((c) => (c.id === id ? { ...c, title: r.title } : c)));
    } catch (e) { toast.push('bad', (e as ApiError).message); }
  }

  // Below 720px the history panel overlays the chat instead of sitting beside it (see .chat-shell in features.css).
  const narrow = () => ((logRef.current?.closest('.chat-shell') as HTMLElement | null)?.clientWidth ?? 9999) < 720;
  const openFromHistory = (id: string) => { if (id !== state.conversationId) void openConversation(id); if (narrow()) setHistoryOpen(false); };
  const activeTitle = convs.find((c) => c.id === state.conversationId)?.title;

  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); send(); }
  };

  const failure = state.failure ? describeError(state.failure.code, state.failure.message) : null;
  const last = state.messages[state.messages.length - 1];
  const announce = busy ? 'Generating answer' : last?.role === 'assistant' && last.status === 'complete' ? 'Answer ready' : '';

  return (
    <MarkdownEnvProvider value={env}>
     <div className={`chat-shell${historyOpen ? ' with-history' : ''}`}>
      {historyOpen ? (
        <>
          <div className="history-backdrop" onClick={() => setHistoryOpen(false)} aria-hidden="true" />
          <ChatHistory conversations={convs} activeId={state.conversationId} busy={busy} onOpen={openFromHistory}
            onNew={() => { newChat(); if (narrow()) setHistoryOpen(false); }} onRename={renameConversation}
            onDelete={removeConversation} onClose={() => setHistoryOpen(false)} />
        </>
      ) : null}
      <div className="chat-main">
      <div className="chat-head">
        <button type="button" className={`btn btn-ghost btn-sm btn-icon${historyOpen ? ' is-on' : ''}`} onClick={() => setHistoryOpen(!historyOpen)}
          aria-label={historyOpen ? 'Hide chat history' : 'Show chat history'} aria-expanded={historyOpen} title="Chat history"><Icon name="history" /></button>
        <span className="chat-title" key={state.conversationId ?? 'new'}>{state.conversationId ? (activeTitle || 'Untitled chat') : 'New chat'}</span>
        <span className="spacer" />
        <button type="button" className="btn btn-sm" onClick={newChat}><Icon name="plus" />New chat</button>
      </div>

      <div className="chat-log" ref={logRef} onScroll={onScroll} role="log" aria-label="Conversation" aria-live="off" aria-busy={busy}>
        <div className="chat-inner">
          {state.messages.length === 0 ? (
            <div className="empty-chat">
              <div className="brand-mark" style={{ margin: '0 auto 14px', width: 44, height: 44, borderRadius: 13 }}><Icon name="logo" size={24} /></div>
              <h2>Ask anything about {repo.name}</h2>
              <p className="help" style={{ maxWidth: 520, margin: '0 auto' }}>Answers come from the actual code, with references to the files and lines they are based on. If something can’t be found in the repository, RepoMind will say so.</p>
              <div className="suggest">
                {suggestions(repo).map((s) => <button key={s} type="button" onClick={() => send(s)}><Icon name="sparkles" /> {s}</button>)}
              </div>
            </div>
          ) : state.messages.map((m, i) => (
            <ChatMessage key={m.id} msg={m} last={i === state.messages.length - 1} canRegenerate={canRegenerate(state)} onRegenerate={regenerate} onOpenFile={onOpenFile} />
          ))}
          {failure ? (
            <div className="banner banner-bad" role="alert"><Icon name="alert" />
              <div style={{ flex: 1 }}><strong>{failure.title}</strong>
                {state.failure?.question ? <div className="help" style={{ color: 'inherit' }}>Your question: “{state.failure.question.slice(0, 120)}”</div> : null}
                <div className="help" style={{ color: 'inherit', opacity: .85 }}>{failure.hint ?? state.failure?.message}{state.failure?.retryAfter ? ` Try again in ${state.failure.retryAfter}s.` : ''}</div></div>
              {state.failure?.question ? <button type="button" className="btn btn-sm" onClick={retryFailed}><Icon name="refresh" />Retry</button> : null}
              <button type="button" className="btn btn-ghost btn-sm btn-icon" onClick={() => dispatch({ type: 'dismiss-failure' })} aria-label="Dismiss"><Icon name="x" /></button>
            </div>
          ) : null}
          {showJump ? <button type="button" className="btn btn-sm jump" onClick={jump}><Icon name="arrowDown" />Jump to latest</button> : null}
        </div>
      </div>
      <div className="sr-only" role="status" aria-live="polite">{announce}</div>

      <div className="composer">
        <div className="composer-box">
          {ctx ? (
            <div className="ctx-chip">
              <Icon name="file" />
              <code title={ctx.file}>{ctx.selection ? `${ctx.selection.file}:${ctx.selection.start_line}-${ctx.selection.end_line}` : ctx.file}</code>
              <button type="button" className="btn btn-ghost btn-sm btn-icon" style={{ padding: 3 }} onClick={() => setCtx(null)} aria-label="Remove attached context"><Icon name="x" /></button>
            </div>
          ) : null}
          <div className="composer-row">
            <label className="sr-only" htmlFor="composer">Ask a question about this repository</label>
            <textarea id="composer" ref={taRef} rows={1} value={input} placeholder="Ask about this repository…  (press / to focus)" onChange={(e) => setInput(e.target.value)}
              onKeyDown={onKeyDown} maxLength={MAX + 200} aria-describedby="composer-hint" />
            {busy ? (
              <button type="button" className="btn btn-danger" onClick={stop} aria-label="Stop generating"><Icon name="stop" />Stop</button>
            ) : (
              <button type="button" className="btn btn-primary" onClick={() => send()} disabled={!input.trim()} aria-label="Send message"><Icon name="send" />Send</button>
            )}
          </div>
        </div>
        <p className="hint" id="composer-hint">
          <kbd>Enter</kbd> to send · <kbd>Shift</kbd>+<kbd>Enter</kbd> for a new line {input.length > MAX - 500 ? <span className={input.length > MAX ? 'error-text' : ''}>· {input.length}/{MAX}</span> : null}
        </p>
      </div>
      </div>
     </div>
    </MarkdownEnvProvider>
  );
}
