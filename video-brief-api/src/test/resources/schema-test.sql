CREATE TABLE IF NOT EXISTS tb_user (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    phone VARCHAR(20) NOT NULL UNIQUE,
    password VARCHAR(255) NOT NULL,
    nickname VARCHAR(50),
    avatar_url VARCHAR(500),
    gmt_create DATETIME DEFAULT CURRENT_TIMESTAMP,
    gmt_modified DATETIME DEFAULT CURRENT_TIMESTAMP
);

-- M1 tables
CREATE TABLE IF NOT EXISTS file_object (
    id          BIGINT AUTO_INCREMENT PRIMARY KEY,
    file_md5    VARCHAR(64)  NOT NULL,
    file_name   VARCHAR(255) NOT NULL,
    file_size   BIGINT       NOT NULL,
    content_type VARCHAR(100),
    object_key  VARCHAR(500) NOT NULL,
    bucket      VARCHAR(100) NOT NULL DEFAULT 'videobrief',
    gmt_create  DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    gmt_modified DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uk_file_md5 (file_md5)
);

CREATE TABLE IF NOT EXISTS user_video (
    id          BIGINT AUTO_INCREMENT PRIMARY KEY,
    user_id     BIGINT       NOT NULL,
    file_id     BIGINT       NOT NULL,
    video_title VARCHAR(200),
    gmt_create  DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    gmt_modified DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uk_user_file (user_id, file_id)
);

CREATE TABLE IF NOT EXISTS video_analysis_task (
    id            BIGINT AUTO_INCREMENT PRIMARY KEY,
    file_id       BIGINT       NOT NULL,
    user_video_id BIGINT       NOT NULL,
    status        VARCHAR(20)  NOT NULL DEFAULT 'WAITING',
    current_step  VARCHAR(50),
    progress      INT          NOT NULL DEFAULT 0,
    retry_count   INT          NOT NULL DEFAULT 0,
    error_msg     TEXT,
    pipeline_version VARCHAR(50) NOT NULL DEFAULT 'v1',
    quality_status VARCHAR(20) NOT NULL DEFAULT 'PENDING',
    context_version VARCHAR(64),
    lease_owner VARCHAR(100),
    lease_expires_at DATETIME,
    version INT NOT NULL DEFAULT 0,
    gmt_create    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    gmt_modified  DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uk_task_file (file_id)
);

-- M2 upload_session
CREATE TABLE IF NOT EXISTS upload_session (
    id            BIGINT AUTO_INCREMENT PRIMARY KEY,
    upload_id     VARCHAR(36)  NOT NULL,
    user_id       BIGINT       NOT NULL,
    file_md5      VARCHAR(64)  NOT NULL,
    file_name     VARCHAR(255) NOT NULL,
    file_size     BIGINT       NOT NULL,
    chunk_size    BIGINT       NOT NULL,
    total_chunks  INT          NOT NULL,
    auto_analyze BOOLEAN NOT NULL DEFAULT TRUE,
    version INT NOT NULL DEFAULT 0,
    cleanup_status VARCHAR(20) NOT NULL DEFAULT 'NONE',
    cleanup_attempt_count INT NOT NULL DEFAULT 0,
    cleanup_next_attempt_at DATETIME,
    cleanup_error CLOB,
    status        VARCHAR(20)  NOT NULL DEFAULT 'UPLOADING',
    error_msg     TEXT,
    gmt_create    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    gmt_modified  DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uk_upload_id (upload_id)
);

-- M4 tables
CREATE TABLE IF NOT EXISTS transcript_segment (
    id              BIGINT AUTO_INCREMENT PRIMARY KEY,
    file_id         BIGINT       NOT NULL,
    segment_index   INT          NOT NULL,
    start_time      DOUBLE       NOT NULL,
    end_time        DOUBLE       NOT NULL,
    content         TEXT,
    gmt_create      DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uk_file_segment (file_id, segment_index)
);

CREATE TABLE IF NOT EXISTS video_summary (
    id              BIGINT AUTO_INCREMENT PRIMARY KEY,
    file_id         BIGINT       NOT NULL,
    summary         TEXT,
    keywords        VARCHAR(1000),
    chapters        TEXT,
    prompt_version  VARCHAR(50),
    model_name      VARCHAR(100),
    gmt_create      DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    gmt_modified    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uk_summary_file (file_id)
);

CREATE TABLE IF NOT EXISTS ocr_segment (
    id BIGINT AUTO_INCREMENT PRIMARY KEY, file_id BIGINT NOT NULL, frame_index INT NOT NULL,
    timestamp_ms BIGINT NOT NULL, frame_object_key VARCHAR(500), content CLOB, confidence DOUBLE,
    gmt_create DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE(file_id, frame_index)
);

CREATE TABLE IF NOT EXISTS video_context_segment (
    id BIGINT AUTO_INCREMENT PRIMARY KEY, file_id BIGINT NOT NULL, segment_index INT NOT NULL,
    start_ms BIGINT NOT NULL, end_ms BIGINT NOT NULL, transcript CLOB, ocr_text CLOB,
    evidence_ids CLOB, context_hash VARCHAR(64) NOT NULL,
    gmt_create DATETIME DEFAULT CURRENT_TIMESTAMP, gmt_modified DATETIME DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(file_id, segment_index)
);

