/** Shapes returned by the RepoMind API (see docs/API.md). */

export type RepoStatus = 'pending' | 'queued' | 'indexing' | 'ready' | 'stale' | 'failed' | 'cancelled';
export type JobStatus = 'queued' | 'running' | 'completed' | 'failed' | 'cancelled';
export type StepStatus = 'pending' | 'running' | 'done' | 'skipped' | 'failed';

export interface ApiErrorBody {
  error?: { code: string; message: string; details?: Record<string, unknown> };
  detail?: string;
}

export interface JobStep {
  key: string;
  label: string;
  status: StepStatus;
  detail: string;
  started_at?: string | null;
  finished_at?: string | null;
}

export interface Job {
  id: string;
  repository_id?: string;
  status: JobStatus;
  mode?: string;
  stage: 'index' | 'scan';
  force: boolean;
  progress: number;
  current_step: string | null;
  steps: JobStep[];
  stats: Record<string, any>;
  error: { code: string; message: string } | null;
  cancel_requested: boolean;
  commit_sha: string | null;
  is_active: boolean;
  created_at?: string;
  started_at?: string | null;
  finished_at?: string | null;
}

export interface JobSummary {
  id: string;
  status: JobStatus | null;
  progress: number;
  current_step: string | null;
}

export interface FilterSettings {
  ignored_dirs?: string[];
  ignored_globs?: string[];
  include_globs?: string[];
  max_file_size_kb?: number;
}

export interface ChunkSettings {
  max_chars?: number;
  min_chars?: number;
  overlap_lines?: number;
  max_chunks_per_file?: number;
  redact?: boolean;
}

export interface RepoSettings {
  filters: FilterSettings;
  chunking: ChunkSettings;
  ref?: string | null;
}

export interface Framework {
  name: string;
  category: string;
  evidence: string;
}

export interface Repository {
  id: string;
  owner: string;
  name: string;
  full_name: string;
  description: string | null;
  html_url: string | null;
  status: RepoStatus;
  default_branch: string | null;
  commit_sha: string | null;
  indexed_commit_sha: string | null;
  up_to_date: boolean;
  stars: number;
  size_kb: number;
  languages: Record<string, number>;
  frameworks: string[];
  file_count: number;
  chunk_count: number;
  symbol_count: number;
  last_indexed_at: string | null;
  created_at: string | null;
  updated_at: string | null;
  error: { code: string | null; message: string } | null;
  project_types: string[];
  job?: JobSummary;
  // detail only
  has_architecture?: boolean;
  has_preview?: boolean;
  settings?: RepoSettings;
  analysis?: {
    package_managers?: string[];
    build_systems?: string[];
    entry_points?: string[];
    roles?: Record<string, string[]>;
    config_files?: string[];
    deploy_files?: string[];
    ci_files?: string[];
    docs?: string[];
    source_file_count?: number;
    test_file_count?: number;
    total_lines?: number;
    scripts?: Record<string, string>;
    scan?: { total_files: number; included: number; skipped: Record<string, number>; dropped_over_limit: number };
  };
  dependencies?: Record<string, string[]>;
  framework_evidence?: Framework[];
}

export interface CreateRepositoryResponse {
  repository: Repository;
  job: Job | null;
  created: boolean;
  job_started: boolean;
  up_to_date: boolean;
  update_available: boolean;
}

export interface TreeNode {
  name: string;
  path: string;
  type: 'dir' | 'file';
  children?: TreeNode[];
  file_count?: number;
  language?: string | null;
  size?: number;
  lines?: number;
  role?: string | null;
  chunks?: number;
}

export interface FileHit {
  path: string;
  language: string | null;
  lines: number;
  size: number;
  role: string | null;
}

export type FilesResponse =
  | { tree: TreeNode; total_files: number; status: RepoStatus }
  | { query: string; results: FileHit[]; total_files: number };

export interface SymbolInfo {
  name: string;
  kind: string;
  qualified_name: string;
  parent: string | null;
  signature: string;
  start_line: number;
  end_line: number;
  doc: string;
  route?: { method: string; path: string };
}

export interface FileView {
  path: string;
  language: string | null;
  size_bytes: number;
  line_count: number;
  role: string | null;
  parser: string | null;
  secrets_redacted: number;
  content: string;
  start_line: number;
  end_line: number;
  truncated: boolean;
  total_lines: number;
  symbols: SymbolInfo[];
  imports: string[];
  imported_by: string[];
}

export interface ArchNode {
  id: string;
  label: string;
  role: string;
  kind: 'component' | 'external';
  layer: number;
  file_count: number;
  loc: number;
  languages: Record<string, number>;
  key_files: string[];
  files?: string[];
  evidence?: string;
}

