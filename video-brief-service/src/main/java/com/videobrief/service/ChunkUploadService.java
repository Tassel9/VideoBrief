package com.videobrief.service;

import com.videobrief.model.dto.ChunkInitDTO;
import com.videobrief.model.vo.ChunkInitVO;
import com.videobrief.model.vo.ChunkProgressVO;
import com.videobrief.model.vo.UploadResultVO;

import java.io.InputStream;

/**
 * 分片上传服务接口
 */
public interface ChunkUploadService {

    /**
     * 初始化分片上传会话
     */
    ChunkInitVO initUpload(Long userId, ChunkInitDTO dto);

    /**
     * 上传单个分片
     */
    void uploadChunk(Long userId, String uploadId, int chunkIndex, String chunkMd5,
                     InputStream inputStream, long chunkSize);

    /**
     * 查询上传进度
     */
    ChunkProgressVO getProgress(Long userId, String uploadId);

    /**
     * 完成合并并创建视频记录
     */
    UploadResultVO completeUpload(Long userId, String uploadId);
}
