-- 仅在空库执行一次，已有业务库请使用 lead-agent db-upgrade。
CREATE TABLE agent_write_lock (
	id SERIAL NOT NULL,
	PRIMARY KEY (id)
);

CREATE TABLE tasks (
	task_id VARCHAR(64) NOT NULL,
	tenant_id VARCHAR(255) NOT NULL,
	trace_id VARCHAR(255),
	target_profile TEXT NOT NULL,
	status VARCHAR(64) NOT NULL,
	error TEXT,
	parent_task_id VARCHAR(64),
	parent_review_item_id VARCHAR(64),
	model_call_count INTEGER DEFAULT '0' NOT NULL,
	model_failed_calls INTEGER DEFAULT '0' NOT NULL,
	model_input_tokens INTEGER DEFAULT '0' NOT NULL,
	model_output_tokens INTEGER DEFAULT '0' NOT NULL,
	model_usage_unknown_calls INTEGER DEFAULT '0' NOT NULL,
	model_duration_ms FLOAT DEFAULT '0' NOT NULL,
	deadline_at VARCHAR(64),
	max_execution_seconds INTEGER DEFAULT '300' NOT NULL,
	created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
	updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (task_id),
	FOREIGN KEY(parent_task_id) REFERENCES tasks (task_id)
);

CREATE TABLE opportunities (
	opportunity_id VARCHAR(64) NOT NULL,
	tenant_id VARCHAR(255) NOT NULL,
	dedup_key VARCHAR(255) NOT NULL,
	candidate_json TEXT NOT NULL,
	match_json TEXT NOT NULL,
	score_json TEXT NOT NULL,
	status VARCHAR(64) NOT NULL,
	crm_record_id TEXT,
	merged_into_opportunity_id VARCHAR(64),
	PRIMARY KEY (opportunity_id),
	UNIQUE (tenant_id, dedup_key),
	FOREIGN KEY(merged_into_opportunity_id) REFERENCES opportunities (opportunity_id)
);

CREATE TABLE agent_definition (
	agent_code VARCHAR(64) NOT NULL,
	title VARCHAR(128) NOT NULL,
	PRIMARY KEY (agent_code)
);

CREATE TABLE agent_prompt_version (
	prompt_hash VARCHAR(64) NOT NULL,
	template TEXT NOT NULL,
	PRIMARY KEY (prompt_hash)
);

CREATE TABLE workflow_version (
	tenant_id VARCHAR(255) NOT NULL,
	agent_code VARCHAR(64) NOT NULL,
	version INTEGER NOT NULL,
	revision VARCHAR(64) NOT NULL,
	definition TEXT NOT NULL,
	created_at VARCHAR(64) NOT NULL,
	PRIMARY KEY (tenant_id, agent_code, version)
);

CREATE TABLE studio_job (
	id VARCHAR(64) NOT NULL,
	tenant_id VARCHAR(255) NOT NULL,
	flow_id VARCHAR(64) NOT NULL,
	version INTEGER NOT NULL,
	title VARCHAR(100) NOT NULL,
	status VARCHAR(32) NOT NULL,
	created VARCHAR(64) NOT NULL,
	updated VARCHAR(64) NOT NULL,
	payload TEXT NOT NULL,
	PRIMARY KEY (id)
);

CREATE INDEX ix_studio_job_tenant_id ON studio_job (tenant_id);

CREATE INDEX ix_perf_studio_job_created ON studio_job (tenant_id, created);

CREATE INDEX ix_perf_studio_job_updated ON studio_job (status, updated);

CREATE INDEX ix_studio_job_status ON studio_job (status);

CREATE INDEX ix_perf_studio_job_id ON studio_job (status, created, id);

CREATE TABLE studio_asset (
	tenant_id VARCHAR(255) NOT NULL,
	asset_id VARCHAR(64) NOT NULL,
	version INTEGER NOT NULL,
	kind VARCHAR(20) NOT NULL,
	title VARCHAR(100) NOT NULL,
	body TEXT NOT NULL,
	created VARCHAR(64) NOT NULL,
	PRIMARY KEY (tenant_id, asset_id, version)
);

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
);

CREATE INDEX ix_studio_usage_tenant_id ON studio_usage (tenant_id);

CREATE INDEX ix_perf_studio_usage_created ON studio_usage (tenant_id, created);

CREATE INDEX ix_studio_usage_job_id ON studio_usage (job_id);

