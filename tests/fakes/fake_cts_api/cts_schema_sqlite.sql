-- Real CTS schema (cov_monitoring + cov_users), converted to SQLite by scripts/cts_schema_from_dump.py.
-- Schema only: no rows, no host names. CHECK constraints kept as in MySQL.

CREATE TABLE `cov_applied_covenant` (
  `id` varchar(36) NOT NULL,
  `cp_id` varchar(64) NOT NULL,
  `covenant_master_id` varchar(36) NOT NULL,
  `frequency` varchar(16) NOT NULL,
  `cron_expression` varchar(64) DEFAULT NULL,
  `start_date` date NOT NULL,
  `end_date` date DEFAULT NULL,
  `status` varchar(16) NOT NULL,
  `snapshot_json` varchar(4000) NOT NULL,
  `condition_expression` varchar(2000) DEFAULT NULL,
  `condition_type` varchar(16) DEFAULT NULL,
  `classification` varchar(16) DEFAULT NULL,
  `threshold_source` varchar(16) NOT NULL,
  `created_date` datetime NOT NULL,
  `created_by` varchar(50) NOT NULL,
  `modified_date` datetime NOT NULL,
  `modified_by` varchar(50) NOT NULL,
  `version` varchar(36) NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE (`cp_id`,`covenant_master_id`),
  CONSTRAINT `fk_applied_covenant_master` FOREIGN KEY (`covenant_master_id`) REFERENCES `cov_covenant_master` (`id`),
  CONSTRAINT `ck_applied_classification` CHECK ((`classification` in ('external','internal'))),
  CONSTRAINT `ck_applied_condition_type` CHECK ((`condition_type` in ('precedent','subsequent'))),
  CONSTRAINT `ck_applied_frequency` CHECK ((`frequency` in ('daily','weekly','monthly','quarterly','yearly','custom'))),
  CONSTRAINT `ck_applied_status` CHECK ((`status` in ('active','suspended','expired'))),
  CONSTRAINT `ck_applied_threshold_source` CHECK ((`threshold_source` in ('master','user','ml')))
);

CREATE TABLE `cov_applied_covenant_audit` (
  `id` varchar(36) NOT NULL,
  `applied_covenant_id` varchar(36) NOT NULL,
  `change_type` varchar(32) NOT NULL,
  `old_value` varchar(128) DEFAULT NULL,
  `new_value` varchar(128) DEFAULT NULL,
  `changed_date` datetime NOT NULL,
  `changed_by` varchar(50) NOT NULL,
  PRIMARY KEY (`id`),
  CONSTRAINT `fk_applied_audit` FOREIGN KEY (`applied_covenant_id`) REFERENCES `cov_applied_covenant` (`id`),
  CONSTRAINT `ck_applied_audit_type` CHECK ((`change_type` in ('frequency','cron','status')))
);

CREATE TABLE `cov_assessment` (
  `id` varchar(36) NOT NULL,
  `applied_covenant_id` varchar(36) NOT NULL,
  `scheduled_at` datetime NOT NULL,
  `executed_at` datetime DEFAULT NULL,
  `data_snapshot_json` varchar(4000) NOT NULL,
  `evaluated_expression` varchar(2000) DEFAULT NULL,
  `condition_expression` varchar(2000) DEFAULT NULL,
  `computed_value` varchar(2000) DEFAULT NULL,
  `computed_value_type` varchar(64) DEFAULT NULL,
  `result` varchar(24) NOT NULL,
  `error_message` varchar(2000) DEFAULT NULL,
  `assessment_note` varchar(2000) DEFAULT NULL,
  `workflow_instance_id` varchar(128) DEFAULT NULL,
  `workflow_error` varchar(500) DEFAULT NULL,
  `triggered_by` varchar(16) NOT NULL,
  `triggered_by_user` varchar(50) DEFAULT NULL,
  `status` varchar(16) NOT NULL,
  `created_date` datetime NOT NULL,
  `created_by` varchar(50) NOT NULL,
  `modified_date` datetime NOT NULL,
  `modified_by` varchar(50) NOT NULL,
  `version` varchar(36) NOT NULL,
  PRIMARY KEY (`id`),
  CONSTRAINT `fk_assessment_applied` FOREIGN KEY (`applied_covenant_id`) REFERENCES `cov_applied_covenant` (`id`),
  CONSTRAINT `ck_assessment_result` CHECK ((`result` in ('compliant','breached','na','error','pending_review'))),
  CONSTRAINT `ck_assessment_status` CHECK ((`status` in ('pending','in_progress','completed','pending_manual'))),
  CONSTRAINT `ck_assessment_triggered` CHECK ((`triggered_by` in ('scheduled','manual')))
);

