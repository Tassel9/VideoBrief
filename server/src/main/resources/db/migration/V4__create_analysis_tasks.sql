CREATE TABLE analysis_tasks (
    id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    task_id VARCHAR(36) NOT NULL,
    media_id BIGINT NOT NULL,
    action VARCHAR(32) NOT NULL,
    content_hash VARCHAR(128) NOT NULL,
    user_goal VARCHAR(500) NOT NULL,
    goal_digest VARCHAR(64) NOT NULL,
    mode VARCHAR(32) NOT NULL,
    active_key VARCHAR(100) NULL,
    status VARCHAR(20) NOT NULL DEFAULT 'PENDING',
    execute_count INT NOT NULL DEFAULT 0,
    dispatch_count INT NOT NULL DEFAULT 0,
    next_dispatch_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    last_error VARCHAR(1000) NULL,
    result_json LONGTEXT NULL,
    revision_json LONGTEXT NULL,
    started_at DATETIME(3) NULL,
    finished_at DATETIME(3) NULL,
    created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    updated_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    UNIQUE KEY uk_analysis_task_id (task_id),
    UNIQUE KEY uk_analysis_active (active_key),
    KEY idx_analysis_dispatch (status, next_dispatch_at),
    KEY idx_analysis_latest (media_id, goal_digest, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

ALTER TABLE failed_analysis_tasks ADD COLUMN task_id VARCHAR(36) NULL;
