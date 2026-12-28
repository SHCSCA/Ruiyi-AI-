-- Apply after M1. Accounts are global, so one validated snapshot may seed them once.
-- Keep a receipt even if an administrator later removes a user.
CREATE TABLE IF NOT EXISTS v6.sys_account_seed (
    singleton    boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    batch_id     text NOT NULL,
    store_id     text NOT NULL,
    source_id    text NOT NULL REFERENCES v6.legacy_source,
    input_count  integer NOT NULL CHECK (input_count > 0),
    added_count  integer NOT NULL CHECK (added_count BETWEEN 0 AND input_count),
    seeded_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (batch_id,store_id) REFERENCES v6.legacy_batch (batch_id,store_id)
);
REVOKE ALL ON v6.sys_account_seed, v6.sys_accounts, v6.sys_account_sessions FROM PUBLIC;
