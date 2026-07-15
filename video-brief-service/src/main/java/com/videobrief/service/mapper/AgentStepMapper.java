package com.videobrief.service.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.videobrief.model.entity.AgentStep;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Select;

import java.util.List;

@Mapper
public interface AgentStepMapper extends BaseMapper<AgentStep> {
    @Select("SELECT * FROM agent_step WHERE run_id = #{runId} ORDER BY id")
    List<AgentStep> selectByRunId(Long runId);

    @Select("""
            SELECT * FROM agent_step
            WHERE run_id = #{runId} AND step_key = #{stepKey} AND status = 'SUCCESS'
              AND input_hash = #{inputHash}
            ORDER BY attempt_no DESC LIMIT 1
            """)
    AgentStep selectSuccessful(Long runId, String stepKey, String inputHash);
}
