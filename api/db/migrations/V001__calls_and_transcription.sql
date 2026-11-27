SET LOCAL search_path TO call_qa, pg_catalog;

CREATE TABLE operator (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    external_ref text UNIQUE,
    display_name text NOT NULL CHECK (btrim(display_name) <> ''),
    email text
);

CREATE TABLE call_recording (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    operator_id bigint NOT NULL REFERENCES operator,
    file_name text NOT NULL,
    audio_uri text NOT NULL UNIQUE,
    occurred_at timestamptz,
    region text,
    duration_ms bigint CHECK (duration_ms > 0),
    uploaded_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX call_recording_operator_idx ON call_recording (operator_id, uploaded_at DESC, id DESC);

CREATE TABLE pipeline_run (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    call_id bigint NOT NULL REFERENCES call_recording,
    requested_by text,
    status text NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'succeeded', 'failed')),
    stage text CHECK (stage IN ('asr', 'emotions', 'analysis', 'drafting')),
    created_at timestamptz NOT NULL DEFAULT now(),
    started_at timestamptz,
    finished_at timestamptz,
    error_message text,
    UNIQUE (id, call_id)
);

CREATE INDEX pipeline_run_call_idx ON pipeline_run (call_id, id DESC);
CREATE INDEX pipeline_run_queue_idx ON pipeline_run (id) WHERE status = 'queued';
CREATE UNIQUE INDEX pipeline_run_one_active_idx ON pipeline_run (call_id)
    WHERE status IN ('queued', 'running');

CREATE TABLE transcript (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    call_id bigint NOT NULL REFERENCES call_recording,
    asr_version text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (id, call_id)
);

CREATE TABLE utterance (
    transcript_id bigint NOT NULL REFERENCES transcript,
    ordinal integer NOT NULL CHECK (ordinal > 0),
    speaker text NOT NULL CHECK (speaker IN ('operator', 'customer', 'unknown')),
    PRIMARY KEY (transcript_id, ordinal)
);

CREATE TABLE sentence (
    transcript_id bigint NOT NULL,
    utterance_no integer NOT NULL,
    ordinal integer NOT NULL CHECK (ordinal > 0),
    body text NOT NULL CHECK (btrim(body) <> ''),
    PRIMARY KEY (transcript_id, utterance_no, ordinal),
    FOREIGN KEY (transcript_id, utterance_no) REFERENCES utterance
);

CREATE TABLE word (
    transcript_id bigint NOT NULL,
    ordinal integer NOT NULL CHECK (ordinal > 0),
    utterance_no integer NOT NULL,
    sentence_no integer NOT NULL,
    token text NOT NULL CHECK (btrim(token) <> ''),
    start_ms bigint NOT NULL CHECK (start_ms >= 0),
    end_ms bigint NOT NULL CHECK (end_ms > start_ms),
    confidence numeric CHECK (confidence BETWEEN 0 AND 1),
    PRIMARY KEY (transcript_id, ordinal),
    FOREIGN KEY (transcript_id, utterance_no, sentence_no) REFERENCES sentence
);

CREATE INDEX word_sentence_idx ON word (transcript_id, utterance_no, sentence_no, ordinal);

CREATE TABLE emotion_track (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    transcript_id bigint NOT NULL REFERENCES transcript,
    model_version text NOT NULL,
    UNIQUE (id, transcript_id)
);

CREATE TABLE emotion_span (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    track_id bigint NOT NULL REFERENCES emotion_track,
    speaker text NOT NULL CHECK (speaker IN ('operator', 'customer', 'unknown')),
    label text NOT NULL CHECK (btrim(label) <> ''),
    start_ms bigint NOT NULL CHECK (start_ms >= 0),
    end_ms bigint NOT NULL CHECK (end_ms > start_ms),
    intensity numeric CHECK (intensity BETWEEN 0 AND 1),
    confidence numeric CHECK (confidence BETWEEN 0 AND 1),
    UNIQUE (track_id, speaker, start_ms)
);
