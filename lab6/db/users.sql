-- Data owned by the users service. Catalogue IDs are external references.
CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE TABLE users (
    id uuid PRIMARY KEY, login varchar(255) NOT NULL UNIQUE,
    email varchar(255) NOT NULL, password varchar(255) NOT NULL,
    is_admin boolean NOT NULL, sex boolean NOT NULL, weight integer NOT NULL,
    age integer NOT NULL, is_pregnant boolean NOT NULL, is_driver boolean NOT NULL,
    auth_failed_attempts integer NOT NULL DEFAULT 0,
    auth_locked boolean NOT NULL DEFAULT false,
    password_changed_at timestamptz NOT NULL DEFAULT now(),
    auth_version integer NOT NULL DEFAULT 1
);
CREATE TABLE user_illness (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL REFERENCES users(id), illness_id uuid NOT NULL
);
CREATE TABLE user_substance (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL REFERENCES users(id), substance_id uuid NOT NULL
);
CREATE TABLE auth_challenges (
    id uuid PRIMARY KEY, user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    purpose text NOT NULL CHECK (purpose IN ('login','recovery','password_change')),
    code_digest text NOT NULL, created_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL, attempts integer NOT NULL DEFAULT 0,
    used boolean NOT NULL DEFAULT false, auth_version integer NOT NULL
);
CREATE INDEX auth_challenges_user_purpose ON auth_challenges(user_id,purpose,created_at);
