-- M2 release manifests are independent of V5 publications and application routing.
-- Running this migration does not itself create or expose a release.
CREATE TABLE IF NOT EXISTS v6.sys_release_proof (
    release_id bigint PRIMARY KEY REFERENCES v6.sys_release,
    previous_id bigint REFERENCES v6.sys_release,
    stage text NOT NULL CHECK(stage IN ('preview','verified')),
    changed_on date[] NOT NULL CHECK(cardinality(changed_on)>0),
    check_ids text[] NOT NULL,
    task_key text,
    reason text NOT NULL CHECK(reason IN ('replay','intraday','close','rolling14','rolling60','manual')),
    last_closed date,
    CHECK(previous_id IS NULL OR release_id>previous_id)
);
CREATE TABLE IF NOT EXISTS v6.sys_revision (
    release_id bigint NOT NULL REFERENCES v6.sys_release_proof,
    report_date date NOT NULL, previous_batch text NOT NULL REFERENCES v6.sys_batch,
    current_batch text NOT NULL REFERENCES v6.sys_batch,
    difference_count integer NOT NULL CHECK (difference_count>=0),
    before_values jsonb NOT NULL, after_values jsonb NOT NULL,
    changes jsonb NOT NULL CHECK (jsonb_typeof(changes)='array'),
    cause text NOT NULL CHECK (cause IN ('observation','upstream_change_unconfirmed','unchanged')),
    PRIMARY KEY(release_id,report_date),
    CHECK(previous_batch<>current_batch)
);
CREATE INDEX IF NOT EXISTS release_select ON v6.sys_release (store_id,scope_id,release_id DESC);
REVOKE ALL ON v6.sys_release_proof, v6.sys_revision FROM PUBLIC;
