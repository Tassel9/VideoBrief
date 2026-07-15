-- VideoBrief V2 增量迁移；在已应用 m1-schema.sql 的数据库上执行一次。

ALTER TABLE video_analysis_task
    ADD COLUMN pipeline_version VARCHAR(50) NOT NULL DEFAULT 'v1' AFTER error_msg,
    ADD COLUMN quality_status VARCHAR(20) NOT NULL DEFAULT 'PENDING' AFTER pipeline_version,
    ADD COLUMN lease_owner VARCHAR(100) NULL AFTER quality_status,
    ADD COLUMN lease_expires_at DATETIME NULL AFTER lease_owner,
    ADD COLUMN version INT NOT NULL DEFAULT 0 AFTER lease_expires_at;

ALTER TABLE upload_session
    ADD COLUMN auto_analyze TINYINT(1) NOT NULL DEFAULT 1 AFTER total_chunks;

-- V2 新表定义与 doc/sql/m1-schema.sql 中同名表完全一致。
-- 新环境直接执行 m1-schema.sql；旧环境执行本文件前两条 ALTER 后，
-- 再执行 m1-schema.sql 中“V2”段的 CREATE TABLE IF NOT EXISTS 语句。
