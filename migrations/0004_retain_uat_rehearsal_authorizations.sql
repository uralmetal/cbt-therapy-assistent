ALTER TABLE cbt.uat_rehearsal_authorization
    DROP CONSTRAINT uat_rehearsal_authorization_pkey,
    ADD PRIMARY KEY (source_subject_id, approved_run_id);
