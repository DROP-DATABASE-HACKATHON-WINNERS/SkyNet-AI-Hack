SET LOCAL search_path TO call_qa, pg_catalog;

CREATE TABLE knowledge_snapshot (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    published_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE tariff_fact (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    snapshot_id bigint NOT NULL REFERENCES knowledge_snapshot,
    tariff_code text NOT NULL,
    region text NOT NULL,
    fact_key text NOT NULL,
    value jsonb NOT NULL CHECK (jsonb_typeof(value) IN ('number', 'string', 'boolean')),
    unit text,
    valid_from date,
    valid_until date,
    source_url text NOT NULL,
    observed_at timestamptz NOT NULL,
    CHECK (valid_until IS NULL OR valid_from IS NULL OR valid_until > valid_from),
    UNIQUE (id, snapshot_id)
);

CREATE INDEX tariff_fact_lookup_idx ON tariff_fact (snapshot_id, tariff_code, region, fact_key, valid_from);

CREATE TABLE analysis (
    run_id bigint PRIMARY KEY,
    call_id bigint NOT NULL,
    transcript_id bigint NOT NULL,
    emotion_track_id bigint NOT NULL,
    knowledge_snapshot_id bigint REFERENCES knowledge_snapshot,
    llm_version text NOT NULL,
    prompt_version text NOT NULL,
    FOREIGN KEY (run_id, call_id) REFERENCES pipeline_run (id, call_id),
    FOREIGN KEY (transcript_id, call_id) REFERENCES transcript (id, call_id),
    FOREIGN KEY (emotion_track_id, transcript_id) REFERENCES emotion_track (id, transcript_id),
    UNIQUE (run_id, transcript_id),
    UNIQUE (run_id, knowledge_snapshot_id)
);

CREATE TABLE finding (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id bigint NOT NULL REFERENCES analysis,
    category text NOT NULL CHECK (category IN ('factual', 'logical', 'empathy')),
    origin text NOT NULL CHECK (origin IN ('model', 'human')),
    description text NOT NULL,
    suggested_fix text,
    severity numeric NOT NULL CHECK (severity BETWEEN 0 AND 1),
    model_confidence numeric CHECK (model_confidence BETWEEN 0 AND 1),
    CHECK ((origin = 'model') = (model_confidence IS NOT NULL)),
    UNIQUE (id, run_id)
);

CREATE INDEX finding_run_idx ON finding (run_id);

CREATE TABLE finding_span (
    finding_id bigint NOT NULL,
    run_id bigint NOT NULL,
    transcript_id bigint NOT NULL,
    first_word_no integer NOT NULL,
    last_word_no integer NOT NULL CHECK (last_word_no >= first_word_no),
    PRIMARY KEY (finding_id, first_word_no, last_word_no),
    FOREIGN KEY (finding_id, run_id) REFERENCES finding (id, run_id),
    FOREIGN KEY (run_id, transcript_id) REFERENCES analysis (run_id, transcript_id),
    FOREIGN KEY (transcript_id, first_word_no) REFERENCES word,
    FOREIGN KEY (transcript_id, last_word_no) REFERENCES word
);

CREATE TABLE finding_evidence (
    finding_id bigint NOT NULL,
    run_id bigint NOT NULL,
    snapshot_id bigint NOT NULL,
    fact_id bigint NOT NULL,
    PRIMARY KEY (finding_id, fact_id),
    FOREIGN KEY (finding_id, run_id) REFERENCES finding (id, run_id),
    FOREIGN KEY (run_id, snapshot_id) REFERENCES analysis (run_id, knowledge_snapshot_id),
    FOREIGN KEY (fact_id, snapshot_id) REFERENCES tariff_fact (id, snapshot_id)
);
