-- 仅在空库执行一次，已有业务库请使用 lead-agent db-upgrade。
CREATE TABLE agent_write_lock (
	id INTEGER NOT NULL AUTO_INCREMENT,
	PRIMARY KEY (id)
)CHARSET=utf8mb4 ENGINE=InnoDB COLLATE utf8mb4_bin;

CREATE TABLE tasks (
	task_id VARCHAR(64) NOT NULL,
	tenant_id VARCHAR(255) NOT NULL,
	trace_id VARCHAR(255),
	target_profile LONGTEXT NOT NULL,
	status VARCHAR(64) NOT NULL,
	error LONGTEXT,
	parent_task_id VARCHAR(64),
	parent_review_item_id VARCHAR(64),
	model_call_count INTEGER NOT NULL DEFAULT '0',
	model_failed_calls INTEGER NOT NULL DEFAULT '0',
	model_input_tokens INTEGER NOT NULL DEFAULT '0',
	model_output_tokens INTEGER NOT NULL DEFAULT '0',
	model_usage_unknown_calls INTEGER NOT NULL DEFAULT '0',
	model_duration_ms FLOAT NOT NULL DEFAULT '0',
	deadline_at VARCHAR(64),
	max_execution_seconds INTEGER NOT NULL DEFAULT '300',
	created_at DATETIME NOT NULL DEFAULT (now()),
	updated_at DATETIME NOT NULL DEFAULT (now()),
	PRIMARY KEY (task_id),
	FOREIGN KEY(parent_task_id) REFERENCES tasks (task_id)
)CHARSET=utf8mb4 ENGINE=InnoDB COLLATE utf8mb4_bin;

CREATE TABLE opportunities (
	opportunity_id VARCHAR(64) NOT NULL,
	tenant_id VARCHAR(255) NOT NULL,
	dedup_key VARCHAR(255) NOT NULL,
	candidate_json LONGTEXT NOT NULL,
	match_json LONGTEXT NOT NULL,
	score_json LONGTEXT NOT NULL,
	status VARCHAR(64) NOT NULL,
	crm_record_id LONGTEXT,
	merged_into_opportunity_id VARCHAR(64),
	PRIMARY KEY (opportunity_id),
	UNIQUE (tenant_id, dedup_key),
	FOREIGN KEY(merged_into_opportunity_id) REFERENCES opportunities (opportunity_id)
)CHARSET=utf8mb4 ENGINE=InnoDB COLLATE utf8mb4_bin;

CREATE TABLE agent_definition (
	agent_code VARCHAR(64) NOT NULL,
	title VARCHAR(128) NOT NULL,
	PRIMARY KEY (agent_code)
)CHARSET=utf8mb4 ENGINE=InnoDB COLLATE utf8mb4_bin;

CREATE TABLE agent_prompt_version (
	prompt_hash VARCHAR(64) NOT NULL,
	template LONGTEXT NOT NULL,
	PRIMARY KEY (prompt_hash)
)CHARSET=utf8mb4 ENGINE=InnoDB COLLATE utf8mb4_bin;

CREATE TABLE workflow_version (
	tenant_id VARCHAR(255) NOT NULL,
	agent_code VARCHAR(64) NOT NULL,
	version INTEGER NOT NULL,
	revision VARCHAR(64) NOT NULL,
	definition LONGTEXT NOT NULL,
	created_at VARCHAR(64) NOT NULL,
	PRIMARY KEY (tenant_id, agent_code, version)
)CHARSET=utf8mb4 ENGINE=InnoDB COLLATE utf8mb4_bin;

CREATE TABLE studio_job (
	id VARCHAR(64) NOT NULL,
	tenant_id VARCHAR(255) NOT NULL,
	flow_id VARCHAR(64) NOT NULL,
	version INTEGER NOT NULL,
	title VARCHAR(100) NOT NULL,
	status VARCHAR(32) NOT NULL,
	created VARCHAR(64) NOT NULL,
	updated VARCHAR(64) NOT NULL,
	payload LONGTEXT NOT NULL,
	PRIMARY KEY (id)
)CHARSET=utf8mb4 ENGINE=InnoDB COLLATE utf8mb4_bin;

