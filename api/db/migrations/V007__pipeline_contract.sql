SET LOCAL search_path TO call_qa, pg_catalog;

ALTER TABLE word ADD COLUMN char_start integer, ADD COLUMN char_end integer,
    ADD CHECK ((char_start IS NULL) = (char_end IS NULL)),
    ADD CHECK (char_start >= 0 AND char_end > char_start);

-- Recover historical offsets only when the ordered tokens cover all words
-- in the sentence. Normalized or otherwise uncertain text stays unaligned.
DO $$
DECLARE
    sentence_row sentence%ROWTYPE;
    token_row record;
    cursor_pos integer;
    relative_pos integer;
    gap text;
BEGIN
    FOR sentence_row IN SELECT * FROM sentence LOOP
        cursor_pos := 0;
        FOR token_row IN
            SELECT ordinal, token FROM word
            WHERE (transcript_id, utterance_no, sentence_no) =
                  (sentence_row.transcript_id, sentence_row.utterance_no, sentence_row.ordinal)
            ORDER BY ordinal
        LOOP
            relative_pos := strpos(substr(sentence_row.body, cursor_pos + 1), token_row.token);
            gap := substr(sentence_row.body, cursor_pos + 1, greatest(relative_pos - 1, 0));
            EXIT WHEN relative_pos = 0 OR gap ~ '[^[:space:][:punct:]]';
            cursor_pos := cursor_pos + relative_pos - 1;
            UPDATE word SET char_start = cursor_pos, char_end = cursor_pos + char_length(token_row.token)
            WHERE transcript_id = sentence_row.transcript_id AND ordinal = token_row.ordinal;
            cursor_pos := cursor_pos + char_length(token_row.token);
        END LOOP;
        IF substr(sentence_row.body, cursor_pos + 1) ~ '[^[:space:][:punct:]]'
           OR EXISTS (SELECT FROM word WHERE (transcript_id, utterance_no, sentence_no) =
                     (sentence_row.transcript_id, sentence_row.utterance_no, sentence_row.ordinal)
                     AND char_start IS NULL) THEN
            UPDATE word SET char_start = NULL, char_end = NULL
            WHERE (transcript_id, utterance_no, sentence_no) =
                  (sentence_row.transcript_id, sentence_row.utterance_no, sentence_row.ordinal)
                  AND char_start IS NOT NULL;
        END IF;
    END LOOP;
END;
$$;
CREATE UNIQUE INDEX word_position_idx ON word (transcript_id, utterance_no, sentence_no, char_start)
    WHERE char_start IS NOT NULL;

CREATE FUNCTION check_word_offsets() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, call_qa AS $$
DECLARE
    source_text text;
BEGIN
    SELECT body INTO STRICT source_text FROM sentence
    WHERE (transcript_id, utterance_no, ordinal) =
          (NEW.transcript_id, NEW.utterance_no, NEW.sentence_no);
    IF NEW.char_start IS NULL OR NEW.char_end > char_length(source_text)
       OR substring(source_text FROM NEW.char_start + 1 FOR NEW.char_end - NEW.char_start)
          IS DISTINCT FROM NEW.token THEN
        RAISE EXCEPTION 'Word % requires the exact source text offsets', NEW.ordinal;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER word_offsets BEFORE INSERT OR UPDATE ON word
    FOR EACH ROW EXECUTE FUNCTION check_word_offsets();

CREATE FUNCTION tariff_tool.lookup(p_snapshot bigint, p_tariff text, p_region text,
                                   p_key text, p_day date)
RETURNS TABLE (status text, fact_id bigint)
LANGUAGE sql STABLE SET search_path = pg_catalog AS $$
    WITH candidates AS (
        SELECT t.fact_id, t.valid_from FROM tariff_tool.tariff_fact t
        WHERE t.snapshot_id = p_snapshot AND t.tariff_code = p_tariff
          AND t.region = p_region AND t.fact_key = p_key AND p_day IS NOT NULL
          AND (t.valid_from IS NULL OR t.valid_from <= p_day)
          AND (t.valid_until IS NULL OR p_day < t.valid_until)
    )
    SELECT CASE WHEN count(*) > 1 THEN 'ambiguous'
                WHEN count(valid_from) = 1 THEN 'matched'
                ELSE 'insufficient_data' END,
           CASE WHEN count(*) = 1 AND count(valid_from) = 1 THEN min(fact_id) END
    FROM candidates;
$$;
REVOKE ALL ON FUNCTION tariff_tool.lookup(bigint,text,text,text,date) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION tariff_tool.lookup(bigint,text,text,text,date) TO skynet_tariff_reader;

-- Serialize removals of independent spans/evidence for the same parent.
CREATE FUNCTION lock_finding_before_removal() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, call_qa AS $$
BEGIN
    UPDATE finding SET description = description WHERE id = OLD.finding_id;
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END;
$$;

CREATE FUNCTION validate_finding(p_id bigint) RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog, call_qa AS $$
DECLARE
    item finding%ROWTYPE;
