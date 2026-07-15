package com.videobrief.service.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.videobrief.model.entity.VideoAnalysisTask;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Select;
import org.apache.ibatis.annotations.Update;

/**
 * 视频解析任务 Mapper
 */
@Mapper
public interface VideoAnalysisTaskMapper extends BaseMapper<VideoAnalysisTask> {

    @Select("""
            SELECT id, file_id, user_video_id, status, current_step, progress, retry_count, error_msg,
                   pipeline_version, quality_status, lease_owner, lease_expires_at, version,
                   gmt_create, gmt_modified
            FROM video_analysis_task
            WHERE file_id = #{fileId}
            """)
    VideoAnalysisTask selectByFileId(Long fileId);

    @Update("""
            UPDATE video_analysis_task
            SET status = 'PROCESSING', current_step = 'EXTRACT_AUDIO', gmt_modified = NOW()
            WHERE id = #{id} AND status = 'WAITING'
            """)
    int markProcessingIfWaiting(Long id);

    @Update("""
            UPDATE video_analysis_task
            SET status = 'PROCESSING', lease_owner = #{owner}, lease_expires_at = #{leaseExpiresAt},
                version = version + 1, gmt_modified = NOW()
            WHERE id = #{id}
              AND (status IN ('WAITING', 'RETRYING')
                   OR (status = 'PROCESSING' AND lease_expires_at < #{now}))
            """)
    int claimLease(Long id, String owner, java.time.LocalDateTime leaseExpiresAt,
                   java.time.LocalDateTime now);

    @Update("""
            UPDATE video_analysis_task
            SET lease_expires_at = #{leaseExpiresAt}, gmt_modified = NOW()
            WHERE id = #{id} AND status = 'PROCESSING' AND lease_owner = #{owner}
            """)
    int renewLease(Long id, String owner, java.time.LocalDateTime leaseExpiresAt);

    @Update("""
            UPDATE video_analysis_task
            SET status = #{status}, current_step = #{step}, progress = #{progress},
                quality_status = #{qualityStatus}, error_msg = #{errorMsg},
                lease_owner = NULL, lease_expires_at = NULL, gmt_modified = NOW()
            WHERE id = #{id}
            """)
    int finish(Long id, String status, String step, Integer progress,
               String qualityStatus, String errorMsg);

    @Update("""
            UPDATE video_analysis_task
            SET status = #{status}, error_msg = #{errorMsg}, gmt_modified = NOW()
            WHERE id = #{id}
            """)
    int updateStatus(Long id, String status, String errorMsg);
}
