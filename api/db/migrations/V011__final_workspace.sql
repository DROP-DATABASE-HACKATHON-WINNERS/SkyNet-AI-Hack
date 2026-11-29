CREATE SCHEMA IF NOT EXISTS final_ws;
REVOKE ALL ON SCHEMA final_ws FROM PUBLIC;

CREATE TABLE final_ws.recording (
    id text PRIMARY KEY,
    operator_id text,
    operator_name text,
    title text NOT NULL,
    revision bigint NOT NULL DEFAULT 0 CHECK (revision >= 0),
    result_version bigint NOT NULL DEFAULT 0 CHECK (result_version >= 0),
    result_key text,
    clarification text,
    initial_asr_queued boolean NOT NULL DEFAULT false,
    CHECK ((operator_id IS NULL) = (operator_name IS NULL)),
    CHECK (operator_id IS NULL OR operator_id ~ '^[A-Za-z0-9_-]{1,64}$'),
    CHECK (operator_name IS NULL OR length(btrim(operator_name)) BETWEEN 1 AND 120)
);
CREATE INDEX final_ws_recording_operator ON final_ws.recording(operator_id, id);

-- pending is the queue state; running jobs are leased by the worker.
CREATE TABLE final_ws.action (
    id text PRIMARY KEY,
    recording_id text NOT NULL REFERENCES final_ws.recording(id),
    kind text NOT NULL CHECK (kind IN ('rerun', 'policy')),
    stage text NOT NULL CHECK (stage IN ('asr', 'emotions', 'analysis', 'summary', 'feedback', 'policy')),
    status text NOT NULL CHECK (status IN ('pending', 'running', 'succeeded', 'failed')),
    snapshot_id text,
    lease_until timestamptz,
    attempt integer NOT NULL DEFAULT 0 CHECK (attempt >= 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    error text,
    ordinal bigserial UNIQUE,
    CHECK ((kind = 'policy') = (stage = 'policy')),
    CHECK (kind <> 'policy' OR status = 'pending')
);
CREATE INDEX final_ws_action_queue ON final_ws.action(status, created_at);
CREATE INDEX final_ws_action_recording ON final_ws.action(recording_id, ordinal);

CREATE TABLE final_ws.decision (
    recording_id text NOT NULL REFERENCES final_ws.recording(id),
    result_version bigint NOT NULL,
    finding_id text NOT NULL,
    decision text NOT NULL CHECK (decision IN ('accept', 'edit', 'reject')),
    body text,
    PRIMARY KEY (recording_id, result_version, finding_id),
    CHECK (decision <> 'edit' OR length(btrim(body)) > 0 AND body IS NOT NULL)
);

CREATE TABLE final_ws.message (
    ordinal bigserial PRIMARY KEY,
    id text NOT NULL UNIQUE,
    recording_id text NOT NULL REFERENCES final_ws.recording(id),
    role text NOT NULL CHECK (role IN ('user', 'assistant')),
    body text NOT NULL CHECK (length(body) BETWEEN 1 AND 4000),
    operator_id text,
    operator_name text
);
CREATE INDEX final_ws_message_recording ON final_ws.message(recording_id, ordinal);

-- One request namespace across ALL mutation endpoints of a recording.
CREATE TABLE final_ws.request (
    recording_id text NOT NULL REFERENCES final_ws.recording(id),
    request_id text NOT NULL CHECK (length(request_id) BETWEEN 1 AND 100),
    payload_hash text NOT NULL,
    PRIMARY KEY (recording_id, request_id)
);

CREATE TABLE final_ws.decision_history (
    ordinal bigserial PRIMARY KEY,
    recording_id text NOT NULL REFERENCES final_ws.recording(id),
    result_version bigint NOT NULL,
    finding_id text NOT NULL,
    decision text NOT NULL CHECK (decision IN ('accept', 'edit', 'reject')),
    body text
);
CREATE INDEX final_ws_decision_history_recording
    ON final_ws.decision_history(recording_id, ordinal);

-- Proposals are local review material, NEVER a published/global policy or a job.
CREATE TABLE final_ws.policy_proposal (
    action_id text PRIMARY KEY REFERENCES final_ws.action(id),
    body text NOT NULL CHECK (length(body) BETWEEN 1 AND 4000)
);

REVOKE ALL ON ALL TABLES IN SCHEMA final_ws FROM PUBLIC;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA final_ws FROM PUBLIC;
