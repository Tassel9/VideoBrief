package com.videobrief.service.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.videobrief.model.entity.AgentRun;
import com.videobrief.model.vo.AnalysisRunStatusRow;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Select;
import org.apache.ibatis.annotations.Update;

import java.time.LocalDateTime;
import java.util.List;

@Mapper
public interface AgentRunMapper extends BaseMapper<AgentRun> {
    @Select("""
            SELECT * FROM agent_run
            WHERE status IN ('WAITING', 'RETRYING')
              AND gmt_modified < TIMESTAMPADD(SECOND, -#{staleSeconds}, NOW())
            ORDER BY id LIMIT #{limit}
            """)
    List<AgentRun> selectDispatchCandidates(int staleSeconds, int limit);

    @Select("""
            SELECT ar.* FROM agent_run ar
            JOIN video_analysis_task vat ON vat.file_id = ar.file_id
            WHERE ar.status = 'WAITING_CONTEXT' AND vat.status = 'SUCCESS'
              AND vat.context_version IS NOT NULL
            ORDER BY ar.id LIMIT #{limit}
            """)
    List<AgentRun> selectContextReadyCandidates(int limit);
    @Select("""
            SELECT * FROM agent_run WHERE request_key = #{requestKey}
            ORDER BY id DESC LIMIT 1
            """)
    AgentRun selectByRequestKey(String requestKey);

    @Select("""
            SELECT ar.id AS run_id, ar.file_id, ar.status, ar.current_phase, ar.progress,
                   ar.replan_count, ar.max_replans, ar.model_call_count, ar.reused_call_count,
                   ar.quality_status, ar.error_msg, vat.context_version,
                   ar.gmt_create, ar.gmt_modified,
                   vat.status AS parse_status, vat.current_step AS parse_current_step,
                   vat.progress AS parse_progress, vat.retry_count AS parse_retry_count
            FROM user_video uv
            JOIN agent_run ar ON ar.id = #{runId} AND ar.file_id = uv.file_id
            LEFT JOIN video_analysis_task vat ON vat.file_id = ar.file_id
            WHERE uv.id = #{userVideoId} AND uv.user_id = #{userId}
              AND (ar.visibility = 'GLOBAL_DEFAULT' OR ar.request_user_id = #{userId})
            LIMIT 1
            """)
    AnalysisRunStatusRow selectAuthorizedStatus(Long userId, Long userVideoId, Long runId);

    @Select("""
            SELECT COUNT(*) FROM agent_run
            WHERE request_user_id = #{userId}
              AND status IN ('WAITING_CONTEXT', 'WAITING', 'PROCESSING', 'RETRYING')
            """)
    int countNonTerminalByUserId(Long userId);

    @Select("SELECT * FROM agent_run WHERE file_id = #{fileId} AND status = 'WAITING_CONTEXT' ORDER BY id")
    List<AgentRun> selectWaitingByFileId(Long fileId);

    @Update("""
            UPDATE agent_run
            SET status = 'PROCESSING', lease_owner = #{owner}, lease_expires_at = #{leaseExpiresAt},
                version = version + 1, gmt_modified = NOW()
            WHERE id = #{id}
              AND (status IN ('WAITING', 'RETRYING')
                   OR (status = 'PROCESSING' AND lease_expires_at < #{now}))
            """)
    int claimLease(Long id, String owner, LocalDateTime leaseExpiresAt, LocalDateTime now);

    @Update("""
            UPDATE agent_run
            SET lease_expires_at = TIMESTAMPADD(SECOND, #{leaseSeconds}, NOW()), gmt_modified = NOW()
            WHERE id = #{id} AND status = 'PROCESSING' AND lease_owner = #{owner}
              AND version = #{version} AND lease_expires_at > NOW()
            """)
    int renewLease(Long id, String owner, Integer version, int leaseSeconds);

    @Select("""
            SELECT * FROM agent_run
            WHERE id = #{id} AND status = 'PROCESSING' AND lease_owner = #{owner}
              AND version = #{version} AND lease_expires_at > NOW()
            FOR UPDATE
            """)
    AgentRun lockOwnedLease(Long id, String owner, Integer version);

    @Update("""
            UPDATE agent_run
            SET status = #{status}, current_phase = #{phase}, progress = #{progress},
                quality_status = #{qualityStatus}, error_msg = #{errorMsg}, gmt_modified = NOW()
            WHERE id = #{id} AND status = 'PROCESSING' AND lease_owner = #{owner}
              AND version = #{version} AND lease_expires_at > NOW()
            """)
    int updatePhaseFenced(Long id, String owner, Integer version, String status, String phase,
                          Integer progress, String qualityStatus, String errorMsg);

    @Update("""
            UPDATE agent_run
            SET status = #{status}, current_phase = #{phase}, progress = #{progress},
                replan_count = #{replanCount}, model_call_count = #{modelCallCount},
                reused_call_count = #{reusedCallCount}, quality_status = #{qualityStatus},
                context_version = #{contextVersion}, error_msg = #{errorMsg},
                lease_owner = NULL, lease_expires_at = NULL, gmt_modified = NOW()
            WHERE id = #{id} AND status = 'PROCESSING' AND lease_owner = #{owner}
              AND version = #{version} AND lease_expires_at > NOW()
            """)
    int finishFenced(Long id, String owner, Integer version, String status, String phase,
                     Integer progress, Integer replanCount, Integer modelCallCount,
                     Integer reusedCallCount, String qualityStatus, String contextVersion,
                     String errorMsg);

    @Update("""
            UPDATE agent_run
            SET status = 'RETRYING', current_phase = 'ERROR', error_msg = #{errorMsg},
                lease_owner = NULL, lease_expires_at = NULL, version = version + 1,
                gmt_modified = NOW()
            WHERE id = #{id} AND status = 'PROCESSING' AND lease_owner = #{owner}
              AND version = #{version} AND lease_expires_at > NOW()
            """)
    int scheduleRetryFenced(Long id, String owner, Integer version, String errorMsg);

    @Update("""
            UPDATE agent_run
            SET status = 'WAITING', current_phase = 'PLAN', progress = 50,
                error_msg = NULL, lease_owner = NULL, lease_expires_at = NULL,
                version = version + 1, gmt_modified = NOW()
            WHERE id = #{id} AND status = 'WAITING_CONTEXT' AND version = #{version}
            """)
    int markContextReady(Long id, Integer version);

    @Update("""
            UPDATE agent_run
            SET status = 'WAITING', current_phase = 'PLAN', progress = 50,
                model_call_count = 0, reused_call_count = 0, quality_status = 'PENDING',
                error_msg = NULL, lease_owner = NULL, lease_expires_at = NULL,
                version = version + 1, gmt_modified = NOW()
            WHERE id = #{id} AND status IN ('FAILED', 'RETRYING') AND version = #{version}
            """)
    int resetForRetry(Long id, Integer version);
}
