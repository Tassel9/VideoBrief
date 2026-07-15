package com.videobrief.service.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.videobrief.model.entity.AgentRun;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Select;
import org.apache.ibatis.annotations.Update;

import java.time.LocalDateTime;
import java.util.List;

@Mapper
public interface AgentRunMapper extends BaseMapper<AgentRun> {
    @Select("""
            SELECT * FROM agent_run WHERE request_key = #{requestKey}
            ORDER BY id DESC LIMIT 1
            """)
    AgentRun selectByRequestKey(String requestKey);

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
            SET status = #{status}, current_phase = #{phase}, progress = #{progress},
                quality_status = #{qualityStatus}, error_msg = #{errorMsg}, gmt_modified = NOW()
            WHERE id = #{id}
            """)
    int updatePhase(Long id, String status, String phase, Integer progress,
                    String qualityStatus, String errorMsg);

    @Update("""
            UPDATE agent_run
            SET status = #{status}, current_phase = #{phase}, progress = #{progress},
                replan_count = #{replanCount}, model_call_count = #{modelCallCount},
                reused_call_count = #{reusedCallCount}, quality_status = #{qualityStatus},
                context_version = #{contextVersion}, error_msg = #{errorMsg},
                lease_owner = NULL, lease_expires_at = NULL, gmt_modified = NOW()
            WHERE id = #{id}
            """)
    int finish(Long id, String status, String phase, Integer progress, Integer replanCount,
               Integer modelCallCount, Integer reusedCallCount, String qualityStatus,
               String contextVersion, String errorMsg);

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
