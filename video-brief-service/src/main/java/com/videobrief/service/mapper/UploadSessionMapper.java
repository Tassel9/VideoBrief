package com.videobrief.service.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.videobrief.model.entity.UploadSession;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Select;
import org.apache.ibatis.annotations.Update;

import java.util.List;

/**
 * 上传会话 Mapper
 */
@Mapper
public interface UploadSessionMapper extends BaseMapper<UploadSession> {

    @Select("""
            SELECT id, upload_id, user_id, file_md5, file_name, file_size, chunk_size, total_chunks,
                   auto_analyze, version, cleanup_status, cleanup_attempt_count,
                   cleanup_next_attempt_at, cleanup_error, status, error_msg, gmt_create, gmt_modified
            FROM upload_session
            WHERE upload_id = #{uploadId}
            """)
    UploadSession selectByUploadId(String uploadId);

    @Select("""
            SELECT id, upload_id, user_id, file_md5, file_name, file_size, chunk_size, total_chunks,
                   auto_analyze, version, cleanup_status, cleanup_attempt_count,
                   cleanup_next_attempt_at, cleanup_error, status, error_msg, gmt_create, gmt_modified
            FROM upload_session
            WHERE user_id = #{userId} AND file_md5 = #{fileMd5} AND file_size = #{fileSize}
              AND status IN ('UPLOADING', 'FAILED')
            ORDER BY gmt_modified DESC
            LIMIT 1
            """)
    UploadSession selectResumable(Long userId, String fileMd5, Long fileSize);

    @Update("""
            UPDATE upload_session
            SET status = #{status}, error_msg = #{errorMsg}, gmt_modified = NOW()
            WHERE upload_id = #{uploadId}
            """)
    int updateStatus(String uploadId, String status, String errorMsg);

    @Update("""
            UPDATE upload_session
            SET status = 'MERGING', error_msg = NULL, gmt_modified = NOW()
            WHERE upload_id = #{uploadId} AND status IN ('UPLOADING', 'FAILED')
            """)
    int markMerging(String uploadId);

    @Select("""
            SELECT * FROM upload_session
            WHERE (
                status IN ('UPLOADING', 'FAILED', 'MERGING') AND cleanup_status = 'NONE'
                AND gmt_modified < TIMESTAMPADD(HOUR, -#{cleanupHours}, NOW())
            ) OR (
                status = 'ABANDONED' AND cleanup_status = 'FAILED'
                AND cleanup_next_attempt_at <= NOW()
            ) OR (
                status = 'ABANDONED' AND cleanup_status = 'CLEANING'
                AND cleanup_next_attempt_at < NOW()
            )
            ORDER BY gmt_modified ASC LIMIT #{limit}
            """)
    List<UploadSession> selectCleanupCandidates(int cleanupHours, int limit);

    @Update("""
            UPDATE upload_session
            SET status = 'ABANDONED', cleanup_status = 'CLEANING',
                cleanup_next_attempt_at = TIMESTAMPADD(SECOND, #{leaseSeconds}, NOW()),
                cleanup_error = NULL, version = version + 1, gmt_modified = NOW()
            WHERE id = #{id} AND version = #{version}
              AND ((status IN ('UPLOADING', 'FAILED', 'MERGING') AND cleanup_status = 'NONE'
                    AND gmt_modified < TIMESTAMPADD(HOUR, -#{cleanupHours}, NOW()))
                OR (status = 'ABANDONED' AND cleanup_status = 'FAILED' AND cleanup_next_attempt_at <= NOW())
                OR (status = 'ABANDONED' AND cleanup_status = 'CLEANING' AND cleanup_next_attempt_at < NOW()))
            """)
    int claimCleanup(Long id, Integer version, int cleanupHours, int leaseSeconds);

    @Update("""
            UPDATE upload_session
            SET cleanup_next_attempt_at = TIMESTAMPADD(SECOND, #{leaseSeconds}, NOW()), gmt_modified = NOW()
            WHERE id = #{id} AND cleanup_status = 'CLEANING' AND version = #{version}
              AND cleanup_next_attempt_at > NOW()
            """)
    int renewCleanup(Long id, Integer version, int leaseSeconds);

    @Update("""
            UPDATE upload_session
            SET cleanup_status = 'DONE', cleanup_next_attempt_at = NULL,
                cleanup_error = NULL, version = version + 1, gmt_modified = NOW()
            WHERE id = #{id} AND cleanup_status = 'CLEANING' AND version = #{version}
              AND cleanup_next_attempt_at > NOW()
            """)
    int finishCleanup(Long id, Integer version);

    @Update("""
            UPDATE upload_session
            SET cleanup_status = 'FAILED', cleanup_attempt_count = cleanup_attempt_count + 1,
                cleanup_next_attempt_at = TIMESTAMPADD(SECOND, #{delaySeconds}, NOW()),
                cleanup_error = #{error}, version = version + 1, gmt_modified = NOW()
            WHERE id = #{id} AND cleanup_status = 'CLEANING' AND version = #{version}
              AND cleanup_next_attempt_at > NOW()
            """)
    int failCleanup(Long id, Integer version, int delaySeconds, String error);
}