BEGIN
    SELECT * INTO item FROM finding WHERE id = p_id;
    IF NOT FOUND THEN RETURN; END IF;
    IF NOT EXISTS (SELECT FROM finding_span WHERE finding_id = p_id) THEN
        RAISE EXCEPTION 'Finding % requires a word range', p_id;
    END IF;
    IF item.category = 'factual' AND NOT EXISTS (
        SELECT FROM finding_evidence e
        JOIN tariff_fact t ON t.id = e.fact_id
        JOIN analysis a ON a.run_id = e.run_id
        JOIN call_recording c ON c.id = a.call_id
        CROSS JOIN LATERAL tariff_tool.lookup(t.snapshot_id, t.tariff_code,
            c.region, t.fact_key, (c.occurred_at AT TIME ZONE 'Europe/Moscow')::date) result
        WHERE e.finding_id = p_id AND result.fact_id = e.fact_id
    ) THEN
        RAISE EXCEPTION 'Factual finding % requires unambiguous dated evidence', p_id;
    END IF;
END;
$$;

CREATE FUNCTION check_finding_at_commit() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, call_qa AS $$
BEGIN
    IF TG_TABLE_NAME = 'finding' THEN
        PERFORM validate_finding(NEW.id);
    ELSE
        IF TG_OP <> 'INSERT' THEN PERFORM validate_finding(OLD.finding_id); END IF;
        IF TG_OP <> 'DELETE' THEN PERFORM validate_finding(NEW.finding_id); END IF;
    END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER finding_complete AFTER INSERT OR UPDATE OF category ON finding
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_finding_at_commit();
CREATE TRIGGER lock_span_parent BEFORE UPDATE OR DELETE ON finding_span
    FOR EACH ROW EXECUTE FUNCTION lock_finding_before_removal();
CREATE CONSTRAINT TRIGGER span_complete AFTER UPDATE OR DELETE ON finding_span
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_finding_at_commit();
CREATE TRIGGER lock_evidence_parent BEFORE UPDATE OR DELETE ON finding_evidence
    FOR EACH ROW EXECUTE FUNCTION lock_finding_before_removal();
CREATE CONSTRAINT TRIGGER evidence_complete AFTER INSERT OR UPDATE OR DELETE ON finding_evidence
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_finding_at_commit();
-- Stop the upgrade on inconsistent legacy findings; never invent missing spans/facts.
DO $$ DECLARE old_id bigint; BEGIN
    FOR old_id IN SELECT id FROM finding LOOP PERFORM validate_finding(old_id); END LOOP;
END $$;

CREATE FUNCTION findings_at_revision(p_run bigint, p_revision integer)
RETURNS SETOF finding LANGUAGE sql STABLE SET search_path = pg_catalog, call_qa AS $$
    SELECT f.* FROM finding f
    JOIN review_revision r ON r.run_id = f.run_id AND r.revision = p_revision
    LEFT JOIN LATERAL (
        SELECT d.decision FROM finding_decision d
        WHERE d.run_id = f.run_id AND d.finding_id = f.id AND d.revision <= r.revision
        ORDER BY d.revision DESC LIMIT 1
    ) last_vote ON true
    WHERE f.run_id = p_run AND (
        (f.origin = 'model' AND last_vote.decision IS DISTINCT FROM 'reject') OR
        (f.origin = 'human' AND last_vote.decision IN ('add','accept'))
    );
$$;

ALTER TABLE pipeline_run ADD COLUMN transcript_id bigint,
    ADD COLUMN emotion_track_id bigint,
    ADD COLUMN attempt bigint NOT NULL DEFAULT 0,
    ADD COLUMN lease_until timestamptz,
    ADD CHECK (emotion_track_id IS NULL OR transcript_id IS NOT NULL),
    ADD FOREIGN KEY (transcript_id, call_id) REFERENCES transcript (id, call_id),
    ADD FOREIGN KEY (emotion_track_id, transcript_id) REFERENCES emotion_track (id, transcript_id);
UPDATE pipeline_run p SET transcript_id = a.transcript_id, emotion_track_id = a.emotion_track_id
FROM analysis a WHERE p.id = a.run_id;

CREATE FUNCTION claim_run(p_ttl interval) RETURNS SETOF pipeline_run
LANGUAGE sql VOLATILE SET search_path = pg_catalog, call_qa AS $$
    UPDATE pipeline_run p SET status = 'running', attempt = attempt + 1,
        started_at = coalesce(started_at, clock_timestamp()), lease_until = clock_timestamp() + p_ttl
    WHERE p.id = (SELECT id FROM pipeline_run WHERE p_ttl > interval '0' AND
        (status = 'queued' OR (status = 'running' AND
         (lease_until IS NULL OR lease_until <= clock_timestamp())))
        ORDER BY id FOR UPDATE SKIP LOCKED LIMIT 1)
    RETURNING p.*;
$$;

CREATE FUNCTION checkpoint_run(p_run bigint, p_attempt bigint, p_ttl interval,
    p_stage text, p_status text DEFAULT 'running', p_transcript bigint DEFAULT NULL,
    p_emotions bigint DEFAULT NULL, p_error text DEFAULT NULL) RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog, call_qa AS $$
BEGIN
    UPDATE pipeline_run SET stage = p_stage, status = p_status,
        transcript_id = coalesce(p_transcript, transcript_id),
        emotion_track_id = coalesce(p_emotions, emotion_track_id),
        lease_until = CASE WHEN p_status = 'running' THEN clock_timestamp() + p_ttl END,
        finished_at = CASE WHEN p_status <> 'running' THEN clock_timestamp() END,
        error_message = p_error
    WHERE id = p_run AND attempt = p_attempt AND status = 'running'
      AND lease_until > clock_timestamp() AND p_ttl > interval '0'
      AND p_status IN ('running','succeeded','failed');
    IF NOT FOUND THEN RAISE EXCEPTION 'Invalid or expired attempt for run %', p_run; END IF;
END;
$$;
