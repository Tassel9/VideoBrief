package com.example.server.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;
import java.time.LocalDateTime;

@Data
@TableName("media_files")
public class MediaFile {

    @TableId(type = IdType.AUTO)
    private Long id;

    private Long userId;

    private String filename;
    private String status;
    private String filePath;
    private String contentHash;

    private String aiSummary;
    private String transcriptText;
    private String coverUrl;

    // 既有 /rag 链路与 RagSchemaInitializer 使用的持久化字段。
    private String ragIndexStatus;
    private String ragIndexError;
    private LocalDateTime ragIndexedAt;
    private Integer ragChunkCount;
    private String embeddingModel;
    private Integer embeddingDimension;

    private LocalDateTime uploadTime;
}