CREATE TABLE `cov_assessment_threshold` (
  `id` varchar(36) NOT NULL,
  `assessment_id` varchar(36) NOT NULL,
  `ordinal` int NOT NULL,
  `measure` varchar(512) NOT NULL,
  `operator` varchar(8) NOT NULL,
  `threshold_value` varchar(512) NOT NULL,
  `actual_value` varchar(512) DEFAULT NULL,
  `value_type` varchar(16) NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE (`assessment_id`,`ordinal`),
  CONSTRAINT `fk_assessment_threshold_assmt` FOREIGN KEY (`assessment_id`) REFERENCES `cov_assessment` (`id`),
  CONSTRAINT `ck_assessment_threshold_type` CHECK ((`value_type` in ('number','string','boolean','date')))
);

CREATE TABLE `cov_borrower_cp_data` (
  `id` varchar(36) DEFAULT NULL,
  `BORROWER_ID` varchar(100) DEFAULT NULL,
  `BORROWER_NAME` varchar(255) DEFAULT NULL,
  `CP_ID` varchar(64) DEFAULT NULL,
  `BUSINESS_SEGMENT` varchar(500) DEFAULT NULL,
  `SECTOR` varchar(500) DEFAULT NULL,
  `PURPOSE` varchar(4000) DEFAULT NULL,
  `APPROVAL_STATUS` varchar(16) DEFAULT NULL,
  `PARENT_CP_id` varchar(64) DEFAULT NULL
);

CREATE TABLE `cov_compliance_certificate` (
  `id` varchar(36) NOT NULL,
  `cp_id` varchar(64) NOT NULL,
  `file_id` varchar(128) NOT NULL,
  `file_name` varchar(260) NOT NULL,
  `uploaded_by` varchar(50) NOT NULL,
  `uploaded_at` datetime NOT NULL,
  PRIMARY KEY (`id`)
);

CREATE TABLE `cov_covenant_attachment` (
  `id` varchar(36) NOT NULL,
  `cp_id` varchar(64) NOT NULL,
  `applied_covenant_id` varchar(36) NOT NULL,
  `file_id` varchar(128) NOT NULL,
  `file_name` varchar(260) NOT NULL,
  `uploaded_by` varchar(50) NOT NULL,
  `uploaded_at` datetime NOT NULL,
  PRIMARY KEY (`id`)
);

CREATE TABLE `cov_covenant_disposition` (
  `id` varchar(36) NOT NULL,
  `cp_id` varchar(64) NOT NULL,
  `applied_covenant_id` varchar(36) NOT NULL,
  `assessment_id` varchar(36) DEFAULT NULL,
  `status` varchar(16) NOT NULL,
  `extension_date` date DEFAULT NULL,
  `status_source` varchar(16) NOT NULL,
  `note` varchar(1000) DEFAULT NULL,
  `created_date` datetime NOT NULL,
  `created_by` varchar(50) NOT NULL,
  `modified_date` datetime NOT NULL,
  `modified_by` varchar(50) NOT NULL,
  `version` varchar(36) NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE (`cp_id`,`applied_covenant_id`),
  CONSTRAINT `ck_covenant_disposition_ext` CHECK (((`status` <> 'extension') or (`extension_date` is not null))),
  CONSTRAINT `ck_covenant_disposition_source` CHECK ((`status_source` in ('system','user','ai'))),
  CONSTRAINT `ck_covenant_disposition_status` CHECK ((`status` in ('complied','breached','waiver','extension')))
);

