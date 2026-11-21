import type {
  ApiErrorBody, ApiMessage, ArchNodeDetail, ArchitectureResponse, ChatEvent, ChatRequest, ConversationSummary,
  CreateRepositoryResponse, FileView, FilesResponse, Job, PreviewResponse, Repository, SearchResponse, ServerConfig,
} from './types';
import { readSse } from './sse';

// Empty string = same origin (the deployed site proxies /api/* to the backend; see next.config.js).
export const API_URL = (process.env.NEXT_PUBLIC_API_URL ?? 'http://localhost:8000').replace(/\/+$/, '');

/** Error with the API's stable machine code and a user-facing message. */
export class ApiError extends Error {
  status: number;
  code: string;
  details: Record<string, unknown>;
  constructor(status: number, code: string, message: string, details: Record<string, unknown> = {}) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.details = details;
  }
  get retryAfter(): number | null {
    const v = this.details?.retry_after;
    return typeof v === 'number' ? v : null;
  }
}

type FetchLike = (input: string, init?: RequestInit) => Promise<Response>;
let fetchImpl: FetchLike = (input, init) => fetch(input, init);
/** Test hook. */
export function setFetch(f: FetchLike | null): void {
  fetchImpl = f ?? ((input, init) => fetch(input, init));
}

async function toApiError(res: Response): Promise<ApiError> {
  let body: ApiErrorBody | null = null;
  try {
    body = (await res.json()) as ApiErrorBody;
  } catch {
    /* non-JSON error body */
  }
  if (res.status === 401 && typeof window !== 'undefined') window.dispatchEvent(new Event('repomind:unauthorized'));
  if (body?.error) return new ApiError(res.status, body.error.code, body.error.message, body.error.details ?? {});
  const detail = typeof body?.detail === 'string' ? body.detail : '';
  if (res.status === 422 && body && Array.isArray((body as any).detail)) {
    return new ApiError(422, 'validation_failed', 'Some of the input is not valid.');
  }
  return new ApiError(res.status, 'http_error', detail || `The server responded with an error (${res.status}).`);
}

const NETWORK_ERROR = () =>
  new ApiError(0, 'network_error', 'Cannot reach the RepoMind API. Check that the backend is running and try again.');

type Query = Record<string, string | number | boolean | undefined | null>;

