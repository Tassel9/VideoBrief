package com.videobrief.model.vo;

import lombok.Builder;
import lombok.Data;

import java.util.Set;

/**
 * 分片上传进度 VO
 */
@Data
@Builder
public class ChunkProgressVO {

    private String uploadId;
    private String fileName;
    private Long fileSize;
    private Long chunkSize;
    private Integer totalChunks;
    private Integer uploadedCount;
    private Set<Integer> uploadedChunks;
    private double progressPercent;
}