CREATE INDEX ix_perf_studio_job_created ON studio_job (tenant_id, created);

CREATE INDEX ix_studio_job_tenant_id ON studio_job (tenant_id);

CREATE INDEX ix_perf_studio_job_updated ON studio_job (status, updated);

CREATE INDEX ix_perf_studio_job_id ON studio_job (status, created, id);

CREATE INDEX ix_studio_job_status ON studio_job (status);

CREATE TABLE studio_asset (
	tenant_id VARCHAR(255) NOT NULL,
	asset_id VARCHAR(64) NOT NULL,
	version INTEGER NOT NULL,
	kind VARCHAR(20) NOT NULL,
	title VARCHAR(100) NOT NULL,
	body LONGTEXT NOT NULL,
	created VARCHAR(64) NOT NULL,
	PRIMARY KEY (tenant_id, asset_id, version)
)CHARSET=utf8mb4 ENGINE=InnoDB COLLATE utf8mb4_bin;

CREATE TABLE studio_usage (
	id VARCHAR(64) NOT NULL,
	tenant_id VARCHAR(255) NOT NULL,
	job_id VARCHAR(64) NOT NULL,
	node VARCHAR(400) NOT NULL,
	model VARCHAR(150) NOT NULL,
	input_tokens INTEGER,
	output_tokens INTEGER,
	cost FLOAT,
	duration_ms FLOAT,
	status VARCHAR(24) NOT NULL,
	created VARCHAR(64) NOT NULL,
	PRIMARY KEY (id)
)CHARSET=utf8mb4 ENGINE=InnoDB COLLATE utf8mb4_bin;

CREATE INDEX ix_perf_studio_usage_created ON studio_usage (tenant_id, created);

CREATE INDEX ix_studio_usage_tenant_id ON studio_usage (tenant_id);

CREATE INDEX ix_studio_usage_job_id ON studio_usage (job_id);

CREATE TABLE task_requests (
	tenant_id VARCHAR(255) NOT NULL,
	idempotency_key VARCHAR(255) NOT NULL,
	request_hash LONGTEXT NOT NULL,
	task_id VARCHAR(64) NOT NULL,
	PRIMARY KEY (tenant_id, idempotency_key),
	FOREIGN KEY(task_id) REFERENCES tasks (task_id)
)CHARSET=utf8mb4 ENGINE=InnoDB COLLATE utf8mb4_bin;

CREATE TABLE task_queue (
	task_id VARCHAR(64) NOT NULL,
	status VARCHAR(64) NOT NULL,
	attempts INTEGER NOT NULL DEFAULT '0',
	available_at VARCHAR(64) NOT NULL,
	lease_owner VARCHAR(255),
	lease_until VARCHAR(64),
	last_error LONGTEXT,
	updated_at DATETIME NOT NULL DEFAULT (now()),
	PRIMARY KEY (task_id),
	FOREIGN KEY(task_id) REFERENCES tasks (task_id)
)CHARSET=utf8mb4 ENGINE=InnoDB COLLATE utf8mb4_bin;

CREATE INDEX ix_perf_task_queue_task_id ON task_queue (status, available_at, task_id);

CREATE TABLE review_items (
	item_id VARCHAR(64) NOT NULL,
	task_id VARCHAR(64) NOT NULL,
	opportunity_id VARCHAR(64) NOT NULL,
	status VARCHAR(64) NOT NULL,
	version INTEGER NOT NULL DEFAULT '0',
	decision_json LONGTEXT,
	candidate_json LONGTEXT,
	match_json LONGTEXT,
	score_json LONGTEXT,
	PRIMARY KEY (item_id),
	UNIQUE (task_id, opportunity_id),
	FOREIGN KEY(task_id) REFERENCES tasks (task_id),
	FOREIGN KEY(opportunity_id) REFERENCES opportunities (opportunity_id)
)CHARSET=utf8mb4 ENGINE=InnoDB COLLATE utf8mb4_bin;

