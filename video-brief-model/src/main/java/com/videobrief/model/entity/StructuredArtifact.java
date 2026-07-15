package com.videobrief.model.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

import java.time.LocalDateTime;

@Data
@TableName("structured_artifact")
public class StructuredArtifact {
    @TableId(type = IdType.AUTO)
    private Long id;
    private Long runId;
    private Long fileId;
    private String schemaVersion;
    private String artifactType;
    private String contentJson;
    private String contentHash;
    private String qualityStatus;
    private LocalDateTime gmtCreate;
    private LocalDateTime gmtModified;
}
