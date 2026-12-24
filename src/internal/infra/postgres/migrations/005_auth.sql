-- Safe to apply repeatedly. Existing passwords start their 90-day period now.
BEGIN;
ALTER TABLE users ADD COLUMN IF NOT EXISTS auth_failed_attempts integer NOT NULL DEFAULT 0;
ALTER TABLE users ADD COLUMN IF NOT EXISTS auth_locked boolean NOT NULL DEFAULT false;
ALTER TABLE users ADD COLUMN IF NOT EXISTS password_changed_at timestamptz NOT NULL DEFAULT now();
ALTER TABLE users ADD COLUMN IF NOT EXISTS auth_version integer NOT NULL DEFAULT 1;
CREATE TABLE IF NOT EXISTS auth_challenges (
    id uuid PRIMARY KEY,
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    purpose text NOT NULL CHECK (purpose IN ('login','recovery','password_change')),
    code_digest text NOT NULL,
    created_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL,
    attempts integer NOT NULL DEFAULT 0,
    used boolean NOT NULL DEFAULT false,
    auth_version integer NOT NULL
);
CREATE INDEX IF NOT EXISTS auth_challenges_user_purpose ON auth_challenges(user_id,purpose,created_at);
COMMIT;
