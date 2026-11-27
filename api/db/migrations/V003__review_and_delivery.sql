SET LOCAL search_path TO call_qa, pg_catalog;

CREATE TABLE review_revision (
    run_id bigint NOT NULL REFERENCES analysis,
    revision integer NOT NULL CHECK (revision >= 0),
    reviewer_ref text,
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK ((revision = 0) = (reviewer_ref IS NULL)),
    PRIMARY KEY (run_id, revision)
);

CREATE TABLE finding_decision (
    run_id bigint NOT NULL,
    revision integer NOT NULL CHECK (revision > 0),
    finding_id bigint NOT NULL,
    decision text NOT NULL CHECK (decision IN ('accept', 'reject', 'add')),
    PRIMARY KEY (run_id, revision, finding_id),
    FOREIGN KEY (run_id, revision) REFERENCES review_revision,
    FOREIGN KEY (finding_id, run_id) REFERENCES finding (id, run_id)
);

CREATE INDEX finding_decision_latest_idx ON finding_decision (run_id, finding_id, revision DESC);

CREATE TABLE review_output (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id bigint NOT NULL,
    revision integer NOT NULL,
    version integer NOT NULL CHECK (version > 0),
    author_kind text NOT NULL CHECK (author_kind IN ('model', 'human')),
    author_ref text,
    summary text NOT NULL,
    missed_opportunities jsonb NOT NULL DEFAULT '[]'
        CHECK (jsonb_typeof(missed_opportunities) = 'array'),
    letter_body text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (run_id, revision) REFERENCES review_revision,
    UNIQUE (run_id, revision, version)
);

CREATE TABLE letter_delivery (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    output_id bigint NOT NULL UNIQUE REFERENCES review_output,
    recipient text NOT NULL,
    approved_by text NOT NULL,
    status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'sending', 'sent', 'failed')),
    created_at timestamptz NOT NULL DEFAULT now(),
    sent_at timestamptz,
    provider_message_id text,
    error_message text,
    CHECK ((status = 'sent') = (sent_at IS NOT NULL))
);
CREATE INDEX letter_delivery_queue_idx ON letter_delivery (id) WHERE status = 'queued';

CREATE TABLE chat_message (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id bigint NOT NULL,
    review_revision integer NOT NULL,
    role text NOT NULL CHECK (role IN ('user', 'assistant')),
    body text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (run_id, review_revision) REFERENCES review_revision
);
CREATE INDEX chat_message_run_idx ON chat_message (run_id, id);

CREATE VIEW effective_finding AS
SELECT finding.*, latest.decision AS review_decision
FROM finding
LEFT JOIN LATERAL (
    SELECT decision
    FROM finding_decision
    WHERE finding_decision.run_id = finding.run_id
      AND finding_decision.finding_id = finding.id
    ORDER BY revision DESC
    LIMIT 1
) AS latest ON true
WHERE (finding.origin = 'model' AND latest.decision IS DISTINCT FROM 'reject')
   OR (finding.origin = 'human' AND latest.decision IN ('add', 'accept'));

CREATE VIEW call_listing AS
SELECT recording.*,
       COALESCE(latest.status, 'uploaded') AS processing_status,
       latest.id AS latest_run_id,
       completed.id AS result_run_id,
       completed.id IS NOT NULL AS is_processed,
       score.weighted_score
FROM call_recording AS recording
LEFT JOIN LATERAL (
    SELECT id, status
    FROM pipeline_run
    WHERE call_id = recording.id
    ORDER BY id DESC
    LIMIT 1
) AS latest ON true
LEFT JOIN LATERAL (
    SELECT pipeline_run.id
    FROM pipeline_run JOIN analysis ON analysis.run_id = pipeline_run.id
    WHERE pipeline_run.call_id = recording.id AND pipeline_run.status = 'succeeded'
    ORDER BY pipeline_run.id DESC
    LIMIT 1
) AS completed ON true
LEFT JOIN LATERAL (
    SELECT COALESCE(sum(severity * COALESCE(model_confidence, 1)), 0) AS weighted_score
    FROM effective_finding
    WHERE run_id = completed.id
) AS score ON completed.id IS NOT NULL;
