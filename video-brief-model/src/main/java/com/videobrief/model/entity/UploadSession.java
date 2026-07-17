package com.videobrief.model.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

import java.time.LocalDateTime;

/**
 * 上传会话实体 — 分片上传追踪
 */
@Data
@TableName("upload_session")
public class UploadSession {

    @TableId(type = IdType.AUTO)
    private Long id;
    private String uploadId;
    private Long userId;
    private String fileMd5;
    private String fileName;
    private Long fileSize;
    private Long chunkSize;
    private Integer totalChunks;
    private Boolean autoAnalyze;
    private Integer version;
    private String cleanupStatus;
    private Integer cleanupAttemptCount;
    private LocalDateTime cleanupNextAttemptAt;
    private String cleanupError;
    private String status; // UPLOADING / MERGING / COMPLETED / FAILED / ABANDONED
    private String errorMsg;
    private LocalDateTime gmtCreate;
    private LocalDateTime gmtModified;
}
