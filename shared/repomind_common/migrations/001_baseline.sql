-- 001 baseline: the original RepoMind schema, made idempotent so it can both create a fresh
-- database and adopt one that was initialised by the legacy db/init.sql.
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

-- Repositories tracked by the GitHub App
CREATE TABLE IF NOT EXISTS repositories (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    github_id BIGINT UNIQUE,
    owner VARCHAR(255) NOT NULL,
    name VARCHAR(255) NOT NULL,
    full_name VARCHAR(512) NOT NULL UNIQUE,
    default_branch VARCHAR(255) DEFAULT 'main',
    clone_url TEXT,
    index_status VARCHAR(50) DEFAULT 'pending',
    last_indexed_at TIMESTAMPTZ,
    symbol_count INT DEFAULT 0,
    file_count INT DEFAULT 0,
    metadata JSONB DEFAULT '{}',
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_repos_full_name ON repositories(full_name);
CREATE INDEX IF NOT EXISTS idx_repos_index_status ON repositories(index_status);

-- Idempotent webhook event log (replay-safe)
CREATE TABLE IF NOT EXISTS webhook_events (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    delivery_id VARCHAR(255) UNIQUE NOT NULL,
    event_type VARCHAR(100) NOT NULL,
    action VARCHAR(100),
    repository_id UUID REFERENCES repositories(id) ON DELETE SET NULL,
    payload JSONB NOT NULL,
    processed BOOLEAN DEFAULT FALSE,
    processed_at TIMESTAMPTZ,
    error_message TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_webhook_events_type ON webhook_events(event_type);
CREATE INDEX IF NOT EXISTS idx_webhook_events_processed ON webhook_events(processed);

-- Source files indexed per repository
CREATE TABLE IF NOT EXISTS source_files (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    repository_id UUID NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
    path TEXT NOT NULL,
    language VARCHAR(50),
    content_hash VARCHAR(64),
    line_count INT DEFAULT 0,
    chunk_count INT DEFAULT 0,
    last_commit_sha VARCHAR(40),
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE(repository_id, path)
);

CREATE INDEX IF NOT EXISTS idx_source_files_repo ON source_files(repository_id);

-- AST-extracted symbols (functions, classes, interfaces, etc.)
CREATE TABLE IF NOT EXISTS symbols (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    repository_id UUID NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
    file_id UUID NOT NULL REFERENCES source_files(id) ON DELETE CASCADE,
    name VARCHAR(512) NOT NULL,
    kind VARCHAR(50) NOT NULL,
    signature TEXT,
    start_line INT,
    end_line INT,
    parent_symbol_id UUID REFERENCES symbols(id) ON DELETE SET NULL,
    metadata JSONB DEFAULT '{}',
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_symbols_repo ON symbols(repository_id);
CREATE INDEX IF NOT EXISTS idx_symbols_name ON symbols(name);
CREATE INDEX IF NOT EXISTS idx_symbols_kind ON symbols(kind);
CREATE INDEX IF NOT EXISTS idx_symbols_file ON symbols(file_id);

-- Dependency graph edges between symbols/files
CREATE TABLE IF NOT EXISTS dependencies (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    repository_id UUID NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
    source_symbol_id UUID REFERENCES symbols(id) ON DELETE CASCADE,
    target_symbol_id UUID REFERENCES symbols(id) ON DELETE SET NULL,
    source_file_id UUID REFERENCES source_files(id) ON DELETE CASCADE,
    target_file_id UUID REFERENCES source_files(id) ON DELETE SET NULL,
    dependency_type VARCHAR(50) NOT NULL,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_deps_repo ON dependencies(repository_id);
CREATE INDEX IF NOT EXISTS idx_deps_source ON dependencies(source_symbol_id);
CREATE INDEX IF NOT EXISTS idx_deps_target ON dependencies(target_symbol_id);

-- Vector embeddings for semantic search (1536 dims for OpenAI, configurable)
CREATE TABLE IF NOT EXISTS embeddings (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    repository_id UUID NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
    file_id UUID REFERENCES source_files(id) ON DELETE CASCADE,
    symbol_id UUID REFERENCES symbols(id) ON DELETE CASCADE,
    chunk_index INT DEFAULT 0,
    content TEXT NOT NULL,
    embedding vector(384),
    metadata JSONB DEFAULT '{}',
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_embeddings_repo ON embeddings(repository_id);
CREATE INDEX IF NOT EXISTS idx_embeddings_vector ON embeddings USING ivfflat (embedding vector_cosine_ops) WITH (lists = 100);

-- Architecture Q&A sessions
CREATE TABLE IF NOT EXISTS architecture_queries (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    repository_id UUID NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
    question TEXT NOT NULL,
    answer TEXT,
    citations JSONB DEFAULT '[]',
    retrieval_path JSONB DEFAULT '[]',
    model_used VARCHAR(100),
    latency_ms INT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_arch_queries_repo ON architecture_queries(repository_id);

-- Pull request reviews
CREATE TABLE IF NOT EXISTS pull_request_reviews (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    repository_id UUID NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
    pr_number INT NOT NULL,
    pr_title TEXT,
    pr_url TEXT,
    head_sha VARCHAR(40),
    base_sha VARCHAR(40),
    status VARCHAR(50) DEFAULT 'pending',
    summary TEXT,
    findings JSONB DEFAULT '[]',
    security_findings JSONB DEFAULT '[]',
    test_gaps JSONB DEFAULT '[]',
    breaking_changes JSONB DEFAULT '[]',
    deterministic_signals JSONB DEFAULT '{}',
    model_used VARCHAR(100),
    latency_ms INT,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE(repository_id, pr_number, head_sha)
);

CREATE INDEX IF NOT EXISTS idx_pr_reviews_repo ON pull_request_reviews(repository_id);
CREATE INDEX IF NOT EXISTS idx_pr_reviews_status ON pull_request_reviews(status);

-- Generated documentation (ADRs, onboarding, changelogs)
CREATE TABLE IF NOT EXISTS generated_docs (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    repository_id UUID NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
    doc_type VARCHAR(50) NOT NULL,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    version INT DEFAULT 1,
    status VARCHAR(50) DEFAULT 'draft',
    approved_by VARCHAR(255),
    approved_at TIMESTAMPTZ,
    trigger_event_id UUID REFERENCES webhook_events(id) ON DELETE SET NULL,
    metadata JSONB DEFAULT '{}',
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_generated_docs_repo ON generated_docs(repository_id);
CREATE INDEX IF NOT EXISTS idx_generated_docs_type ON generated_docs(doc_type);

-- Job queue audit trail
CREATE TABLE IF NOT EXISTS job_runs (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    job_type VARCHAR(50) NOT NULL,
    job_id VARCHAR(255) NOT NULL,
    repository_id UUID REFERENCES repositories(id) ON DELETE SET NULL,
    status VARCHAR(50) DEFAULT 'queued',
    payload JSONB DEFAULT '{}',
    result JSONB,
    error_message TEXT,
    started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_job_runs_type_status ON job_runs(job_type, status);
