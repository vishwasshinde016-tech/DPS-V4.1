-- DPS V4 store on MySQL 8 (generated from src/dps/service/repo.py and db.py, same tables as
-- migrations/postgres/001_init.sql). Run once on the empty DPS database (for example `dps_store`), then set
--   DPS_DB_DSN=mysql+pymysql://<user>:<password>@<host>:<port>/dps_store?charset=utf8mb4
-- DPS does not create tables on MySQL: it checks they exist at start-up.
-- MySQL notes: JSON columns cannot have a DEFAULT (DPS always writes them), timestamps are DATETIME(6) in UTC,
-- the partial indexes of PostgreSQL / SQLite are plain indexes here.

CREATE TABLE dps_engine_fact (
	id VARCHAR(36) NOT NULL, 
	job_id VARCHAR(36) NOT NULL, 
	revision INTEGER NOT NULL, 
	cp_id VARCHAR(64), 
	fact_kind VARCHAR(16) NOT NULL, 
	item_key VARCHAR(64) NOT NULL, 
	category VARCHAR(32), 
	taxonomy_code VARCHAR(64), 
	clause VARCHAR(64), 
	metric_code VARCHAR(64), 
	operator VARCHAR(8), 
	num_value NUMERIC(38, 6), 
	str_value VARCHAR(2000), 
	unit VARCHAR(32), 
	scale VARCHAR(16), 
	currency VARCHAR(8), 
	as_of_date DATE, 
	effective_from DATE, 
	effective_to DATE, 
	frequency VARCHAR(16), 
	condition_expression VARCHAR(2000), 
	covenant_master_id VARCHAR(36), 
	match_score NUMERIC(5, 4), 
	document_version_id VARCHAR(36) NOT NULL, 
	page_no INTEGER, 
	bbox VARCHAR(64), 
	locator_source VARCHAR(16), 
	quote VARCHAR(2000) NOT NULL, 
	state VARCHAR(24) NOT NULL, 
	stage VARCHAR(16) NOT NULL, 
	reasons_json VARCHAR(1000), 
	detail_uri VARCHAR(512), 
	review_status VARCHAR(16) NOT NULL, 
	corrected_json VARCHAR(4000), 
	reviewed_by VARCHAR(50), 
	reviewed_at DATETIME, 
	created_date DATETIME NOT NULL, 
	created_by VARCHAR(50) NOT NULL, 
	modified_date DATETIME NOT NULL, 
	modified_by VARCHAR(50) NOT NULL, 
	version VARCHAR(36) NOT NULL, 
	PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE dps_engine_job (
	id VARCHAR(36) NOT NULL, 
	cp_id VARCHAR(64), 
	workflow VARCHAR(16) NOT NULL, 
	priority VARCHAR(16) NOT NULL, 
	state VARCHAR(16) NOT NULL, 
	stage VARCHAR(32), 
	single_flight_key VARCHAR(128) NOT NULL, 
	idempotency_key VARCHAR(128) NOT NULL, 
	request_sha256 VARCHAR(64), 
	document_version_ids VARCHAR(2000) NOT NULL, 
	as_of_date DATE, 
	cycle_name VARCHAR(64), 
	spec_version VARCHAR(32) NOT NULL, 
	parse_run_id VARCHAR(64), 
	parse_fingerprint VARCHAR(128), 
	reused_from_job_id VARCHAR(36), 
	result_revision INTEGER NOT NULL, 
	result_uri VARCHAR(512), 
	counts_json VARCHAR(2000), 
	timings_json VARCHAR(4000), 
	attempt INTEGER NOT NULL, 
	lease_until DATETIME, 
	worker_id VARCHAR(64), 
	error_code VARCHAR(64), 
	error_detail VARCHAR(2000), 
	created_date DATETIME NOT NULL, 
	created_by VARCHAR(50) NOT NULL, 
	modified_date DATETIME NOT NULL, 
	modified_by VARCHAR(50) NOT NULL, 
	version VARCHAR(36) NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (idempotency_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
CREATE UNIQUE INDEX uk_dps_job_active_flight_sqlite ON dps_engine_job (single_flight_key);

CREATE TABLE cov_dps_job (
	dps_job_id VARCHAR(36) NOT NULL, 
	cts_job_id VARCHAR(64) NOT NULL, 
	cp_id VARCHAR(64) NOT NULL, 
	doc_sha256 CHAR(64) NOT NULL, 
	file_path TEXT NOT NULL, 
	file_size_bytes BIGINT NOT NULL, 
	page_count INTEGER NOT NULL DEFAULT '0', 
	doc_type VARCHAR(32) NOT NULL DEFAULT 'UNKNOWN', 
	lane VARCHAR(16) NOT NULL DEFAULT 'SINGLE', 
	priority INTEGER NOT NULL DEFAULT '100', 
	status VARCHAR(24) NOT NULL, 
	lease_owner VARCHAR(128), 
	lease_token VARCHAR(36), 
	lease_expires_at DATETIME(6), 
	parser_engine_used VARCHAR(24), 
	parser_code_sha CHAR(64), 
	udr_schema_ver VARCHAR(32), 
	progress_pct SMALLINT NOT NULL DEFAULT '0', 
	stage_detail VARCHAR(160), 
	error_code VARCHAR(48), 
	error_message TEXT, 
	metrics_json JSON NOT NULL, 
	created_at DATETIME(6) NOT NULL, 
	started_at DATETIME(6), 
	finished_at DATETIME(6), 
	updated_at DATETIME(6) NOT NULL, 
	PRIMARY KEY (dps_job_id), 
	CONSTRAINT ck_dps_job_size CHECK (file_size_bytes >= 0), 
	CONSTRAINT ck_dps_job_pct CHECK (progress_pct BETWEEN 0 AND 100), 
	UNIQUE (cts_job_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
CREATE INDEX idx_dps_job_cp_time ON cov_dps_job (cp_id, created_at DESC);
CREATE INDEX idx_dps_job_lease ON cov_dps_job (lease_expires_at);
CREATE INDEX idx_dps_job_queue ON cov_dps_job (status, priority DESC, created_at);

CREATE TABLE dps_auth_token (
	service_name VARCHAR(64) NOT NULL, 
	access_token_enc TEXT NOT NULL, 
	expires_at DATETIME(6) NOT NULL, 
	refresh_token_enc TEXT, 
	refresh_expires_at DATETIME(6), 
	auth_blocked_until DATETIME(6), 
	updated_at DATETIME(6) NOT NULL, 
	PRIMARY KEY (service_name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE dps_cascade_calibration (
	calibration_id VARCHAR(64) NOT NULL, 
	logprob_threshold NUMERIC(6, 4) NOT NULL, 
	alpha_risk_bound NUMERIC(4, 3) NOT NULL DEFAULT '0.010', 
	dev_sample_size INTEGER NOT NULL, 
	calibrated_at DATETIME(6) NOT NULL, 
	params_json JSON NOT NULL, 
	PRIMARY KEY (calibration_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE dps_rate_bucket (
	provider_key VARCHAR(64) NOT NULL, 
	rpm_limit INTEGER NOT NULL, 
	tpm_limit INTEGER NOT NULL, 
	tokens_remaining BIGINT NOT NULL, 
	reqs_remaining INTEGER NOT NULL, 
	window_reset_at DATETIME(6) NOT NULL, 
	cooldown_until DATETIME(6), 
	consecutive_429 INTEGER NOT NULL DEFAULT '0', 
	updated_at DATETIME(6) NOT NULL, 
	PRIMARY KEY (provider_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE cov_dps_evidence (
	evidence_id VARCHAR(36) NOT NULL, 
	dps_job_id VARCHAR(36) NOT NULL, 
	cts_job_id VARCHAR(64) NOT NULL, 
	cp_id VARCHAR(64) NOT NULL, 
	dps_key CHAR(32) NOT NULL, 
	payload_json JSON NOT NULL, 
	schema_version VARCHAR(16) NOT NULL DEFAULT 'ev.v3', 
	created_at DATETIME(6) NOT NULL, 
	PRIMARY KEY (evidence_id), 
	CONSTRAINT uq_dps_evidence_job_key UNIQUE (cts_job_id, dps_key), 
	FOREIGN KEY(dps_job_id) REFERENCES cov_dps_job (dps_job_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
CREATE INDEX idx_dps_evidence_cp_key ON cov_dps_evidence (cp_id, dps_key);

CREATE TABLE dps_retry (
	outbox_id BIGINT NOT NULL AUTO_INCREMENT, 
	dps_job_id VARCHAR(36) NOT NULL, 
	cts_job_id VARCHAR(64) NOT NULL, 
	cp_id VARCHAR(64) NOT NULL, 
	lease_token VARCHAR(36) NOT NULL, 
	endpoint_kind VARCHAR(24) NOT NULL, 
	batch_index INTEGER NOT NULL, 
	payload_json JSON NOT NULL, 
	state VARCHAR(16) NOT NULL DEFAULT 'PENDING', 
	attempt_count SMALLINT NOT NULL DEFAULT '0', 
	next_attempt_at DATETIME(6) NOT NULL, 
	last_http_status INTEGER, 
	last_error TEXT, 
	acked_at DATETIME(6), 
	PRIMARY KEY (outbox_id), 
	CONSTRAINT uq_dps_retry_batch UNIQUE (dps_job_id, endpoint_kind, batch_index), 
	FOREIGN KEY(dps_job_id) REFERENCES cov_dps_job (dps_job_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
CREATE INDEX idx_dps_retry_due ON dps_retry (next_attempt_at);

CREATE TABLE okf_deal_graph (
	cp_id VARCHAR(64) NOT NULL, 
	okf_version VARCHAR(8) NOT NULL DEFAULT '0.3', 
	latest_dps_job_id VARCHAR(36) NOT NULL, 
	graph_json JSON NOT NULL, 
	graph_sha256 CHAR(64) NOT NULL, 
	updated_at DATETIME(6) NOT NULL, 
	PRIMARY KEY (cp_id), 
	FOREIGN KEY(latest_dps_job_id) REFERENCES cov_dps_job (dps_job_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE cov_dps_fact (
	fact_id VARCHAR(36) NOT NULL, 
	dps_job_id VARCHAR(36) NOT NULL, 
	evidence_id VARCHAR(36) NOT NULL, 
	dps_key CHAR(32) NOT NULL, 
	fact_index INTEGER NOT NULL, 
	category VARCHAR(24) NOT NULL, 
	cts_target VARCHAR(24) NOT NULL, 
	cts_item_json JSON NOT NULL, 
	tier_resolved_by VARCHAR(24) NOT NULL, 
	needs_check BOOL NOT NULL DEFAULT false, 
	r_status VARCHAR(12) NOT NULL, 
	confidence NUMERIC(4, 3) NOT NULL, 
	created_at DATETIME(6) NOT NULL, 
	PRIMARY KEY (fact_id), 
	CONSTRAINT uq_dps_fact_job_key UNIQUE (dps_job_id, dps_key), 
	CONSTRAINT ck_dps_fact_conf CHECK (confidence BETWEEN 0.0 AND 1.0), 
	FOREIGN KEY(dps_job_id) REFERENCES cov_dps_job (dps_job_id) ON DELETE CASCADE, 
	FOREIGN KEY(evidence_id) REFERENCES cov_dps_evidence (evidence_id) ON DELETE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
