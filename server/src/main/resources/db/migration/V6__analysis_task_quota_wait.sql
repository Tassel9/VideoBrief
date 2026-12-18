ALTER TABLE analysis_tasks ADD COLUMN quota_token_estimate BIGINT NULL;

CREATE INDEX idx_analysis_quota_wait
    ON analysis_tasks (status, dispatch_count, quota_token_estimate, id);
