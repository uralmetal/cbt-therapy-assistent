CREATE TABLE cbt.uat_rehearsal_authorization (
    source_subject_id text PRIMARY KEY REFERENCES cbt.uat_run_binding (source_subject_id),
    approved_run_id text NOT NULL CHECK (approved_run_id ~ '^[A-Za-z0-9_-]{1,64}$'),
    destination_subject_id text NOT NULL UNIQUE
        CHECK (destination_subject_id ~ '^[a-f0-9]{64}$'),
    approved_at timestamptz NOT NULL DEFAULT now(),
    CHECK (source_subject_id <> destination_subject_id)
);

REVOKE ALL ON TABLE cbt.uat_rehearsal_authorization FROM PUBLIC;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'cbt_runtime') THEN
        GRANT SELECT ON cbt.uat_rehearsal_authorization TO cbt_runtime;
    END IF;
END;
$$;
