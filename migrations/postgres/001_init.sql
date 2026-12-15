-- DPS V3 unified store, PostgreSQL 15+ (spec section 4.1). Generated from src/dps_v2/service/repo.py;
-- tests/contract/test_repo_schema.py checks this file against it.

CREATE TABLE cov_dps_job (
	dps_job_id UUID NOT NULL, 
	cts_job_id VARCHAR(64) NOT NULL, 
	cp_id VARCHAR(64) NOT NULL, 
	doc_sha256 VARCHAR(64) NOT NULL, 
	file_path TEXT NOT NULL, 
	file_size_bytes BIGINT NOT NULL, 
	page_count INTEGER NOT NULL, 
	doc_type VARCHAR(32) NOT NULL, 
	lane VARCHAR(16) NOT NULL, 
	priority INTEGER NOT NULL, 
	status VARCHAR(24) NOT NULL, 
	lease_owner VARCHAR(128), 
	lease_token UUID, 
	lease_expires_at TIMESTAMP WITH TIME ZONE, 
	parser_engine_used VARCHAR(24), 
	parser_code_sha VARCHAR(64), 
	udr_schema_ver VARCHAR(32), 
	progress_pct SMALLINT NOT NULL, 
	stage_detail VARCHAR(160), 
	error_code VARCHAR(48), 
	error_message TEXT, 
	metrics_json JSONB NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	started_at TIMESTAMP WITH TIME ZONE, 
	finished_at TIMESTAMP WITH TIME ZONE, 
	updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (dps_job_id), 
	CONSTRAINT ck_dps_job_size CHECK (file_size_bytes >= 0), 
	CONSTRAINT ck_dps_job_pct CHECK (progress_pct BETWEEN 0 AND 100), 
	UNIQUE (cts_job_id)
);

CREATE INDEX idx_dps_job_cp_time ON cov_dps_job (cp_id, created_at DESC);

CREATE INDEX idx_dps_job_lease ON cov_dps_job (lease_expires_at) WHERE status IN ('PARSING', 'EXTRACTING', 'VERIFYING', 'DELIVERING');

CREATE INDEX idx_dps_job_queue ON cov_dps_job (status, priority DESC, created_at) WHERE status IN ('QUEUED', 'DELIVERING');

CREATE TABLE dps_auth_token (
	service_name VARCHAR(64) NOT NULL, 
	access_token_enc TEXT NOT NULL, 
	expires_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	refresh_token_enc TEXT, 
	refresh_expires_at TIMESTAMP WITH TIME ZONE, 
	auth_blocked_until TIMESTAMP WITH TIME ZONE, 
	updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (service_name)
);

CREATE TABLE dps_cascade_calibration (
	calibration_id VARCHAR(64) NOT NULL, 
	logprob_threshold NUMERIC(6, 4) NOT NULL, 
	alpha_risk_bound NUMERIC(4, 3) NOT NULL, 
	dev_sample_size INTEGER NOT NULL, 
	calibrated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	params_json JSONB NOT NULL, 
	PRIMARY KEY (calibration_id)
);

CREATE TABLE dps_rate_bucket (
	provider_key VARCHAR(64) NOT NULL, 
	rpm_limit INTEGER NOT NULL, 
	tpm_limit INTEGER NOT NULL, 
	tokens_remaining BIGINT NOT NULL, 
	reqs_remaining INTEGER NOT NULL, 
	window_reset_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	cooldown_until TIMESTAMP WITH TIME ZONE, 
	consecutive_429 INTEGER NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (provider_key)
);

CREATE TABLE cov_dps_evidence (
	evidence_id UUID NOT NULL, 
	dps_job_id UUID NOT NULL, 
	cts_job_id VARCHAR(64) NOT NULL, 
	cp_id VARCHAR(64) NOT NULL, 
	dps_key VARCHAR(32) NOT NULL, 
	payload_json JSONB NOT NULL, 
	schema_version VARCHAR(16) NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (evidence_id), 
	CONSTRAINT uq_dps_evidence_job_key UNIQUE (cts_job_id, dps_key), 
	FOREIGN KEY(dps_job_id) REFERENCES cov_dps_job (dps_job_id) ON DELETE CASCADE
);

CREATE INDEX idx_dps_evidence_cp_key ON cov_dps_evidence (cp_id, dps_key);

CREATE TABLE dps_retry (
	outbox_id BIGSERIAL NOT NULL, 
	dps_job_id UUID NOT NULL, 
	cts_job_id VARCHAR(64) NOT NULL, 
	cp_id VARCHAR(64) NOT NULL, 
	lease_token UUID NOT NULL, 
	endpoint_kind VARCHAR(24) NOT NULL, 
	batch_index INTEGER NOT NULL, 
	payload_json JSONB NOT NULL, 
	state VARCHAR(16) NOT NULL, 
	attempt_count SMALLINT NOT NULL, 
	next_attempt_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	last_http_status INTEGER, 
	last_error TEXT, 
	acked_at TIMESTAMP WITH TIME ZONE, 
	PRIMARY KEY (outbox_id), 
	CONSTRAINT uq_dps_retry_batch UNIQUE (dps_job_id, endpoint_kind, batch_index), 
	FOREIGN KEY(dps_job_id) REFERENCES cov_dps_job (dps_job_id) ON DELETE CASCADE
);

CREATE INDEX idx_dps_retry_due ON dps_retry (next_attempt_at) WHERE state = 'PENDING';

CREATE TABLE okf_deal_graph (
	cp_id VARCHAR(64) NOT NULL, 
	okf_version VARCHAR(8) NOT NULL, 
	latest_dps_job_id UUID NOT NULL, 
	graph_json JSONB NOT NULL, 
	graph_sha256 VARCHAR(64) NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (cp_id), 
	FOREIGN KEY(latest_dps_job_id) REFERENCES cov_dps_job (dps_job_id)
);

CREATE TABLE cov_dps_fact (
	fact_id UUID NOT NULL, 
	dps_job_id UUID NOT NULL, 
	evidence_id UUID NOT NULL, 
	dps_key VARCHAR(32) NOT NULL, 
	fact_index INTEGER NOT NULL, 
	category VARCHAR(24) NOT NULL, 
	cts_target VARCHAR(24) NOT NULL, 
	cts_item_json JSONB NOT NULL, 
	tier_resolved_by VARCHAR(24) NOT NULL, 
	needs_check BOOLEAN NOT NULL, 
	r_status VARCHAR(12) NOT NULL, 
	confidence NUMERIC(4, 3) NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (fact_id), 
	CONSTRAINT uq_dps_fact_job_key UNIQUE (dps_job_id, dps_key), 
	CONSTRAINT ck_dps_fact_conf CHECK (confidence BETWEEN 0.0 AND 1.0), 
	FOREIGN KEY(dps_job_id) REFERENCES cov_dps_job (dps_job_id) ON DELETE CASCADE, 
	FOREIGN KEY(evidence_id) REFERENCES cov_dps_evidence (evidence_id) ON DELETE RESTRICT
);
