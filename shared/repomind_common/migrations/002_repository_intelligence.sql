-- 002 repository intelligence: repository metadata, file content, symbol-aware code chunks with
-- hybrid (vector + keyword) search, background index jobs and chat persistence.
-- {{EMBEDDING_DIM}} is substituted by the migration runner from EMBEDDING_DIM.

-- ---------------------------------------------------------------- repositories
ALTER TABLE repositories ADD COLUMN IF NOT EXISTS github_url TEXT;
ALTER TABLE repositories ADD COLUMN IF NOT EXISTS html_url TEXT;
ALTER TABLE repositories ADD COLUMN IF NOT EXISTS description TEXT;
ALTER TABLE repositories ADD COLUMN IF NOT EXISTS commit_sha VARCHAR(40);          -- latest known remote commit
ALTER TABLE repositories ADD COLUMN IF NOT EXISTS indexed_commit_sha VARCHAR(40);  -- commit the current index was built from
ALTER TABLE repositories ADD COLUMN IF NOT EXISTS stars INT DEFAULT 0;
ALTER TABLE repositories ADD COLUMN IF NOT EXISTS size_kb INT DEFAULT 0;
ALTER TABLE repositories ADD COLUMN IF NOT EXISTS languages JSONB DEFAULT '{}';
ALTER TABLE repositories ADD COLUMN IF NOT EXISTS frameworks JSONB DEFAULT '[]';
ALTER TABLE repositories ADD COLUMN IF NOT EXISTS analysis JSONB DEFAULT '{}';
ALTER TABLE repositories ADD COLUMN IF NOT EXISTS architecture JSONB DEFAULT '{}';
ALTER TABLE repositories ADD COLUMN IF NOT EXISTS settings JSONB DEFAULT '{}';     -- manual-mode filter/chunk/embedding settings
ALTER TABLE repositories ADD COLUMN IF NOT EXISTS chunk_count INT DEFAULT 0;
ALTER TABLE repositories ADD COLUMN IF NOT EXISTS error_message TEXT;
ALTER TABLE repositories ADD COLUMN IF NOT EXISTS error_code VARCHAR(50);
-- Canonical statuses: pending | queued | indexing | ready | failed | cancelled | stale
UPDATE repositories SET index_status = 'ready' WHERE index_status = 'indexed';

-- ---------------------------------------------------------------- files
ALTER TABLE source_files ADD COLUMN IF NOT EXISTS size_bytes BIGINT DEFAULT 0;
ALTER TABLE source_files ADD COLUMN IF NOT EXISTS content TEXT;                    -- redacted text, shown in the explorer
ALTER TABLE source_files ADD COLUMN IF NOT EXISTS is_source BOOLEAN DEFAULT TRUE;
ALTER TABLE source_files ADD COLUMN IF NOT EXISTS parser VARCHAR(20);
ALTER TABLE source_files ADD COLUMN IF NOT EXISTS secret_count INT DEFAULT 0;
ALTER TABLE source_files ADD COLUMN IF NOT EXISTS imports JSONB DEFAULT '[]';      -- resolved repo-internal imports (architecture graph)
ALTER TABLE source_files ADD COLUMN IF NOT EXISTS role VARCHAR(30);                -- frontend | api | services | data | ...

-- ---------------------------------------------------------------- symbols / dependencies
ALTER TABLE symbols ADD COLUMN IF NOT EXISTS qualified_name TEXT;
ALTER TABLE symbols ADD COLUMN IF NOT EXISTS doc TEXT;
CREATE INDEX IF NOT EXISTS idx_symbols_qname ON symbols(repository_id, qualified_name);
ALTER TABLE dependencies ADD COLUMN IF NOT EXISTS target_name TEXT;
ALTER TABLE dependencies ADD COLUMN IF NOT EXISTS line INT;
ALTER TABLE dependencies ADD COLUMN IF NOT EXISTS internal BOOLEAN DEFAULT FALSE;

