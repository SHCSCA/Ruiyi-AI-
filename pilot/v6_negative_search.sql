-- Optional accelerator only. No changes to the sealed receipt or projection tables.
CREATE TABLE IF NOT EXISTS v6.negative_terms_v1 (
    batch_id text NOT NULL REFERENCES v6.negative_seal(batch_id),
    page_no integer NOT NULL,
    profile_id text NOT NULL,
    campaign_id text NOT NULL,
    ad_group_id text,
    engine text NOT NULL,
    entry_count integer NOT NULL CHECK (entry_count>0),
    max_chars integer NOT NULL CHECK (max_chars>=0),
    has_long_number boolean NOT NULL,
    folded_terms text NOT NULL,
    UNIQUE NULLS NOT DISTINCT (batch_id,page_no,profile_id,campaign_id,ad_group_id,engine)
);

-- Values are ALWAYS derived from the actual sealed group, never supplied by
-- the loader. Each source entry counts, including duplicates and null texts.
CREATE OR REPLACE FUNCTION v6.derive_negative_terms_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $derive$
DECLARE
    payload jsonb;
BEGIN
    SELECT i.entries INTO STRICT payload
    FROM v6.negative_index i JOIN v6.negative_coverage c USING (batch_id,profile_id)
    WHERE i.batch_id=NEW.batch_id AND i.page_no=NEW.page_no
      AND i.profile_id=NEW.profile_id AND i.campaign_id=NEW.campaign_id
      AND i.ad_group_id IS NOT DISTINCT FROM NEW.ad_group_id
      AND c.state='checked' AND (c.campaign_id IS NULL OR c.campaign_id=i.campaign_id);

    SELECT current_setting('server_version_num')||':'||coalesce(pg_database_collation_actual_version(oid),'')
    INTO STRICT NEW.engine FROM pg_database WHERE datname=current_database();

    -- Fold individual terms exactly as the original strpos(lower(text), query).
    -- Queries containing chr(31) always bypass the concatenated representation.
    WITH words AS MATERIALIZED (
        SELECT lower(item#>>'{1,negative_text}') AS word
        FROM jsonb_array_elements(payload) AS a(item)
    )
    SELECT count(*)::int,coalesce(max(char_length(word)),0),
           coalesce(bool_or((word COLLATE "C") ~ '[0-9]{10}'),false),
           coalesce(string_agg(word,chr(31)),'')
    INTO NEW.entry_count,NEW.max_chars,NEW.has_long_number,NEW.folded_terms FROM words;
    RETURN NEW;
END;
$derive$;

CREATE OR REPLACE TRIGGER negative_terms_derive_v1
BEFORE INSERT OR UPDATE ON v6.negative_terms_v1
FOR EACH ROW EXECUTE FUNCTION v6.derive_negative_terms_v1();
REVOKE ALL ON v6.negative_terms_v1 FROM PUBLIC;
REVOKE ALL ON FUNCTION v6.derive_negative_terms_v1() FROM PUBLIC;
