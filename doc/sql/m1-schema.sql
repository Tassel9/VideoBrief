-- VideoBrief M1-M5 baseline schema.
-- New environments execute this file first, followed by v2-agent-platform.sql.

CREATE TABLE IF NOT EXISTS tb_user (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    phone VARCHAR(20) NOT NULL,
    password VARCHAR(255) NOT NULL,
    nickname VARCHAR(50),
    avatar_url VARCHAR(500),
    gmt_create DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    gmt_modified DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_user_phone (phone)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='User account';

CREATE TABLE IF NOT EXISTS file_object (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    file_md5 VARCHAR(64) NOT NULL,
    file_name VARCHAR(255) NOT NULL,
    file_size BIGINT NOT NULL,
    content_type VARCHAR(100),
    object_key VARCHAR(500) NOT NULL,
    bucket VARCHAR(100) NOT NULL DEFAULT 'videobrief',
    gmt_create DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    gmt_modified DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_file_md5 (file_md5)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='Deduplicated file object';

CREATE TABLE IF NOT EXISTS user_video (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    user_id BIGINT NOT NULL,
    file_id BIGINT NOT NULL,
    video_title VARCHAR(200),
    gmt_create DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    gmt_modified DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_user_file (user_id, file_id),
    INDEX idx_user_create (user_id, gmt_create)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='User video ownership';

CREATE TABLE IF NOT EXISTS video_analysis_task (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    file_id BIGINT NOT NULL,
    user_video_id BIGINT NOT NULL,
    status VARCHAR(20) NOT NULL DEFAULT 'WAITING',
    current_step VARCHAR(50),
    progress INT NOT NULL DEFAULT 0,
    retry_count INT NOT NULL DEFAULT 0,
    error_msg TEXT,
    gmt_create DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    gmt_modified DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_task_file (file_id),
    INDEX idx_task_status_modified (status, gmt_modified)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='Legacy analysis task';

CREATE TABLE IF NOT EXISTS upload_session (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    upload_id VARCHAR(36) NOT NULL,
    user_id BIGINT NOT NULL,
    file_md5 VARCHAR(64) NOT NULL,
    file_name VARCHAR(255) NOT NULL,
    file_size BIGINT NOT NULL,
    chunk_size BIGINT NOT NULL,
    total_chunks INT NOT NULL,
    status VARCHAR(20) NOT NULL DEFAULT 'UPLOADING',
    error_msg TEXT,
    gmt_create DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    gmt_modified DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_upload_id (upload_id),
    INDEX idx_session_status_modified (status, gmt_modified)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='Chunk upload session';

CREATE TABLE IF NOT EXISTS transcript_segment (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    file_id BIGINT NOT NULL,
    segment_index INT NOT NULL,
    start_time DOUBLE NOT NULL,
    end_time DOUBLE NOT NULL,
    content TEXT,
    gmt_create DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uk_file_segment (file_id, segment_index)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='ASR transcript segment';

CREATE TABLE IF NOT EXISTS video_summary (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    file_id BIGINT NOT NULL,
    summary TEXT,
    keywords VARCHAR(1000),
    chapters TEXT,
    prompt_version VARCHAR(50),
    model_name VARCHAR(100),
    gmt_create DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    gmt_modified DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_summary_file (file_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='Legacy video summary';
