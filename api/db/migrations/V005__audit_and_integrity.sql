SET LOCAL search_path TO call_qa, pg_catalog;

ALTER TABLE call_recording
    ADD COLUMN audio_sha256 bytea CHECK (octet_length(audio_sha256) = 32),
    ADD UNIQUE (operator_id, audio_sha256);

ALTER TABLE pipeline_run
    ADD COLUMN parent_run_id bigint,
    ADD CONSTRAINT pipeline_run_parent_same_call_fk
        FOREIGN KEY (parent_run_id, call_id) REFERENCES pipeline_run (id, call_id),
    ADD CHECK (parent_run_id < id);

-- Past insertion times were not recorded. Leave historical rows NULL.
ALTER TABLE analysis ADD COLUMN created_at timestamptz;
ALTER TABLE analysis ALTER COLUMN created_at SET DEFAULT clock_timestamp();
ALTER TABLE finding ADD COLUMN created_at timestamptz;
ALTER TABLE finding ALTER COLUMN created_at SET DEFAULT clock_timestamp();

ALTER TABLE tariff_fact
    ADD CONSTRAINT tariff_fact_business_key
        UNIQUE NULLS NOT DISTINCT (snapshot_id, tariff_code, fact_key, region, valid_from);

ALTER TABLE review_output ADD UNIQUE (id, run_id, revision);
ALTER TABLE chat_message
    ADD COLUMN output_version_id bigint,
    ADD CONSTRAINT chat_message_context_output_fk
        FOREIGN KEY (output_version_id, run_id, review_revision)
        REFERENCES review_output (id, run_id, revision);
CREATE INDEX chat_message_chronological_idx ON chat_message (run_id, created_at, id);
ALTER TABLE chat_message ALTER COLUMN created_at SET DEFAULT clock_timestamp();

ALTER TABLE learned_rule
    DROP CONSTRAINT learned_rule_check,
    ALTER COLUMN created_at SET DEFAULT clock_timestamp();

CREATE FUNCTION check_learned_rule_supersession() RETURNS trigger
LANGUAGE plpgsql SET search_path = call_qa, pg_catalog AS $$
BEGIN
    IF TG_OP = 'UPDATE' AND NEW.created_at IS DISTINCT FROM OLD.created_at THEN
        RAISE EXCEPTION 'learned_rule.created_at is immutable' USING ERRCODE = '23514';
    END IF;

    IF NEW.superseded_by IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM learned_rule AS successor
        WHERE successor.id = NEW.superseded_by
          AND (successor.created_at, successor.id) > (NEW.created_at, NEW.id)
    ) THEN
        RAISE EXCEPTION 'Replacement rule must be newer' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER learned_rule_supersession
    BEFORE INSERT OR UPDATE OF superseded_by, created_at ON learned_rule
    FOR EACH ROW EXECUTE FUNCTION check_learned_rule_supersession();