CREATE TABLE source_observations (
	task_id VARCHAR(64) NOT NULL,
	opportunity_id VARCHAR(64) NOT NULL,
	source_url LONGTEXT NOT NULL,
	observed_at LONGTEXT NOT NULL,
	evidence_json LONGTEXT NOT NULL,
	observation_key VARCHAR(64) NOT NULL,
	PRIMARY KEY (task_id, opportunity_id, observation_key),
	FOREIGN KEY(task_id) REFERENCES tasks (task_id),
	FOREIGN KEY(opportunity_id) REFERENCES opportunities (opportunity_id)
)CHARSET=utf8mb4 ENGINE=InnoDB COLLATE utf8mb4_bin;

CREATE TABLE extraction_results (
	task_id VARCHAR(64) NOT NULL,
	candidate_key VARCHAR(255) NOT NULL,
	source_hash LONGTEXT NOT NULL,
	facts_json LONGTEXT NOT NULL,
	PRIMARY KEY (task_id, candidate_key),
	FOREIGN KEY(task_id) REFERENCES tasks (task_id)
)CHARSET=utf8mb4 ENGINE=InnoDB COLLATE utf8mb4_bin;

CREATE TABLE agent_run (
	task_id VARCHAR(64) NOT NULL,
	tenant_id VARCHAR(255) NOT NULL,
	agent_code VARCHAR(64) NOT NULL,
	execution_mode VARCHAR(24) NOT NULL,
	trigger_source VARCHAR(32) NOT NULL,
	operator_id VARCHAR(255) NOT NULL,
	use_model INTEGER NOT NULL,
	resume_kind VARCHAR(20),
	started_at VARCHAR(64) NOT NULL,
	PRIMARY KEY (task_id),
	FOREIGN KEY(task_id) REFERENCES tasks (task_id),
	FOREIGN KEY(agent_code) REFERENCES agent_definition (agent_code)
)CHARSET=utf8mb4 ENGINE=InnoDB COLLATE utf8mb4_bin;

CREATE INDEX ix_agent_run_tenant_id ON agent_run (tenant_id);

CREATE TABLE studio_step (
	job_id VARCHAR(64) NOT NULL,
	seq INTEGER NOT NULL,
	detail LONGTEXT NOT NULL,
	PRIMARY KEY (job_id, seq),
	FOREIGN KEY(job_id) REFERENCES studio_job (id)
)CHARSET=utf8mb4 ENGINE=InnoDB COLLATE utf8mb4_bin;

CREATE TABLE studio_evaluation (
	job_id VARCHAR(64) NOT NULL,
	tenant_id VARCHAR(255) NOT NULL,
	created VARCHAR(64) NOT NULL,
	detail LONGTEXT NOT NULL,
	PRIMARY KEY (job_id),
	FOREIGN KEY(job_id) REFERENCES studio_job (id)
)CHARSET=utf8mb4 ENGINE=InnoDB COLLATE utf8mb4_bin;

CREATE INDEX ix_perf_studio_evaluation_created ON studio_evaluation (tenant_id, created);

CREATE TABLE review_history (
	history_id INTEGER NOT NULL AUTO_INCREMENT,
	item_id VARCHAR(64) NOT NULL,
	idempotency_key VARCHAR(255) NOT NULL,
	request_hash LONGTEXT NOT NULL,
	decision_json LONGTEXT NOT NULL,
	created_at DATETIME NOT NULL DEFAULT (now()),
	PRIMARY KEY (history_id),
	FOREIGN KEY(item_id) REFERENCES review_items (item_id),
	UNIQUE (idempotency_key)
)CHARSET=utf8mb4 ENGINE=InnoDB COLLATE utf8mb4_bin;