function url(path: string, query?: Query): string {
  const q = query
    ? Object.entries(query).filter(([, v]) => v !== undefined && v !== null && v !== '')
        .map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(String(v))}`).join('&')
    : '';
  return `${API_URL}${path}${q ? `?${q}` : ''}`;
}

export async function request<T>(
  path: string,
  opts: { method?: string; body?: unknown; query?: Query; signal?: AbortSignal } = {},
): Promise<T> {
  let res: Response;
  try {
    res = await fetchImpl(url(path, opts.query), {
      method: opts.method ?? 'GET',
      headers: opts.body !== undefined ? { 'Content-Type': 'application/json' } : undefined,
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
      cache: 'no-store',
      credentials: 'include', // send the sign-in cookie to the API (a different port = different origin)
      signal: opts.signal,
    });
  } catch (e) {
    if ((e as Error)?.name === 'AbortError') throw e;
    throw NETWORK_ERROR();
  }
  if (!res.ok) throw await toApiError(res);
  return (await res.json()) as T;
}

/** Path segments are encoded individually so "/" in file paths survives. */
export const encodePath = (p: string): string => p.split('/').map(encodeURIComponent).join('/');
const R = '/api/repositories';

export interface AuthUser { id: string; email: string; name: string | null; picture: string | null }
export interface AuthSession { enabled: boolean; client_id: string | null; user: AuthUser | null }

export const authApi = {
  session: () => request<AuthSession>('/api/auth/session'),
  google: (credential: string) => request<{ user: AuthUser }>('/api/auth/google', { method: 'POST', body: { credential } }),
  logout: () => request<{ ok: boolean }>('/api/auth/logout', { method: 'POST' }),
  me: () => request<AccountInfo>('/api/auth/me'),
};
export interface AccountInfo {
  user: AuthUser | null; member_since: string | null; last_login: string | null;
  stats: { repositories: number; conversations: number; questions: number; reviews: number };
}

export const api = {
  config: (signal?: AbortSignal) => request<ServerConfig>('/api/config', { signal }),

  createRepository: (url: string, mode: 'auto' | 'manual' = 'auto', settings?: unknown) =>
    request<CreateRepositoryResponse>(R, { method: 'POST', body: { url, mode, settings } }),
  listRepositories: (signal?: AbortSignal) => request<{ repositories: Repository[] }>(R, { signal }),
  getRepository: (id: string, signal?: AbortSignal) => request<{ repository: Repository }>(`${R}/${id}`, { signal }),
  deleteRepository: (id: string) => request<{ ok: boolean }>(`${R}/${id}`, { method: 'DELETE' }),

  startIndex: (id: string, opts: { force?: boolean; settings?: unknown } = {}) =>
    request<{ job: Job; already_running: boolean }>(`${R}/${id}/index`, { method: 'POST', body: opts }),
  indexStatus: (id: string, signal?: AbortSignal) =>
    request<{ repository: Repository; job: Job | null }>(`${R}/${id}/index/status`, { signal }),
  cancelIndex: (id: string) => request<{ job: Job }>(`${R}/${id}/index/cancel`, { method: 'POST' }),
  scan: (id: string, settings?: unknown) =>
    request<{ job: Job; already_running: boolean }>(`${R}/${id}/scan`, { method: 'POST', body: { settings } }),
  preview: (id: string) => request<PreviewResponse>(`${R}/${id}/preview`),

  files: (id: string, signal?: AbortSignal) => request<FilesResponse>(`${R}/${id}/files`, { signal }),
  searchFiles: (id: string, q: string, signal?: AbortSignal) =>
    request<FilesResponse>(`${R}/${id}/files`, { query: { q }, signal }),
  file: (id: string, path: string, range?: { start?: number; end?: number }, signal?: AbortSignal) =>
    request<FileView>(`${R}/${id}/files/${encodePath(path)}`, { query: range, signal }),
  architecture: (id: string, signal?: AbortSignal) => request<ArchitectureResponse>(`${R}/${id}/architecture`, { signal }),
  architectureNode: (id: string, node: string) =>
    request<ArchNodeDetail>(`${R}/${id}/architecture/nodes/${encodeURIComponent(node)}`),
  search: (id: string, query: string, k = 10) =>
    request<SearchResponse>(`${R}/${id}/search`, { method: 'POST', body: { query, k } }),

  conversations: (id: string) => request<{ conversations: ConversationSummary[] }>(`${R}/${id}/conversations`),
  conversation: (id: string, cid: string) =>
    request<{ conversation: ConversationSummary; messages: ApiMessage[] }>(`${R}/${id}/conversations/${cid}`),
  deleteConversation: (id: string, cid: string) => request<{ ok: boolean }>(`${R}/${id}/conversations/${cid}`, { method: 'DELETE' }),
  renameConversation: (id: string, cid: string, title: string) =>
    request<{ ok: boolean; title: string }>(`${R}/${id}/conversations/${cid}`, { method: 'PATCH', body: { title } }),
};

/**
 * Ask a question and stream the answer. Resolves when the stream ends. Aborting `signal` stops generation on the
 * server (the partial answer is saved as "stopped"). HTTP-level problems (validation, not ready, rate limit) are
 * thrown as ApiError before any event is emitted.
 */
export async function streamChat(
  repoId: string, body: ChatRequest, onEvent: (e: ChatEvent) => void, signal?: AbortSignal,
): Promise<void> {
  let res: Response;
  try {
    res = await fetchImpl(url(`${R}/${repoId}/chat`), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
      body: JSON.stringify({ ...body, stream: true }),
      cache: 'no-store',
      credentials: 'include', // send the sign-in cookie to the API (a different port = different origin)
      signal,
    });
  } catch (e) {
    if ((e as Error)?.name === 'AbortError') throw e;
    throw NETWORK_ERROR();
  }
  if (!res.ok) throw await toApiError(res);
  if (!res.body) throw new ApiError(0, 'no_stream', 'The server did not return a streaming response.');
  await readSse(res.body, (ev) => onEvent({ event: ev.event, data: ev.data } as ChatEvent), signal);
}

// ---- code reviews of commits and pull requests
export type Severity = 'critical' | 'high' | 'medium' | 'low' | 'info';
export interface Finding { severity: Severity; category?: string; file?: string; line?: number | null; message: string; suggestion?: string; source?: 'static' | 'ai' }
export interface ReviewSummary {
  id: string; repository_id: string; kind: 'commit' | 'pr'; pr_number: number; pr_title: string | null; pr_url: string | null;
  head_sha: string | null; status: 'completed' | 'partial' | 'processing' | string; summary: string | null; risk: 'low' | 'medium' | 'high' | null;
  findings_count: number; security_count: number; files_count: number; model_used: string | null; created_at: string; updated_at: string | null;
}
export interface ReviewDetail extends ReviewSummary {
  findings: Finding[]; security_findings: Finding[]; test_gaps: Array<{ file: string; reason: string }>;
  breaking_changes: Array<{ description: string }>; latency_ms: number | null;
  signals: { files?: Array<{ path: string; status: string; added: number; removed: number }>; error?: string | null; truncated?: boolean; dropped_findings?: number };
}
export interface CommitInfo { sha: string; title: string; author: string | null; date: string | null; url: string | null }
export interface PullInfo { number: number; title: string; state: string; author: string | null; date: string | null; url: string | null; head_sha: string | null }

export const reviewsApi = {
  list: (repoId?: string) => request<ReviewSummary[]>('/api/reviews', { query: { repo_id: repoId } }),
  changes: (repoId: string) => request<{ commits: CommitInfo[]; pulls: PullInfo[] }>('/api/reviews/changes', { query: { repo_id: repoId } }),
  create: (repoId: string, kind: 'commit' | 'pr', ref: string) =>
    request<ReviewDetail>('/api/reviews', { method: 'POST', body: { repository_id: repoId, kind, ref } }),
  get: (id: string) => request<ReviewDetail>(`/api/reviews/${id}`),
  remove: (id: string) => request<{ ok: boolean }>(`/api/reviews/${id}`, { method: 'DELETE' }),
};