CREATE TABLE `cov_covenant_master` (
  `id` varchar(36) NOT NULL,
  `name` varchar(255) NOT NULL,
  `category` varchar(32) NOT NULL,
  `description` text,
  `business_segments` varchar(2000) NOT NULL,
  `condition_expression` text,
  `referenced_measures` text,
  `islamic_banking` INTEGER DEFAULT NULL,
  `industries` text,
  `countries_of_risk` text,
  `countries_of_incorporation` text,
  `credit_proposal_types` text,
  `legal_entity_types` text,
  `facility_types` text,
  `collateral_types` text,
  `assessment_type` varchar(16) DEFAULT NULL,
  `default_frequency` varchar(16) NOT NULL,
  `default_cron` varchar(64) DEFAULT NULL,
  `is_custom` INTEGER NOT NULL,
  `owner_cp_id` varchar(64) DEFAULT NULL,
  `active` INTEGER NOT NULL,
  `created_date` datetime NOT NULL,
  `created_by` varchar(50) NOT NULL,
  `modified_date` datetime NOT NULL,
  `modified_by` varchar(50) NOT NULL,
  `version` varchar(36) NOT NULL,
  PRIMARY KEY (`id`),
  CONSTRAINT `ck_covenant_assessment_type` CHECK ((`assessment_type` in ('auto','manual'))),
  CONSTRAINT `ck_covenant_master_cat` CHECK ((`category` in ('financial','non_financial')))
);

CREATE TABLE `cov_covenant_recommendation` (
  `id` varchar(36) NOT NULL,
  `cp_id` varchar(64) NOT NULL,
  `covenant_master_id` varchar(36) NOT NULL,
  `match_reason` varchar(500) DEFAULT NULL,
  `status` varchar(16) NOT NULL,
  `created_date` datetime NOT NULL,
  `modified_date` datetime NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE (`cp_id`,`covenant_master_id`),
  CONSTRAINT `fk_recommendation_master` FOREIGN KEY (`covenant_master_id`) REFERENCES `cov_covenant_master` (`id`),
  CONSTRAINT `ck_recommendation_status` CHECK ((`status` in ('suggested','accepted','rejected','manual_add')))
);

CREATE TABLE `cov_covenant_status_audit` (
  `id` varchar(36) NOT NULL,
  `cp_id` varchar(64) NOT NULL,
  `applied_covenant_id` varchar(36) NOT NULL,
  `assessment_id` varchar(36) DEFAULT NULL,
  `old_status` varchar(16) DEFAULT NULL,
  `new_status` varchar(16) NOT NULL,
  `old_extension_date` date DEFAULT NULL,
  `new_extension_date` date DEFAULT NULL,
  `source` varchar(16) NOT NULL,
  `rationale` varchar(512) DEFAULT NULL,
  `changed_by` varchar(50) NOT NULL,
  `changed_date` datetime NOT NULL,
  PRIMARY KEY (`id`),
  CONSTRAINT `ck_covenant_status_audit_new` CHECK ((`new_status` in ('complied','breached','waiver','extension'))),
  CONSTRAINT `ck_covenant_status_audit_source` CHECK ((`source` in ('system','user','ai')))
);

CREATE TABLE `cov_credit_proposal_cache` (
  `cp_id` varchar(64) NOT NULL,
  `business_segment` varchar(64) DEFAULT NULL,
  `sector` varchar(64) DEFAULT NULL,
  `attributes_json` varchar(4000) NOT NULL,
  `fetched_at` datetime NOT NULL,
  `obligor_id` varchar(64) DEFAULT NULL,
  `parent_cp_id` varchar(64) DEFAULT NULL,
  `rm_user_id` varchar(64) DEFAULT NULL,
  `wrm_user_id` varchar(64) DEFAULT NULL,
  PRIMARY KEY (`cp_id`)
);

CREATE TABLE `cov_data_source` (
  `id` varchar(36) NOT NULL,
  `name` varchar(255) NOT NULL,
  `type` varchar(16) NOT NULL,
  `description` varchar(2000) DEFAULT NULL,
  `connection_config_json` varchar(2000) NOT NULL,
  `active` INTEGER NOT NULL,
  `created_date` datetime NOT NULL,
  `created_by` varchar(50) NOT NULL,
  `modified_date` datetime NOT NULL,
  `modified_by` varchar(50) NOT NULL,
  `version` varchar(36) NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE (`name`),
  CONSTRAINT `ck_data_source_type` CHECK ((`type` in ('rest','mssql')))
);