CREATE TABLE crm_commands (
	idempotency_key VARCHAR(255) NOT NULL,
	item_id VARCHAR(64) NOT NULL,
	request_hash LONGTEXT NOT NULL,
	payload_json LONGTEXT NOT NULL,
	status VARCHAR(64) NOT NULL,
	crm_record_id LONGTEXT,
	error LONGTEXT,
	lease_owner VARCHAR(255),
	lease_until VARCHAR(64),
	created_at DATETIME NOT NULL DEFAULT (now()),
	updated_at DATETIME NOT NULL DEFAULT (now()),
	PRIMARY KEY (idempotency_key),
	FOREIGN KEY(item_id) REFERENCES review_items (item_id)
)CHARSET=utf8mb4 ENGINE=InnoDB COLLATE utf8mb4_bin;

CREATE INDEX ix_perf_crm_commands_created_at ON crm_commands (status, lease_until, created_at);

CREATE TABLE followup_requests (
	item_id VARCHAR(64) NOT NULL,
	followup_task_id VARCHAR(64) NOT NULL,
	requested_fields LONGTEXT NOT NULL,
	created_at DATETIME NOT NULL DEFAULT (now()),
	PRIMARY KEY (item_id),
	FOREIGN KEY(item_id) REFERENCES review_items (item_id),
	UNIQUE (followup_task_id),
	FOREIGN KEY(followup_task_id) REFERENCES tasks (task_id)
)CHARSET=utf8mb4 ENGINE=InnoDB COLLATE utf8mb4_bin;

CREATE TABLE merge_requests (
	merge_request_id VARCHAR(64) NOT NULL,
	tenant_id VARCHAR(255) NOT NULL,
	source_item_id VARCHAR(64) NOT NULL,
	source_opportunity_id VARCHAR(64) NOT NULL,
	target_opportunity_id VARCHAR(64) NOT NULL,
	status VARCHAR(64) NOT NULL,
	version INTEGER NOT NULL DEFAULT '0',
	decision_json LONGTEXT,
	created_at DATETIME NOT NULL DEFAULT (now()),
	updated_at DATETIME NOT NULL DEFAULT (now()),
	PRIMARY KEY (merge_request_id),
	UNIQUE (source_item_id),
	FOREIGN KEY(source_item_id) REFERENCES review_items (item_id),
	FOREIGN KEY(source_opportunity_id) REFERENCES opportunities (opportunity_id),
	FOREIGN KEY(target_opportunity_id) REFERENCES opportunities (opportunity_id)
)CHARSET=utf8mb4 ENGINE=InnoDB COLLATE utf8mb4_bin;

CREATE TABLE agent_node_run (
	node_run_id VARCHAR(64) NOT NULL,
	task_id VARCHAR(64) NOT NULL,
	node_name VARCHAR(100) NOT NULL,
	status VARCHAR(20) NOT NULL,
	duration_ms FLOAT,
	started_at VARCHAR(64) NOT NULL,
	PRIMARY KEY (node_run_id),
	FOREIGN KEY(task_id) REFERENCES agent_run (task_id)
)CHARSET=utf8mb4 ENGINE=InnoDB COLLATE utf8mb4_bin;

CREATE INDEX ix_agent_node_run_task_id ON agent_node_run (task_id);

CREATE TABLE agent_run_event (
	id INTEGER NOT NULL AUTO_INCREMENT,
	task_id VARCHAR(64) NOT NULL,
	node_run_id VARCHAR(64),
	created VARCHAR(64) NOT NULL,
	payload LONGTEXT NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(task_id) REFERENCES agent_run (task_id)
)CHARSET=utf8mb4 ENGINE=InnoDB COLLATE utf8mb4_bin;

CREATE INDEX ix_agent_run_event_task_id ON agent_run_event (task_id);

