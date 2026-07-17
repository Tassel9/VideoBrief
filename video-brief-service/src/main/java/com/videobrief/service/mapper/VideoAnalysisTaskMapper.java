package com.videobrief.service.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.videobrief.model.entity.VideoAnalysisTask;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Select;
import org.apache.ibatis.annotations.Update;

import java.util.List;

/**
 * 视频解析任务 Mapper
 */
@Mapper
public interface VideoAnalysisTaskMapper extends BaseMapper<VideoAnalysisTask> {

    @Select("""
            SELECT * FROM video_analysis_task
            WHERE status IN ('WAITING', 'RETRYING')
              AND gmt_modified < TIMESTAMPADD(SECOND, -#{staleSeconds}, NOW())
            ORDER BY id LIMIT #{limit}
            """)
    List<VideoAnalysisTask> selectDispatchCandidates(int staleSeconds, int limit);

    @Select("""
            SELECT id, file_id, user_video_id, status, current_step, progress, retry_count, error_msg,
                   pipeline_version, quality_status, context_version, lease_owner, lease_expires_at, version,
                   gmt_create, gmt_modified
            FROM video_analysis_task
            WHERE file_id = #{fileId}
            """)
    VideoAnalysisTask selectByFileId(Long fileId);

    @Update("""
            UPDATE video_analysis_task
            SET status = 'RETRYING', error_msg = NULL, version = version + 1, gmt_modified = NOW()
            WHERE id = #{id} AND status = 'FAILED' AND version = #{version}
            """)
    int resetFailedForRetry(Long id, Integer version);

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
            SET lease_expires_at = TIMESTAMPADD(SECOND, #{leaseSeconds}, NOW()), gmt_modified = NOW()
            WHERE id = #{id} AND status = 'PROCESSING' AND lease_owner = #{owner}
              AND version = #{version} AND lease_expires_at > NOW()
            """)
    int renewLease(Long id, String owner, Integer version, int leaseSeconds);

    @Select("""
            SELECT * FROM video_analysis_task
            WHERE id = #{id} AND status = 'PROCESSING' AND lease_owner = #{owner}
              AND version = #{version} AND lease_expires_at > NOW()
            FOR UPDATE
            """)
    VideoAnalysisTask lockOwnedLease(Long id, String owner, Integer version);

    @Update("""
            UPDATE video_analysis_task
            SET current_step = #{step}, progress = #{progress}, gmt_modified = NOW()
            WHERE id = #{id} AND status = 'PROCESSING' AND lease_owner = #{owner}
              AND version = #{version} AND lease_expires_at > NOW()
            """)
    int updateStepFenced(Long id, String owner, Integer version, String step, Integer progress);

    @Update("""
            UPDATE video_analysis_task
            SET status = #{status}, current_step = #{step}, progress = #{progress},
                quality_status = #{qualityStatus}, error_msg = #{errorMsg},
                lease_owner = NULL, lease_expires_at = NULL, gmt_modified = NOW()
            WHERE id = #{id} AND status = 'PROCESSING' AND lease_owner = #{owner}
              AND version = #{version} AND lease_expires_at > NOW()
            """)
    int finishFenced(Long id, String owner, Integer version, String status, String step,
                     Integer progress, String qualityStatus, String errorMsg);

    @Update("""
            UPDATE video_analysis_task
            SET status = 'RETRYING', retry_count = #{retryCount}, error_msg = #{errorMsg},
                lease_owner = NULL, lease_expires_at = NULL, version = version + 1, gmt_modified = NOW()
            WHERE id = #{id} AND status = 'PROCESSING' AND lease_owner = #{owner}
              AND version = #{version} AND lease_expires_at > NOW()
            """)
    int scheduleRetryFenced(Long id, String owner, Integer version, Integer retryCount, String errorMsg);

    @Update("""
            UPDATE video_analysis_task
            SET context_version = #{contextVersion}, gmt_modified = NOW()
            WHERE id = #{id} AND status = 'PROCESSING' AND lease_owner = #{owner}
              AND version = #{version} AND lease_expires_at > NOW()
            """)
    int setContextVersionFenced(Long id, String owner, Integer version, String contextVersion);

    @Update("""
            UPDATE video_analysis_task
            SET status = #{status}, error_msg = #{errorMsg}, gmt_modified = NOW()
            WHERE id = #{id}
            """)
    int updateStatus(Long id, String status, String errorMsg);
}
