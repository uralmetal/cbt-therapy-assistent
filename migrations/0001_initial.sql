CREATE TABLE cbt.subject (
    subject_id text PRIMARY KEY CHECK (length(subject_id) = 64),
    state jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(state) = 'object')
);

CREATE TABLE cbt.inbox (
    subject_id text NOT NULL REFERENCES cbt.subject,
    update_id bigint NOT NULL,
    digest text NOT NULL CHECK (length(digest) = 64),
    received_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (subject_id, update_id, digest)
);

CREATE TABLE cbt.card (
    subject_id text NOT NULL REFERENCES cbt.subject,
    attempt_id text NOT NULL,
    episode uuid NOT NULL,
    fields jsonb NOT NULL CHECK (
        jsonb_typeof(fields) = 'object' AND fields ? 'С'
        AND jsonb_typeof(fields->'С') = 'array'
        AND jsonb_array_length(fields->'С') > 0
        AND (fields->'С'->>0) ~ '[^[:space:]]'
    ),
    saved_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (subject_id, attempt_id),
    UNIQUE (subject_id, episode)
);

CREATE TABLE cbt.call_budget (
    bucket text PRIMARY KEY,
    count integer NOT NULL CHECK (count >= 0)
);

CREATE TABLE cbt.save_attempt (
    subject_id text NOT NULL REFERENCES cbt.subject,
    token text NOT NULL,
    attempt_id text NOT NULL,
    outcome text NOT NULL CHECK (outcome IN ('pending', 'saved', 'failed')),
    PRIMARY KEY (subject_id, token)
);
