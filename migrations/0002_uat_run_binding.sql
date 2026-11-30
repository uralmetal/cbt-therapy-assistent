-- Serialize backfill and trigger installation with writers from the old release.
LOCK TABLE cbt.subject IN SHARE ROW EXCLUSIVE MODE;

CREATE TABLE cbt.uat_run_binding (
    source_subject_id text PRIMARY KEY REFERENCES cbt.subject,
    destination_subject_id text NOT NULL UNIQUE
        CHECK (destination_subject_id ~ '^[a-f0-9]{64}$'),
    CHECK (source_subject_id <> destination_subject_id)
);

-- Recover the existing binding before any older process can rewrite its JSON state.
INSERT INTO cbt.uat_run_binding (source_subject_id, destination_subject_id)
SELECT subject_id, state->>'uat_successor'
FROM cbt.subject
WHERE state->>'uat_successor' IS NOT NULL;

CREATE FUNCTION cbt.can_bind_uat_source(snapshot jsonb) RETURNS boolean
LANGUAGE sql IMMUTABLE
SET search_path = pg_catalog
AS $$
    SELECT COALESCE(
        snapshot->>'halted' = 'false'
        AND snapshot->>'denied' = 'true'
        AND snapshot->'draft' = 'null'::jsonb
        AND snapshot->'saving' = 'null'::jsonb
        AND snapshot->'safety_claim' = 'null'::jsonb
        AND NOT jsonb_path_exists(
            snapshot, '$.pending.*.safety ? (@ == "queued" || @ == "checking")'
        ),
        false
    );
$$;

CREATE FUNCTION cbt.guard_closed_uat_source() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
DECLARE
    bound_destination text;
    legacy_destination text := NEW.state->>'uat_successor';
BEGIN
    SELECT destination_subject_id INTO bound_destination
    FROM cbt.uat_run_binding
    WHERE source_subject_id = OLD.subject_id;

    IF legacy_destination IS NOT NULL
       AND legacy_destination IS DISTINCT FROM bound_destination THEN
        RAISE EXCEPTION 'legacy UAT binding conflicts with the durable binding'
            USING ERRCODE = '23514';
    END IF;
    IF bound_destination IS NOT NULL AND NOT cbt.can_bind_uat_source(NEW.state) THEN
        RAISE EXCEPTION 'closed UAT source cannot resume processing' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER guard_closed_uat_source
BEFORE UPDATE OF state ON cbt.subject
FOR EACH ROW EXECUTE FUNCTION cbt.guard_closed_uat_source();

REVOKE ALL ON TABLE cbt.uat_run_binding FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION cbt.can_bind_uat_source(jsonb) FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION cbt.guard_closed_uat_source() FROM PUBLIC;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'cbt_runtime') THEN
        GRANT SELECT, INSERT ON cbt.uat_run_binding TO cbt_runtime;
        GRANT EXECUTE ON FUNCTION cbt.can_bind_uat_source(jsonb) TO cbt_runtime;
        GRANT EXECUTE ON FUNCTION cbt.guard_closed_uat_source() TO cbt_runtime;
    END IF;
END;
$$;
