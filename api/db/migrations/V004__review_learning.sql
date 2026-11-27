SET LOCAL search_path TO call_qa, pg_catalog;

CREATE TABLE learned_rule (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_run_id bigint NOT NULL,
    source_revision integer NOT NULL,
    source_finding_id bigint NOT NULL,
    body text NOT NULL CHECK (btrim(body) <> ''),
    created_at timestamptz NOT NULL DEFAULT now(),
    superseded_by bigint REFERENCES learned_rule,
    CHECK (superseded_by > id),
    FOREIGN KEY (source_run_id, source_revision, source_finding_id)
        REFERENCES finding_decision (run_id, revision, finding_id),
    search_document tsvector GENERATED ALWAYS AS (
        to_tsvector('pg_catalog.russian'::regconfig, body)
    ) STORED
);

CREATE INDEX learned_rule_active_search_idx ON learned_rule USING gin (search_document)
    WHERE superseded_by IS NULL;

CREATE VIEW active_learned_rule AS
SELECT * FROM learned_rule WHERE superseded_by IS NULL;

CREATE TABLE analysis_learned_rule (
    run_id bigint NOT NULL REFERENCES analysis,
    rule_id bigint NOT NULL REFERENCES learned_rule,
    PRIMARY KEY (run_id, rule_id)
);