CREATE TABLE task_requests (
	tenant_id VARCHAR(255) NOT NULL,
	idempotency_key VARCHAR(255) NOT NULL,
	request_hash TEXT NOT NULL,
	task_id VARCHAR(64) NOT NULL,
	PRIMARY KEY (tenant_id, idempotency_key),
	FOREIGN KEY(task_id) REFERENCES tasks (task_id)
);

CREATE TABLE task_queue (
	task_id VARCHAR(64) NOT NULL,
	status VARCHAR(64) NOT NULL,
	attempts INTEGER DEFAULT '0' NOT NULL,
	available_at VARCHAR(64) NOT NULL,
	lease_owner VARCHAR(255),
	lease_until VARCHAR(64),
	last_error TEXT,
	updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (task_id),
	FOREIGN KEY(task_id) REFERENCES tasks (task_id)
);

CREATE INDEX ix_perf_task_queue_task_id ON task_queue (status, available_at, task_id);

CREATE TABLE review_items (
	item_id VARCHAR(64) NOT NULL,
	task_id VARCHAR(64) NOT NULL,
	opportunity_id VARCHAR(64) NOT NULL,
	status VARCHAR(64) NOT NULL,
	version INTEGER DEFAULT '0' NOT NULL,
	decision_json TEXT,
	candidate_json TEXT,
	match_json TEXT,
	score_json TEXT,
	PRIMARY KEY (item_id),
	UNIQUE (task_id, opportunity_id),
	FOREIGN KEY(task_id) REFERENCES tasks (task_id),
	FOREIGN KEY(opportunity_id) REFERENCES opportunities (opportunity_id)
);

CREATE TABLE source_observations (
	task_id VARCHAR(64) NOT NULL,
	opportunity_id VARCHAR(64) NOT NULL,
	source_url TEXT NOT NULL,
	observed_at TEXT NOT NULL,
	evidence_json TEXT NOT NULL,
	observation_key VARCHAR(64) NOT NULL,
	PRIMARY KEY (task_id, opportunity_id, observation_key),
	FOREIGN KEY(task_id) REFERENCES tasks (task_id),
	FOREIGN KEY(opportunity_id) REFERENCES opportunities (opportunity_id)
);

CREATE TABLE extraction_results (
	task_id VARCHAR(64) NOT NULL,
	candidate_key VARCHAR(255) NOT NULL,
	source_hash TEXT NOT NULL,
	facts_json TEXT NOT NULL,
	PRIMARY KEY (task_id, candidate_key),
	FOREIGN KEY(task_id) REFERENCES tasks (task_id)
);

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
);

CREATE INDEX ix_agent_run_tenant_id ON agent_run (tenant_id);

CREATE TABLE studio_step (
	job_id VARCHAR(64) NOT NULL,
	seq INTEGER NOT NULL,
	detail TEXT NOT NULL,
	PRIMARY KEY (job_id, seq),
	FOREIGN KEY(job_id) REFERENCES studio_job (id)
);

CREATE TABLE studio_evaluation (
	job_id VARCHAR(64) NOT NULL,
	tenant_id VARCHAR(255) NOT NULL,
	created VARCHAR(64) NOT NULL,
	detail TEXT NOT NULL,
	PRIMARY KEY (job_id),
	FOREIGN KEY(job_id) REFERENCES studio_job (id)
);

CREATE INDEX ix_perf_studio_evaluation_created ON studio_evaluation (tenant_id, created);

CREATE TABLE review_history (
	history_id SERIAL NOT NULL,
	item_id VARCHAR(64) NOT NULL,
	idempotency_key VARCHAR(255) NOT NULL,
	request_hash TEXT NOT NULL,
	decision_json TEXT NOT NULL,
	created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (history_id),
	FOREIGN KEY(item_id) REFERENCES review_items (item_id),
	UNIQUE (idempotency_key)
);

CREATE TABLE crm_commands (
	idempotency_key VARCHAR(255) NOT NULL,
	item_id VARCHAR(64) NOT NULL,
	request_hash TEXT NOT NULL,
	payload_json TEXT NOT NULL,
	status VARCHAR(64) NOT NULL,
	crm_record_id TEXT,
	error TEXT,
	lease_owner VARCHAR(255),
	lease_until VARCHAR(64),
	created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
	updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (idempotency_key),
	FOREIGN KEY(item_id) REFERENCES review_items (item_id)
);

CREATE INDEX ix_perf_crm_commands_created_at ON crm_commands (status, lease_until, created_at);

