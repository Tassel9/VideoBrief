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
