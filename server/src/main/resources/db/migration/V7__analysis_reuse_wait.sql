ALTER TABLE analysis_tasks ADD COLUMN reuse_wait_token VARCHAR(36) NULL;
CREATE INDEX idx_analysis_reuse_wait ON analysis_tasks(status, reuse_wait_token);