CREATE TABLE `cov_data_source_table` (
  `id` varchar(36) NOT NULL,
  `data_source_id` varchar(36) NOT NULL,
  `name` varchar(255) NOT NULL,
  `schema_name` varchar(128) DEFAULT NULL,
  `table_name` varchar(128) NOT NULL,
  `entity_key_column` varchar(128) NOT NULL,
  `as_of_column` varchar(128) NOT NULL,
  `table_layout` varchar(16) NOT NULL,
  `code_column` varchar(128) DEFAULT NULL,
  `value_column` varchar(128) DEFAULT NULL,
  `active` INTEGER NOT NULL,
  `created_date` datetime NOT NULL,
  `created_by` varchar(50) NOT NULL,
  `modified_date` datetime NOT NULL,
  `modified_by` varchar(50) NOT NULL,
  `version` varchar(36) NOT NULL,
  `entity_key_level` varchar(16) NOT NULL DEFAULT 'cp_id',
  PRIMARY KEY (`id`),
  UNIQUE (`data_source_id`,`name`),
  CONSTRAINT `fk_dst_data_source` FOREIGN KEY (`data_source_id`) REFERENCES `cov_data_source` (`id`),
  CONSTRAINT `ck_dst_entity_key_level` CHECK ((`entity_key_level` in ('cp_id','obligor_id'))),
  CONSTRAINT `ck_dst_layout` CHECK ((`table_layout` in ('columnar','key_value')))
);