CREATE TABLE IF NOT EXISTS agent_run (
    id BIGINT AUTO_INCREMENT PRIMARY KEY, file_id BIGINT NOT NULL, user_video_id BIGINT NOT NULL,
    request_user_id BIGINT NOT NULL, goal VARCHAR(500) NOT NULL, goal_hash VARCHAR(64) NOT NULL,
    artifact_types VARCHAR(500) NOT NULL, request_key VARCHAR(64) NOT NULL UNIQUE,
    visibility VARCHAR(20) NOT NULL DEFAULT 'PRIVATE',
    status VARCHAR(20) DEFAULT 'WAITING', current_phase VARCHAR(50), progress INT DEFAULT 0,
    replan_count INT DEFAULT 0, max_replans INT DEFAULT 2, model_call_count INT DEFAULT 0,
    reused_call_count INT DEFAULT 0, quality_status VARCHAR(20) DEFAULT 'PENDING', error_msg CLOB,
    pipeline_version VARCHAR(50), model_profile VARCHAR(100), context_version VARCHAR(64),
    lease_owner VARCHAR(100), lease_expires_at DATETIME, version INT DEFAULT 0,
    gmt_create DATETIME DEFAULT CURRENT_TIMESTAMP, gmt_modified DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS agent_step (
    id BIGINT AUTO_INCREMENT PRIMARY KEY, run_id BIGINT NOT NULL, step_key VARCHAR(100) NOT NULL,
    step_type VARCHAR(50), dependencies_json CLOB, status VARCHAR(20), attempt_no INT DEFAULT 0,
    input_hash VARCHAR(64), output_json CLOB, evidence_ids CLOB, error_msg CLOB,
    gmt_create DATETIME DEFAULT CURRENT_TIMESTAMP, gmt_modified DATETIME DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(run_id, step_key, attempt_no)
);

CREATE TABLE IF NOT EXISTS analysis_checkpoint (
    id BIGINT AUTO_INCREMENT PRIMARY KEY, scope_type VARCHAR(20), scope_id BIGINT,
    stage_key VARCHAR(50), item_key VARCHAR(100) DEFAULT '', input_hash VARCHAR(64),
    status VARCHAR(20), output_json CLOB, output_object_key VARCHAR(500), output_hash VARCHAR(64),
    version INT DEFAULT 1, gmt_create DATETIME DEFAULT CURRENT_TIMESTAMP,
    gmt_modified DATETIME DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(scope_type, scope_id, stage_key, item_key, input_hash, version)
);

CREATE TABLE IF NOT EXISTS model_invocation (
    id BIGINT AUTO_INCREMENT PRIMARY KEY, run_id BIGINT, parse_task_id BIGINT,
    stage_key VARCHAR(100), idempotency_key VARCHAR(64), provider VARCHAR(100), model_name VARCHAR(100),
    prompt_version VARCHAR(50),
    status VARCHAR(20), retry_count INT DEFAULT 0, latency_ms BIGINT, prompt_tokens INT,
    completion_tokens INT, checkpoint_reused BOOLEAN DEFAULT FALSE, response_json CLOB,
    error_code VARCHAR(50), error_msg CLOB, gmt_create DATETIME DEFAULT CURRENT_TIMESTAMP,
    gmt_modified DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS structured_artifact (
    id BIGINT AUTO_INCREMENT PRIMARY KEY, run_id BIGINT NOT NULL, file_id BIGINT NOT NULL,
    schema_version VARCHAR(50), artifact_type VARCHAR(50), content_json CLOB, content_hash VARCHAR(64),
    quality_status VARCHAR(20), gmt_create DATETIME DEFAULT CURRENT_TIMESTAMP,
    gmt_modified DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE(run_id, artifact_type)
);

CREATE TABLE IF NOT EXISTS message_outbox (
    id BIGINT AUTO_INCREMENT PRIMARY KEY, event_key VARCHAR(64) NOT NULL UNIQUE,
    aggregate_type VARCHAR(30) NOT NULL, aggregate_id BIGINT NOT NULL,
    aggregate_version INT NOT NULL, event_type VARCHAR(50) NOT NULL,
    exchange_name VARCHAR(200) NOT NULL, routing_key VARCHAR(200) NOT NULL,
    payload_json CLOB NOT NULL, status VARCHAR(20) NOT NULL DEFAULT 'PENDING',
    attempt_count INT NOT NULL DEFAULT 0, next_attempt_at DATETIME NOT NULL,
    lease_owner VARCHAR(100), batch_token VARCHAR(36), lease_expires_at DATETIME, version INT NOT NULL DEFAULT 0,
    published_at DATETIME, last_error VARCHAR(1000),
    gmt_create DATETIME DEFAULT CURRENT_TIMESTAMP, gmt_modified DATETIME DEFAULT CURRENT_TIMESTAMP
);