export interface ArchEdge {
  from: string;
  to: string;
  weight: number;
  kind: string;
  inferred: boolean;
  evidence: Array<{ from_file?: string; to_file?: string; note?: string }>;
}

export interface AiAnalysis {
  summary: string;
  components: Array<{ name: string; role: string; description: string; files: string[]; evidence: string }>;
  flows: Array<{ name: string; steps: string[] }>;
  entry_points: string[];
  notes: string[];
  model?: string;
}

export interface Architecture {
  nodes: ArchNode[];
  edges: ArchEdge[];
  entry_points: string[];
  most_imported: Array<{ path: string; imported_by: number }>;
  stats: { components: number; files: number; cross_component_imports: number; internal_imports: number };
  layers: string[][];
  mermaid: string;
  ai?: AiAnalysis;
}

export interface ArchitectureResponse {
  ready: boolean;
  status: RepoStatus;
  architecture?: Architecture;
  repository: Repository;
}

export interface ArchNodeDetail {
  node: Omit<ArchNode, 'files'>;
  files: Array<{ path: string; language: string | null; lines: number }>;
  outgoing: ArchEdge[];
  incoming: ArchEdge[];
}

export interface SearchResponse {
  query: string;
  degraded: boolean;
  results: Array<{
    file: string; start_line: number; end_line: number; symbol: string | null; kind: string | null;
    language: string | null; score: number; via: string[]; preview: string;
  }>;
}

export interface PreviewResponse {
  preview: {
    filtering: {
      total_files: number; included: number; excluded: Record<string, number>;
      excluded_samples: Record<string, string[]>; ignored_dirs: string[]; ignored_dir_files?: Record<string, number>; languages: Record<string, number>;
      included_bytes: number; files: Array<{ path: string; size: number; language: string | null }>;
      truncated_list: boolean; dropped_over_limit: number;
    };
    chunking: {
      files_in_scope: number; files_sampled: number; chunks_in_sample: number; avg_chunk_chars: number;
      max_chunk_chars: number; estimated_total_chunks: number; estimated_embedding_tokens: number;
      examples: Array<{ file: string; symbol: string | null; kind: string | null; start_line: number; end_line: number; chars: number }>;
    };
  };
  settings: { filters: FilterSettings; chunking: ChunkSettings };
  frameworks: Framework[];
  languages: Record<string, number>;
}

export interface ServerConfig {
  llm: { provider: string; model: string; generative: boolean; configured: boolean };
  embeddings: { provider: string; model: string; dim: number; configured: boolean; semantic: boolean };
  limits: { max_repo_size_mb: number; max_file_size_kb: number; max_files: number; max_chunks: number; embed_batch_size: number };
  defaults: { filters: Required<FilterSettings>; chunking: Required<ChunkSettings> };
  features: { github_token: boolean; rate_limit: boolean };
  error?: string;
}

// ------------------------------------------------------------------ chat
export interface Citation {
  id: string;
  file: string;
  start_line: number;
  end_line: number;
  symbol: string | null;
  kind: string | null;
  preview: string;
}

export interface SourceRef {
  id: string;
  file: string;
  start_line: number;
  end_line: number;
  symbol: string | null;
  kind: string | null;
  flagged: boolean;
}

export type ChatEvent =
  | { event: 'meta'; data: { conversation_id: string; user_message_id: string; assistant_message_id: string; intent: string;
      model: string; provider: string; generative: boolean; warnings: string[] } }
  | { event: 'sources'; data: { count: number; degraded: boolean; sources: SourceRef[] } }
  | { event: 'delta'; data: { text: string } }
  | { event: 'model'; data: { model: string } }
  | { event: 'citations'; data: { citations: Citation[]; unknown_ids: string[]; unverified_paths: string[]; answer: string | null } }
  | { event: 'done'; data: { message_id: string; latency_ms: number; warnings: string[]; usage: { input_tokens: number; output_tokens: number } } }
  | { event: 'error'; data: { code: string; message: string; message_id?: string; partial: boolean } };

export interface ApiMessage {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  citations: Citation[];
  retrieval: unknown[];
  model: string | null;
  latency_ms: number | null;
  status: 'streaming' | 'complete' | 'stopped' | 'error';
  error: string | null;
  created_at: string;
}

export interface ConversationSummary {
  id: string;
  title: string | null;
  created_at: string;
  updated_at: string;
  message_count: number;
}

export interface ChatRequest {
  message: string;
  conversation_id?: string | null;
  file?: string | null;
  selection?: { text: string; file?: string; start_line?: number; end_line?: number } | null;
  regenerate_message_id?: string | null;
}