CREATE TABLE `cov_document_upload` (
  `id` varchar(36) NOT NULL,
  `cp_id` varchar(64) NOT NULL,
  `covenant_id` varchar(36) DEFAULT NULL,
  `document_version_id` varchar(36) NOT NULL,
  `file_name` varchar(260) NOT NULL,
  `content_type` varchar(128) NOT NULL,
  `file_size_bytes` bigint NOT NULL,
  `sha256` varchar(64) NOT NULL,
  `object_key` varchar(512) NOT NULL,
  `storage_path` varchar(1200) NOT NULL,
  `metadata_json` varchar(4000) NOT NULL,
  `receipt_timestamp` datetime NOT NULL,
  `accepted` INTEGER NOT NULL,
  `uploaded_by` varchar(50) NOT NULL,
  `uploaded_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE (`document_version_id`),
  UNIQUE (`object_key`)
);

CREATE TABLE `cov_expression_change_log` (
  `id` varchar(36) NOT NULL,
  `covenant_id` varchar(36) NOT NULL,
  `old_expression` varchar(2000) DEFAULT NULL,
  `new_expression` varchar(2000) NOT NULL,
  `changed_date` datetime NOT NULL,
  `changed_by` varchar(50) NOT NULL,
  PRIMARY KEY (`id`),
  CONSTRAINT `fk_change_log_covenant` FOREIGN KEY (`covenant_id`) REFERENCES `cov_covenant_master` (`id`)
);

CREATE TABLE `cov_ingestion_state` (
  `id` varchar(36) NOT NULL,
  `data_source_table_id` varchar(36) NOT NULL,
  `entity_key` varchar(128) NOT NULL,
  `staged_as_of` date DEFAULT NULL,
  `staged_ingested_at` datetime DEFAULT NULL,
  `source_changed_at` datetime DEFAULT NULL,
  `next_eligible_at` datetime DEFAULT NULL,
  `last_status` varchar(16) NOT NULL,
  `created_date` datetime NOT NULL,
  `created_by` varchar(50) NOT NULL,
  `modified_date` datetime NOT NULL,
  `modified_by` varchar(50) NOT NULL,
  `version` varchar(36) NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE (`data_source_table_id`,`entity_key`),
  CONSTRAINT `fk_ingestion_state_dst` FOREIGN KEY (`data_source_table_id`) REFERENCES `cov_data_source_table` (`id`),
  CONSTRAINT `ck_ingestion_state_status` CHECK ((`last_status` in ('ok','skipped','failed')))
);

CREATE TABLE `cov_measure` (
  `id` varchar(36) NOT NULL,
  `code` varchar(64) NOT NULL,
  `name` varchar(255) NOT NULL,
  `description` varchar(2000) DEFAULT NULL,
  `data_source_table_id` varchar(36) NOT NULL,
  `source_column` varchar(128) DEFAULT NULL,
  `source_code` varchar(128) DEFAULT NULL,
  `default_aggregation` varchar(16) NOT NULL,
  `data_type` varchar(16) NOT NULL,
  `unit` varchar(32) DEFAULT NULL,
  `active` INTEGER NOT NULL,
  `created_date` datetime NOT NULL,
  `created_by` varchar(50) NOT NULL,
  `modified_date` datetime NOT NULL,
  `modified_by` varchar(50) NOT NULL,
  `version` varchar(36) NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE (`code`),
  CONSTRAINT `fk_measure_dst` FOREIGN KEY (`data_source_table_id`) REFERENCES `cov_data_source_table` (`id`),
  CONSTRAINT `ck_measure_agg` CHECK ((`default_aggregation` in ('avg','sum','min','max','latest','current','count'))),
  CONSTRAINT `ck_measure_dtype` CHECK ((`data_type` in ('number','string','date','boolean')))
);

CREATE TABLE `cov_monitoring_schedule` (
  `id` varchar(36) NOT NULL,
  `applied_covenant_id` varchar(36) NOT NULL,
  `quartz_job_key` varchar(128) NOT NULL,
  `cron_expression` varchar(64) NOT NULL,
  `next_run_at` datetime DEFAULT NULL,
  `last_run_at` datetime DEFAULT NULL,
  `status` varchar(16) NOT NULL,
  `created_date` datetime NOT NULL,
  `created_by` varchar(50) NOT NULL,
  `modified_date` datetime NOT NULL,
  `modified_by` varchar(50) NOT NULL,
  `version` varchar(36) NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE (`applied_covenant_id`),
  CONSTRAINT `fk_schedule_applied` FOREIGN KEY (`applied_covenant_id`) REFERENCES `cov_applied_covenant` (`id`),
  CONSTRAINT `ck_schedule_status` CHECK ((`status` in ('scheduled','paused')))
);

CREATE TABLE `cov_notification_audit` (
  `id` varchar(36) NOT NULL,
  `run_id` varchar(64) NOT NULL,
  `email_to` varchar(256) DEFAULT NULL,
  `email_cc` varchar(256) DEFAULT NULL,
  `cp_ids` varchar(2000) DEFAULT NULL,
  `request_body` varchar(4000) DEFAULT NULL,
  `response_body` varchar(4000) DEFAULT NULL,
  `http_status` int DEFAULT NULL,
  `outcome` varchar(16) NOT NULL,
  `error_message` varchar(512) DEFAULT NULL,
  `duration_ms` bigint DEFAULT NULL,
  `changed_by` varchar(50) NOT NULL,
  `changed_date` datetime NOT NULL,
  PRIMARY KEY (`id`),
  CONSTRAINT `ck_notification_audit_outcome` CHECK ((`outcome` in ('success','failed')))
);

CREATE TABLE `cov_obligor_cp_map` (
  `id` varchar(36) NOT NULL,
  `obligor_id` varchar(64) NOT NULL,
  `cp_id` varchar(64) NOT NULL,
  `created_date` datetime NOT NULL,
  `created_by` varchar(50) NOT NULL,
  `modified_date` datetime NOT NULL,
  `modified_by` varchar(50) NOT NULL,
  `version` varchar(36) NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE (`cp_id`)
);

CREATE TABLE `cov_ops_audit` (
  `id` varchar(36) NOT NULL,
  `action` varchar(64) NOT NULL,
  `target_type` varchar(32) NOT NULL,
  `target_id` varchar(128) DEFAULT NULL,
  `performed_by` varchar(50) NOT NULL,
  `params_summary` varchar(2000) DEFAULT NULL,
  `outcome` varchar(16) NOT NULL,
  `detail` varchar(2000) DEFAULT NULL,
  `performed_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  CONSTRAINT `ck_ops_audit_outcome` CHECK ((`outcome` in ('success','failure')))
);

CREATE TABLE `cov_reporting_setting` (
  `id` varchar(36) NOT NULL,
  `fiscal_year_start_month` int NOT NULL,
  `periodic_includes_current_period` INTEGER NOT NULL,
  `due_soon_days` int NOT NULL,
  `upcoming_window_days` int NOT NULL,
  `starting_soon_days` int NOT NULL,
  `created_date` datetime NOT NULL,
  `created_by` varchar(50) NOT NULL,
  `modified_date` datetime NOT NULL,
  `modified_by` varchar(50) NOT NULL,
  `version` varchar(36) NOT NULL,
  PRIMARY KEY (`id`),
  CONSTRAINT `ck_reporting_due_soon_days` CHECK ((`due_soon_days` between 1 and 365)),
  CONSTRAINT `ck_reporting_fiscal_month` CHECK ((`fiscal_year_start_month` between 1 and 12)),
  CONSTRAINT `ck_reporting_starting_soon_days` CHECK ((`starting_soon_days` between 1 and 365)),
  CONSTRAINT `ck_reporting_upcoming_days` CHECK ((`upcoming_window_days` between 1 and 365))
);

