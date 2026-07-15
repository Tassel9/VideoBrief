package com.videobrief.model.vo;

import lombok.Builder;
import lombok.Data;

import java.util.Set;

/**
 * 分片上传初始化结果 VO
 */
@Data
@Builder
public class ChunkInitVO {

    private String uploadId;
    private String fileMd5;
    private String fileName;
    private Long fileSize;
    private Long chunkSize;
    private Integer totalChunks;
    private Set<Integer> uploadedChunks;
    private String status;
    private Boolean instantUpload;
    private Boolean resumed;
    private Long userVideoId;
}
