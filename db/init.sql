-- Runs once when the Postgres container initialises an empty data directory.
-- Tables are created by the versioned migrations in shared/repomind_common/migrations
-- (applied automatically by the API and worker on startup), so only extensions live here.
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