CREATE TABLE `cov_staging_value` (
  `id` varchar(36) NOT NULL,
  `data_source_table_id` varchar(36) NOT NULL,
  `entity_key` varchar(128) NOT NULL,
  `as_of_date` date NOT NULL,
  `item_code` varchar(128) NOT NULL,
  `num_value` decimal(38,6) DEFAULT NULL,
  `str_value` varchar(2000) DEFAULT NULL,
  `date_value` date DEFAULT NULL,
  `bool_value` INTEGER DEFAULT NULL,
  `data_type` varchar(16) NOT NULL,
  `ingested_at` datetime NOT NULL,
  `ingest_batch_id` varchar(36) NOT NULL,
  `created_date` datetime NOT NULL,
  `created_by` varchar(50) NOT NULL,
  `modified_date` datetime NOT NULL,
  `modified_by` varchar(50) NOT NULL,
  `version` varchar(36) NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE (`data_source_table_id`,`entity_key`,`as_of_date`,`item_code`),
  CONSTRAINT `fk_staging_value_dst` FOREIGN KEY (`data_source_table_id`) REFERENCES `cov_data_source_table` (`id`),
  CONSTRAINT `ck_staging_value_dtype` CHECK ((`data_type` in ('number','string','date','boolean')))
);

CREATE TABLE `cov_threshold_audit` (
  `id` varchar(36) NOT NULL,
  `cp_id` varchar(64) NOT NULL,
  `covenant_master_id` varchar(36) NOT NULL,
  `applied_covenant_id` varchar(36) DEFAULT NULL,
  `source` varchar(16) NOT NULL,
  `event` varchar(16) NOT NULL,
  `old_expression` varchar(2000) DEFAULT NULL,
  `new_expression` varchar(2000) DEFAULT NULL,
  `confidence` decimal(5,4) DEFAULT NULL,
  `rationale` varchar(512) DEFAULT NULL,
  `changed_by` varchar(50) NOT NULL,
  `changed_date` datetime NOT NULL,
  PRIMARY KEY (`id`),
  CONSTRAINT `ck_threshold_audit_event` CHECK ((`event` in ('recommended','applied'))),
  CONSTRAINT `ck_threshold_audit_source` CHECK ((`source` in ('master','user','ml')))
);

CREATE TABLE `flyway_schema_history` (
  `installed_rank` int NOT NULL,
  `version` varchar(50) DEFAULT NULL,
  `description` varchar(200) NOT NULL,
  `type` varchar(20) NOT NULL,
  `script` varchar(1000) NOT NULL,
  `checksum` int DEFAULT NULL,
  `installed_by` varchar(100) NOT NULL,
  `installed_on` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `execution_time` int NOT NULL,
  `success` tinyint(1) NOT NULL,
  PRIMARY KEY (`installed_rank`)
);

CREATE TABLE `approval_events` (
  `id` bigint NOT NULL ,
  `request_id` varchar(36) NOT NULL,
  `event_type` varchar(40) NOT NULL,
  `actor_username` varchar(120) NOT NULL,
  `comments` varchar(500) DEFAULT NULL,
  `event_at` timestamp NOT NULL,
  PRIMARY KEY (`id`),
  CONSTRAINT `fk_approval_events_request` FOREIGN KEY (`request_id`) REFERENCES `approval_requests` (`id`)
);

CREATE TABLE `approval_requests` (
  `id` varchar(36) NOT NULL,
  `entity_type` varchar(30) NOT NULL,
  `action_type` varchar(30) NOT NULL,
  `entity_id` varchar(36) DEFAULT NULL,
  `status` varchar(30) NOT NULL,
  `maker_username` varchar(120) NOT NULL,
  `checker_username` varchar(120) DEFAULT NULL,
  `before_payload` json DEFAULT NULL,
  `after_payload` json DEFAULT NULL,
  `rejection_reason` varchar(500) DEFAULT NULL,
  `submitted_at` timestamp NOT NULL,
  `decided_at` timestamp NULL DEFAULT NULL,
  `created_at` timestamp NOT NULL,
  `updated_at` timestamp NOT NULL,
  `created_by` varchar(120) NOT NULL,
  `updated_by` varchar(120) NOT NULL,
  PRIMARY KEY (`id`)
);