CREATE TABLE workflow_snapshot (
	task_id VARCHAR(64) NOT NULL,
	version INTEGER NOT NULL,
	definition LONGTEXT NOT NULL,
	PRIMARY KEY (task_id),
	FOREIGN KEY(task_id) REFERENCES agent_run (task_id)
)CHARSET=utf8mb4 ENGINE=InnoDB COLLATE utf8mb4_bin;

CREATE TABLE merge_request_history (
	history_id INTEGER NOT NULL AUTO_INCREMENT,
	merge_request_id VARCHAR(64) NOT NULL,
	idempotency_key VARCHAR(255) NOT NULL,
	request_hash LONGTEXT NOT NULL,
	decision_json LONGTEXT NOT NULL,
	created_at DATETIME NOT NULL DEFAULT (now()),
	PRIMARY KEY (history_id),
	FOREIGN KEY(merge_request_id) REFERENCES merge_requests (merge_request_id),
	UNIQUE (idempotency_key)
)CHARSET=utf8mb4 ENGINE=InnoDB COLLATE utf8mb4_bin;

CREATE TABLE agent_model_call (
	id INTEGER NOT NULL AUTO_INCREMENT,
	node_run_id VARCHAR(64) NOT NULL,
	prompt_hash VARCHAR(64) NOT NULL,
	model_name VARCHAR(255) NOT NULL,
	input_tokens INTEGER,
	output_tokens INTEGER,
	duration_ms FLOAT,
	detail LONGTEXT NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(node_run_id) REFERENCES agent_node_run (node_run_id),
	FOREIGN KEY(prompt_hash) REFERENCES agent_prompt_version (prompt_hash)
)CHARSET=utf8mb4 ENGINE=InnoDB COLLATE utf8mb4_bin;

CREATE INDEX ix_agent_model_call_node_run_id ON agent_model_call (node_run_id);

ALTER TABLE tasks ADD CONSTRAINT fk_parent_review FOREIGN KEY(parent_review_item_id) REFERENCES review_items (item_id);

INSERT INTO agent_write_lock(id) VALUES (1);

INSERT INTO agent_definition(agent_code,title) VALUES ('lead_discovery','企业线索发现');

CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY);

CREATE TABLE pp_role_event (
	tenant_id VARCHAR(255) NOT NULL,
	profile_id VARCHAR(64) NOT NULL,
	revision INTEGER NOT NULL,
	opportunity_id VARCHAR(36) NOT NULL,
	customer_id VARCHAR(36) NOT NULL,
	created VARCHAR(40) NOT NULL,
	body LONGTEXT NOT NULL,
	PRIMARY KEY (tenant_id, profile_id, revision)
)CHARSET=utf8mb4 ENGINE=InnoDB COLLATE utf8mb4_bin;
CREATE INDEX ix_pp_role_customer ON pp_role_event (tenant_id, customer_id);
CREATE INDEX ix_pp_role_op ON pp_role_event (tenant_id, opportunity_id);

CREATE TABLE pp_cycle_event (
	tenant_id VARCHAR(255) NOT NULL,
	opportunity_id VARCHAR(36) NOT NULL,
	revision INTEGER NOT NULL,
	job_id VARCHAR(64) NOT NULL,
	created VARCHAR(40) NOT NULL,
	summary LONGTEXT NOT NULL,
	body LONGTEXT NOT NULL,
	PRIMARY KEY (tenant_id, opportunity_id, revision)
)CHARSET=utf8mb4 ENGINE=InnoDB COLLATE utf8mb4_bin;

CREATE TABLE pp_yunke_head (
	tenant_id VARCHAR(255) NOT NULL,
	opportunity_id VARCHAR(36) NOT NULL,
	revision INTEGER NOT NULL,
	job_id VARCHAR(64) NOT NULL,
	body LONGTEXT NOT NULL,
	PRIMARY KEY (tenant_id, opportunity_id)
)CHARSET=utf8mb4 ENGINE=InnoDB COLLATE utf8mb4_bin;

INSERT INTO alembic_version(version_num) VALUES ('0009');
