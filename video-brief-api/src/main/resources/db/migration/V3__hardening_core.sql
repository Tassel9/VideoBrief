ALTER TABLE agent_run
    ADD COLUMN visibility VARCHAR(20) NOT NULL DEFAULT 'PRIVATE' AFTER request_key,
    ADD INDEX idx_agent_visibility_owner (file_id, visibility, request_user_id),
    ADD CONSTRAINT chk_agent_visibility CHECK (visibility IN ('GLOBAL_DEFAULT', 'PRIVATE'));

ALTER TABLE video_analysis_task
    ADD COLUMN context_version VARCHAR(64) NULL AFTER quality_status;

ALTER TABLE upload_session
    ADD COLUMN version INT NOT NULL DEFAULT 0 AFTER auto_analyze,
    ADD COLUMN cleanup_status VARCHAR(20) NOT NULL DEFAULT 'NONE' AFTER version,
    ADD COLUMN cleanup_attempt_count INT NOT NULL DEFAULT 0 AFTER cleanup_status,
    ADD COLUMN cleanup_next_attempt_at DATETIME NULL AFTER cleanup_attempt_count,
    ADD COLUMN cleanup_error VARCHAR(1000) NULL AFTER cleanup_next_attempt_at,
    ADD INDEX idx_upload_cleanup (cleanup_status, cleanup_next_attempt_at, status, gmt_modified),
    ADD CONSTRAINT chk_upload_cleanup_status CHECK (cleanup_status IN ('NONE', 'CLEANING', 'FAILED', 'DONE'));

UPDATE upload_session
SET cleanup_status = 'FAILED', cleanup_next_attempt_at = NOW(), version = version + 1
WHERE status = 'ABANDONED' AND cleanup_status = 'NONE';