-- ---------------------------------------------------------------- code chunks (RAG)
CREATE TABLE IF NOT EXISTS code_chunks (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    repository_id UUID NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
    file_id UUID REFERENCES source_files(id) ON DELETE CASCADE,
    file_path TEXT NOT NULL,
    language VARCHAR(50),
    chunk_index INT NOT NULL DEFAULT 0,
    content TEXT NOT NULL,
    content_hash VARCHAR(64) NOT NULL,
    symbol TEXT,
    symbol_kind VARCHAR(50),
    start_line INT NOT NULL,
    end_line INT NOT NULL,
    search_text TEXT NOT NULL DEFAULT '',
    tsv tsvector GENERATED ALWAYS AS (to_tsvector('simple', search_text)) STORED,
    embedding vector({{EMBEDDING_DIM}}),
    embedding_model VARCHAR(100),
    metadata JSONB DEFAULT '{}',
    created_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_chunks_repo ON code_chunks(repository_id);
CREATE INDEX IF NOT EXISTS idx_chunks_file ON code_chunks(repository_id, file_path);
CREATE INDEX IF NOT EXISTS idx_chunks_hash ON code_chunks(repository_id, content_hash);  -- incremental re-index reuse
CREATE INDEX IF NOT EXISTS idx_chunks_tsv ON code_chunks USING GIN (tsv);

-- ---------------------------------------------------------------- index jobs
CREATE TABLE IF NOT EXISTS index_jobs (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    repository_id UUID NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
    status VARCHAR(20) NOT NULL DEFAULT 'queued',      -- queued | running | completed | failed | cancelled
    mode VARCHAR(20) NOT NULL DEFAULT 'auto',          -- auto | manual
    progress INT NOT NULL DEFAULT 0 CHECK (progress BETWEEN 0 AND 100),
    current_step VARCHAR(50),
    steps JSONB NOT NULL DEFAULT '[]',                 -- [{key,label,status,detail,started_at,finished_at}]
    stats JSONB NOT NULL DEFAULT '{}',
    settings JSONB NOT NULL DEFAULT '{}',
    commit_sha VARCHAR(40),
    attempt INT NOT NULL DEFAULT 0,
    cancel_requested BOOLEAN NOT NULL DEFAULT FALSE,
    error TEXT,
    error_code VARCHAR(50),
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW(),
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_index_jobs_repo ON index_jobs(repository_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_index_jobs_status ON index_jobs(status);
-- at most one active job per repository (race-free de-duplication)
CREATE UNIQUE INDEX IF NOT EXISTS uq_index_jobs_active ON index_jobs(repository_id) WHERE status IN ('queued', 'running');

-- ---------------------------------------------------------------- chat
CREATE TABLE IF NOT EXISTS conversations (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    repository_id UUID NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
    title TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_conversations_repo ON conversations(repository_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS messages (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    conversation_id UUID NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role VARCHAR(20) NOT NULL CHECK (role IN ('user', 'assistant', 'system')),
    content TEXT NOT NULL DEFAULT '',
    citations JSONB NOT NULL DEFAULT '[]',             -- [{file,start_line,end_line,symbol,preview,score}]
    retrieval JSONB NOT NULL DEFAULT '[]',             -- what the retriever returned (for debugging/observability)
    model VARCHAR(100),
    latency_ms INT,
    tokens_in INT,
    tokens_out INT,
    status VARCHAR(20) NOT NULL DEFAULT 'complete',    -- streaming | complete | stopped | error
    error TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_messages_conversation ON messages(conversation_id, created_at);

-- ---------------------------------------------------------------- vector index
-- HNSW supports up to 2000 dimensions and needs pgvector >= 0.5. If unavailable we fall back to
-- an exact (sequential) scan, which is still correct and fine for typical repository sizes.
DO $$
BEGIN
    IF {{EMBEDDING_DIM}} <= 2000 THEN
        EXECUTE 'CREATE INDEX IF NOT EXISTS idx_chunks_embedding ON code_chunks USING hnsw (embedding vector_cosine_ops)';
    END IF;
EXCEPTION WHEN OTHERS THEN
    RAISE NOTICE 'HNSW index not created (%): using sequential vector scan', SQLERRM;
END
$$;
