-- Product review workspace. Existing ORM installations keep their call IDs.

SET LOCAL search_path TO public, pg_catalog;

CREATE TABLE IF NOT EXISTS calls (
	id VARCHAR(36) NOT NULL,
	agent_name VARCHAR(160) NOT NULL,
	customer_address VARCHAR(500),
	source_file VARCHAR(255),
	audio_key VARCHAR(700),
	duration_seconds FLOAT,
	processing_status VARCHAR(40) NOT NULL,
	processing_stage VARCHAR(80),
	processing_error TEXT,
	review_status VARCHAR(40) NOT NULL,
	priority_score INTEGER NOT NULL,
	priority_reasons JSON NOT NULL,
	model_report JSON,
	summary TEXT NOT NULL,
	final_feedback TEXT NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE NOT NULL,
	updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
	PRIMARY KEY (id)
);

CREATE TABLE IF NOT EXISTS tariff_offers (
	id VARCHAR(36) NOT NULL,
	code VARCHAR(80) NOT NULL,
	name VARCHAR(160) NOT NULL,
	speed VARCHAR(80) NOT NULL,
	price_from INTEGER NOT NULL,
	promo BOOLEAN NOT NULL,
	promo_terms TEXT NOT NULL,
	regular_price INTEGER,
	source_note VARCHAR(240) NOT NULL,
	is_active BOOLEAN NOT NULL,
	valid_from TIMESTAMP WITH TIME ZONE,
	valid_to TIMESTAMP WITH TIME ZONE,
	PRIMARY KEY (id)
);

CREATE UNIQUE INDEX IF NOT EXISTS ix_tariff_offers_code ON tariff_offers (code);

CREATE TABLE IF NOT EXISTS chat_messages (
	id VARCHAR(36) NOT NULL,
	call_id VARCHAR(36) NOT NULL,
	role VARCHAR(20) NOT NULL,
	content TEXT NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(call_id) REFERENCES calls (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_chat_messages_call_id ON chat_messages (call_id);

CREATE TABLE IF NOT EXISTS coverage_entries (
	id VARCHAR(36) NOT NULL,
	normalized_address VARCHAR(500) NOT NULL,
	tariff_code VARCHAR(80) NOT NULL,
	available BOOLEAN NOT NULL,
	technology VARCHAR(80),
	PRIMARY KEY (id),
	FOREIGN KEY(tariff_code) REFERENCES tariff_offers (code) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_coverage_entries_normalized_address ON coverage_entries (normalized_address);

CREATE INDEX IF NOT EXISTS ix_coverage_entries_tariff_code ON coverage_entries (tariff_code);

CREATE TABLE IF NOT EXISTS findings (
	id VARCHAR(36) NOT NULL,
	call_id VARCHAR(36) NOT NULL,
	category VARCHAR(50) NOT NULL,
	severity VARCHAR(20) NOT NULL,
	confidence FLOAT,
	title VARCHAR(240) NOT NULL,
	explanation TEXT NOT NULL,
	impact TEXT NOT NULL,
	suggestion TEXT NOT NULL,
	evidence_ids JSON NOT NULL,
	question_status VARCHAR(40),
	status VARCHAR(30) NOT NULL,
	manager_note TEXT NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(call_id) REFERENCES calls (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_findings_call_id ON findings (call_id);

CREATE TABLE IF NOT EXISTS transcript_segments (
	id VARCHAR(36) NOT NULL,
	call_id VARCHAR(36) NOT NULL,
	start_ms INTEGER NOT NULL,
	end_ms INTEGER NOT NULL,
	speaker VARCHAR(30) NOT NULL,
	text TEXT NOT NULL,
	emotion VARCHAR(40) NOT NULL,
	emotion_confidence FLOAT,
	audio_vote INTEGER,
	words JSON,
	asr_confidence FLOAT,
	PRIMARY KEY (id),
	FOREIGN KEY(call_id) REFERENCES calls (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_transcript_segments_call_id ON transcript_segments (call_id);

ALTER TABLE calls ADD COLUMN IF NOT EXISTS model_report json;

ALTER TABLE transcript_segments ADD COLUMN IF NOT EXISTS words json, ADD COLUMN IF NOT EXISTS audio_vote integer;

ALTER TABLE findings ALTER COLUMN confidence DROP NOT NULL;
