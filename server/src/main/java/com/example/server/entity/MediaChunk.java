package com.example.server.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

import java.time.LocalDateTime;

@Data
@TableName("media_chunks")
public class MediaChunk {

    @TableId(type = IdType.AUTO)
    private Long id;

    private Long mediaId;
    private Long userId;
    private Integer chunkIndex;
    private String content;
    private String contentHash;
    private String vectorId;
    private String embeddingModel;
    private Integer embeddingDimension;
    private Long startTimeMs;
    private Long endTimeMs;
    private LocalDateTime createdAt;
    private LocalDateTime updatedAt;
}
