-- ============================================================
-- VideoBrief 数据库建表 DDL
-- M1: 文件对象、用户视频、解析任务
-- M2: 上传会话（分片上传）
-- ============================================================

-- 全局文件对象表（按文件 MD5 去重）
CREATE TABLE IF NOT EXISTS file_object (
    id          BIGINT AUTO_INCREMENT PRIMARY KEY,
    file_md5    VARCHAR(64)  NOT NULL COMMENT '文件 MD5（小写）',
    file_name   VARCHAR(255) NOT NULL COMMENT '原始文件名',
    file_size   BIGINT       NOT NULL COMMENT '文件大小（字节）',
    content_type VARCHAR(100) COMMENT 'MIME 类型',
    object_key  VARCHAR(500) NOT NULL COMMENT 'MinIO 对象 key',
    bucket      VARCHAR(100) NOT NULL DEFAULT 'videobrief' COMMENT 'MinIO bucket',
    gmt_create  DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    gmt_modified DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_file_md5 (file_md5)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='全局文件对象表';

-- 用户视频关联表
CREATE TABLE IF NOT EXISTS user_video (
    id          BIGINT AUTO_INCREMENT PRIMARY KEY,
    user_id     BIGINT       NOT NULL COMMENT '用户 ID',
    file_id     BIGINT       NOT NULL COMMENT 'file_object.id',
    video_title VARCHAR(200) COMMENT '用户自定义标题',
    gmt_create  DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    gmt_modified DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_user_file (user_id, file_id),
    INDEX idx_user_create (user_id, gmt_create)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='用户视频关联表';

-- 视频解析任务表
CREATE TABLE IF NOT EXISTS video_analysis_task (
    id            BIGINT AUTO_INCREMENT PRIMARY KEY,
    file_id       BIGINT       NOT NULL COMMENT 'file_object.id',
    user_video_id BIGINT       NOT NULL COMMENT 'user_video.id',
    status        VARCHAR(20)  NOT NULL DEFAULT 'WAITING' COMMENT 'WAITING/PROCESSING/SUCCESS/FAILED',
    current_step  VARCHAR(50)  DEFAULT NULL COMMENT '当前步骤：EXTRACT_AUDIO/ASR/SUMMARY/DONE',
    progress      INT          NOT NULL DEFAULT 0 COMMENT '进度 0-100',
    retry_count   INT          NOT NULL DEFAULT 0 COMMENT '重试次数',
    error_msg     TEXT         COMMENT '错误信息',
    pipeline_version VARCHAR(50) NOT NULL DEFAULT 'v1' COMMENT '解析流水线版本',
    quality_status VARCHAR(20) NOT NULL DEFAULT 'PENDING' COMMENT 'PENDING/FULL/DEGRADED',
    lease_owner   VARCHAR(100) DEFAULT NULL COMMENT '处理租约持有者',
    lease_expires_at DATETIME DEFAULT NULL COMMENT '处理租约到期时间',
    version       INT NOT NULL DEFAULT 0 COMMENT '乐观锁版本',
    gmt_create    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    gmt_modified  DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_task_file (file_id),
    INDEX idx_task_status_modified (status, gmt_modified)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='视频解析任务表';

-- 上传会话表（M2 分片上传）
CREATE TABLE IF NOT EXISTS upload_session (
    id            BIGINT AUTO_INCREMENT PRIMARY KEY,
    upload_id     VARCHAR(36)  NOT NULL COMMENT '上传会话 UUID',
    user_id       BIGINT       NOT NULL COMMENT '用户 ID',
    file_md5      VARCHAR(64)  NOT NULL COMMENT '文件 MD5',
    file_name     VARCHAR(255) NOT NULL COMMENT '原始文件名',
    file_size     BIGINT       NOT NULL COMMENT '文件大小（字节）',
    chunk_size    BIGINT       NOT NULL COMMENT '分片大小',
    total_chunks  INT          NOT NULL COMMENT '分片总数',
    auto_analyze  TINYINT(1)   NOT NULL DEFAULT 1 COMMENT '完成后自动分析',
    status        VARCHAR(20)  NOT NULL DEFAULT 'UPLOADING' COMMENT 'UPLOADING/MERGING/COMPLETED/FAILED/ABANDONED',
    error_msg     TEXT         COMMENT '错误信息',
    gmt_create    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    gmt_modified  DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_upload_id (upload_id),
    INDEX idx_session_status_modified (status, gmt_modified)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='上传会话表';

-- 字幕片段表（M4）
CREATE TABLE IF NOT EXISTS transcript_segment (
    id              BIGINT AUTO_INCREMENT PRIMARY KEY,
    file_id         BIGINT       NOT NULL COMMENT 'file_object.id',
    segment_index   INT          NOT NULL COMMENT '片段序号',
    start_time      DOUBLE       NOT NULL COMMENT '开始时间（秒）',
    end_time        DOUBLE       NOT NULL COMMENT '结束时间（秒）',
    content         TEXT         COMMENT '字幕内容',
    gmt_create      DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uk_file_segment (file_id, segment_index)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='字幕片段表';

-- 视频摘要表（M4）
CREATE TABLE IF NOT EXISTS video_summary (
    id              BIGINT AUTO_INCREMENT PRIMARY KEY,
    file_id         BIGINT       NOT NULL COMMENT 'file_object.id',
    summary         TEXT         COMMENT '全文摘要',
    keywords        VARCHAR(1000) COMMENT '关键词 JSON 数组',
    chapters        TEXT         COMMENT '章节 JSON 数组',
    prompt_version  VARCHAR(50)  COMMENT 'Prompt 版本',
    model_name      VARCHAR(100) COMMENT '模型名称',
    gmt_create      DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    gmt_modified    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_summary_file (file_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='视频摘要表';

-- ============================================================
-- V2: OCR、融合上下文、Agent、Checkpoint 与调用审计
-- ============================================================

CREATE TABLE IF NOT EXISTS ocr_segment (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    file_id BIGINT NOT NULL,
    frame_index INT NOT NULL,
    timestamp_ms BIGINT NOT NULL,
    frame_object_key VARCHAR(500),
    content TEXT,
    confidence DOUBLE,
    gmt_create DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uk_ocr_file_frame (file_id, frame_index),
    INDEX idx_ocr_file_time (file_id, timestamp_ms)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='关键帧 OCR 证据';

CREATE TABLE IF NOT EXISTS video_context_segment (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    file_id BIGINT NOT NULL,
    segment_index INT NOT NULL,
    start_ms BIGINT NOT NULL,
    end_ms BIGINT NOT NULL,
    transcript LONGTEXT,
    ocr_text LONGTEXT,
    evidence_ids LONGTEXT,
    context_hash VARCHAR(64) NOT NULL,
    gmt_create DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    gmt_modified DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_context_file_segment (file_id, segment_index),
    INDEX idx_context_file_range (file_id, start_ms, end_ms)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='多模态时间窗上下文';

CREATE TABLE IF NOT EXISTS agent_run (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    file_id BIGINT NOT NULL,
    user_video_id BIGINT NOT NULL,
    request_user_id BIGINT NOT NULL,
    goal VARCHAR(500) NOT NULL,
    goal_hash VARCHAR(64) NOT NULL,
    artifact_types VARCHAR(500) NOT NULL,
    request_key VARCHAR(64) NOT NULL,
    status VARCHAR(20) NOT NULL DEFAULT 'WAITING',
    current_phase VARCHAR(50),
    progress INT NOT NULL DEFAULT 0,
    replan_count INT NOT NULL DEFAULT 0,
    max_replans INT NOT NULL DEFAULT 2,
    model_call_count INT NOT NULL DEFAULT 0,
    reused_call_count INT NOT NULL DEFAULT 0,
    quality_status VARCHAR(20) NOT NULL DEFAULT 'PENDING',
    error_msg TEXT,
    pipeline_version VARCHAR(50) NOT NULL,
    model_profile VARCHAR(100) NOT NULL,
    context_version VARCHAR(64),
    lease_owner VARCHAR(100),
    lease_expires_at DATETIME,
    version INT NOT NULL DEFAULT 0,
    gmt_create DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    gmt_modified DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_agent_request (request_key),
    INDEX idx_agent_status_lease (status, lease_expires_at),
    INDEX idx_agent_file (file_id, gmt_create)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='Agent 分析运行';

CREATE TABLE IF NOT EXISTS agent_step (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    run_id BIGINT NOT NULL,
    step_key VARCHAR(100) NOT NULL,
    step_type VARCHAR(50) NOT NULL,
    dependencies_json LONGTEXT,
    status VARCHAR(20) NOT NULL,
    attempt_no INT NOT NULL DEFAULT 0,
    input_hash VARCHAR(64) NOT NULL,
    output_json LONGTEXT,
    evidence_ids LONGTEXT,
    error_msg TEXT,
    gmt_create DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    gmt_modified DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_agent_step_attempt (run_id, step_key, attempt_no),
    INDEX idx_agent_step_status (run_id, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='Agent 执行步骤';

CREATE TABLE IF NOT EXISTS analysis_checkpoint (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    scope_type VARCHAR(20) NOT NULL,
    scope_id BIGINT NOT NULL,
    stage_key VARCHAR(50) NOT NULL,
    item_key VARCHAR(100) NOT NULL DEFAULT '',
    input_hash VARCHAR(64) NOT NULL,
    status VARCHAR(20) NOT NULL,
    output_json LONGTEXT,
    output_object_key VARCHAR(500),
    output_hash VARCHAR(64),
    version INT NOT NULL DEFAULT 1,
    gmt_create DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    gmt_modified DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_checkpoint_version (scope_type, scope_id, stage_key, item_key, input_hash, version),
    INDEX idx_checkpoint_lookup (scope_type, scope_id, stage_key, item_key, input_hash, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='阶段级 Checkpoint';

CREATE TABLE IF NOT EXISTS model_invocation (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    run_id BIGINT,
    parse_task_id BIGINT,
    stage_key VARCHAR(100) NOT NULL,
    idempotency_key VARCHAR(64) NOT NULL,
    provider VARCHAR(100) NOT NULL,
    model_name VARCHAR(100) NOT NULL,
    status VARCHAR(20) NOT NULL,
    retry_count INT NOT NULL DEFAULT 0,
    latency_ms BIGINT,
    prompt_tokens INT,
    completion_tokens INT,
    checkpoint_reused TINYINT(1) NOT NULL DEFAULT 0,
    response_json LONGTEXT,
    error_code VARCHAR(50),
    error_msg TEXT,
    gmt_create DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    gmt_modified DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    INDEX idx_invocation_key_status (idempotency_key, status),
    INDEX idx_invocation_run (run_id, checkpoint_reused)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='模型调用审计';

CREATE TABLE IF NOT EXISTS structured_artifact (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    run_id BIGINT NOT NULL,
    file_id BIGINT NOT NULL,
    schema_version VARCHAR(50) NOT NULL,
    artifact_type VARCHAR(50) NOT NULL,
    content_json LONGTEXT NOT NULL,
    content_hash VARCHAR(64) NOT NULL,
    quality_status VARCHAR(20) NOT NULL,
    gmt_create DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    gmt_modified DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_artifact_run_type (run_id, artifact_type)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='结构化分析产物';