CREATE TABLE followup_requests (
	item_id VARCHAR(64) NOT NULL,
	followup_task_id VARCHAR(64) NOT NULL,
	requested_fields TEXT NOT NULL,
	created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (item_id),
	FOREIGN KEY(item_id) REFERENCES review_items (item_id),
	UNIQUE (followup_task_id),
	FOREIGN KEY(followup_task_id) REFERENCES tasks (task_id)
);

CREATE TABLE merge_requests (
	merge_request_id VARCHAR(64) NOT NULL,
	tenant_id VARCHAR(255) NOT NULL,
	source_item_id VARCHAR(64) NOT NULL,
	source_opportunity_id VARCHAR(64) NOT NULL,
	target_opportunity_id VARCHAR(64) NOT NULL,
	status VARCHAR(64) NOT NULL,
	version INTEGER DEFAULT '0' NOT NULL,
	decision_json TEXT,
	created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
	updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (merge_request_id),
	UNIQUE (source_item_id),
	FOREIGN KEY(source_item_id) REFERENCES review_items (item_id),
	FOREIGN KEY(source_opportunity_id) REFERENCES opportunities (opportunity_id),
	FOREIGN KEY(target_opportunity_id) REFERENCES opportunities (opportunity_id)
);

CREATE TABLE agent_node_run (
	node_run_id VARCHAR(64) NOT NULL,
	task_id VARCHAR(64) NOT NULL,
	node_name VARCHAR(100) NOT NULL,
	status VARCHAR(20) NOT NULL,
	duration_ms FLOAT,
	started_at VARCHAR(64) NOT NULL,
	PRIMARY KEY (node_run_id),
	FOREIGN KEY(task_id) REFERENCES agent_run (task_id)
);

CREATE INDEX ix_agent_node_run_task_id ON agent_node_run (task_id);

CREATE TABLE agent_run_event (
	id SERIAL NOT NULL,
	task_id VARCHAR(64) NOT NULL,
	node_run_id VARCHAR(64),
	created VARCHAR(64) NOT NULL,
	payload TEXT NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(task_id) REFERENCES agent_run (task_id)
);

CREATE INDEX ix_agent_run_event_task_id ON agent_run_event (task_id);

CREATE TABLE workflow_snapshot (
	task_id VARCHAR(64) NOT NULL,
	version INTEGER NOT NULL,
	definition TEXT NOT NULL,
	PRIMARY KEY (task_id),
	FOREIGN KEY(task_id) REFERENCES agent_run (task_id)
);

CREATE TABLE merge_request_history (
	history_id SERIAL NOT NULL,
	merge_request_id VARCHAR(64) NOT NULL,
	idempotency_key VARCHAR(255) NOT NULL,
	request_hash TEXT NOT NULL,
	decision_json TEXT NOT NULL,
	created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (history_id),
	FOREIGN KEY(merge_request_id) REFERENCES merge_requests (merge_request_id),
	UNIQUE (idempotency_key)
);

CREATE TABLE agent_model_call (
	id SERIAL NOT NULL,
	node_run_id VARCHAR(64) NOT NULL,
	prompt_hash VARCHAR(64) NOT NULL,
	model_name VARCHAR(255) NOT NULL,
	input_tokens INTEGER,
	output_tokens INTEGER,
	duration_ms FLOAT,
	detail TEXT NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(node_run_id) REFERENCES agent_node_run (node_run_id),
	FOREIGN KEY(prompt_hash) REFERENCES agent_prompt_version (prompt_hash)
);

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
	body TEXT NOT NULL,
	PRIMARY KEY (tenant_id, profile_id, revision)
);
CREATE INDEX ix_pp_role_customer ON pp_role_event (tenant_id, customer_id);
CREATE INDEX ix_pp_role_op ON pp_role_event (tenant_id, opportunity_id);

CREATE TABLE pp_cycle_event (
	tenant_id VARCHAR(255) NOT NULL,
	opportunity_id VARCHAR(36) NOT NULL,
	revision INTEGER NOT NULL,
	job_id VARCHAR(64) NOT NULL,
	created VARCHAR(40) NOT NULL,
	summary TEXT NOT NULL,
	body TEXT NOT NULL,
	PRIMARY KEY (tenant_id, opportunity_id, revision)
);

CREATE TABLE pp_yunke_head (
	tenant_id VARCHAR(255) NOT NULL,
	opportunity_id VARCHAR(36) NOT NULL,
	revision INTEGER NOT NULL,
	job_id VARCHAR(64) NOT NULL,
	body TEXT NOT NULL,
	PRIMARY KEY (tenant_id, opportunity_id)
);

INSERT INTO alembic_version(version_num) VALUES ('0009');