CREATE TABLE `audit_log` (
  `audit_id` varchar(36) NOT NULL,
  `username` varchar(120) NOT NULL,
  `action` varchar(80) NOT NULL,
  `entity_type` varchar(120) NOT NULL,
  `entity_id` varchar(36) DEFAULT NULL,
  `old_value` text,
  `new_value` text,
  `ip_address` varchar(60) NOT NULL,
  `timestamp` timestamp NOT NULL,
  PRIMARY KEY (`audit_id`)
);

CREATE TABLE `password_history` (
  `id` varchar(36) NOT NULL,
  `user_id` varchar(36) NOT NULL,
  `password_hash` varchar(255) NOT NULL,
  `created_at` timestamp NOT NULL,
  PRIMARY KEY (`id`),
  CONSTRAINT `fk_password_history_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
);

CREATE TABLE `permissions` (
  `id` varchar(36) NOT NULL,
  `code` varchar(80) NOT NULL,
  `description` varchar(250) NOT NULL,
  `created_at` timestamp NOT NULL,
  `updated_at` timestamp NOT NULL,
  `created_by` varchar(120) NOT NULL,
  `updated_by` varchar(120) NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE (`code`)
);

CREATE TABLE `refresh_tokens` (
  `id` varchar(36) NOT NULL,
  `user_id` varchar(36) NOT NULL,
  `token` varchar(500) NOT NULL,
  `expires_at` timestamp NOT NULL,
  `revoked` tinyint(1) NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE (`token`),
  CONSTRAINT `fk_refresh_tokens_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
);

CREATE TABLE `role_permissions` (
  `id` varchar(36) NOT NULL,
  `role_id` varchar(36) NOT NULL,
  `permission_id` varchar(36) NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE (`role_id`,`permission_id`),
  CONSTRAINT `fk_role_permissions_permission` FOREIGN KEY (`permission_id`) REFERENCES `permissions` (`id`),
  CONSTRAINT `fk_role_permissions_role` FOREIGN KEY (`role_id`) REFERENCES `roles` (`id`)
);

CREATE TABLE `roles` (
  `id` varchar(36) NOT NULL,
  `name` varchar(50) NOT NULL,
  `description` varchar(250) NOT NULL,
  `created_at` timestamp NOT NULL,
  `updated_at` timestamp NOT NULL,
  `created_by` varchar(120) NOT NULL,
  `updated_by` varchar(120) NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE (`name`)
);

CREATE TABLE `user_roles` (
  `id` varchar(36) NOT NULL,
  `user_id` varchar(36) NOT NULL,
  `role_id` varchar(36) NOT NULL,
  `assigned_by` varchar(36) NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE (`user_id`,`role_id`),
  CONSTRAINT `fk_user_roles_role` FOREIGN KEY (`role_id`) REFERENCES `roles` (`id`),
  CONSTRAINT `fk_user_roles_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
);

CREATE TABLE `users` (
  `id` varchar(36) NOT NULL,
  `username` varchar(120) NOT NULL,
  `employee_id` varchar(120) NOT NULL,
  `first_name` varchar(120) NOT NULL,
  `last_name` varchar(120) NOT NULL,
  `email` varchar(200) NOT NULL,
  `mobile_number` varchar(25) NOT NULL,
  `department` varchar(120) NOT NULL,
  `designation` varchar(120) NOT NULL,
  `active` tinyint(1) NOT NULL,
  `locked` tinyint(1) NOT NULL,
  `password_hash` varchar(255) NOT NULL,
  `failed_login_attempts` int NOT NULL DEFAULT '0',
  `locked_at` timestamp NULL DEFAULT NULL,
  `created_at` timestamp NOT NULL,
  `updated_at` timestamp NOT NULL,
  `created_by` varchar(120) NOT NULL,
  `updated_by` varchar(120) NOT NULL,
  `is_deleted` tinyint(1) NOT NULL DEFAULT '0',
  `is_dormant` tinyint(1) NOT NULL DEFAULT '0',
  `last_login_at` timestamp NULL DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE (`username`),
  UNIQUE (`employee_id`),
  UNIQUE (`email`)
);
