-- 004 ownership: who can see which repository and conversation (applies when Google sign-in is enabled).
-- The index of a public repository is shared by everyone who added it; conversations are private.

CREATE TABLE IF NOT EXISTS repository_members (
    repository_id UUID NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (user_id, repository_id)
);
CREATE INDEX IF NOT EXISTS idx_repository_members_repo ON repository_members(repository_id);

-- Conversations created before this migration have no owner and are hidden once sign-in is on.
ALTER TABLE conversations ADD COLUMN IF NOT EXISTS user_id UUID REFERENCES users(id) ON DELETE CASCADE;
CREATE INDEX IF NOT EXISTS idx_conversations_user ON conversations(user_id, repository_id, updated_at DESC);
