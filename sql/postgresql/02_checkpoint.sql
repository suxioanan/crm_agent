-- 仅在空库执行一次，已有业务库请使用 lead-agent db-upgrade。
CREATE TABLE checkpoint_migrations (
	v INTEGER NOT NULL,
	CONSTRAINT checkpoint_migrations_pkey PRIMARY KEY (v)
);

CREATE TABLE checkpoints (
	thread_id TEXT NOT NULL,
	checkpoint_ns TEXT DEFAULT ''::text NOT NULL,
	checkpoint_id TEXT NOT NULL,
	parent_checkpoint_id TEXT,
	type TEXT,
	checkpoint JSONB NOT NULL,
	metadata JSONB DEFAULT '{}'::jsonb NOT NULL,
	CONSTRAINT checkpoints_pkey PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)
);

CREATE INDEX checkpoints_thread_id_idx ON checkpoints (thread_id);

CREATE TABLE checkpoint_blobs (
	thread_id TEXT NOT NULL,
	checkpoint_ns TEXT DEFAULT ''::text NOT NULL,
	channel TEXT NOT NULL,
	version TEXT NOT NULL,
	type TEXT NOT NULL,
	blob BYTEA,
	CONSTRAINT checkpoint_blobs_pkey PRIMARY KEY (thread_id, checkpoint_ns, channel, version)
);

CREATE INDEX checkpoint_blobs_thread_id_idx ON checkpoint_blobs (thread_id);

CREATE TABLE checkpoint_writes (
	thread_id TEXT NOT NULL,
	checkpoint_ns TEXT DEFAULT ''::text NOT NULL,
	checkpoint_id TEXT NOT NULL,
	task_id TEXT NOT NULL,
	idx INTEGER NOT NULL,
	channel TEXT NOT NULL,
	type TEXT,
	blob BYTEA NOT NULL,
	task_path TEXT DEFAULT ''::text NOT NULL,
	CONSTRAINT checkpoint_writes_pkey PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
);

CREATE INDEX checkpoint_writes_thread_id_idx ON checkpoint_writes (thread_id);

INSERT INTO checkpoint_migrations(v) VALUES (0), (1), (2), (3), (4), (5), (6), (7), (8), (9);
