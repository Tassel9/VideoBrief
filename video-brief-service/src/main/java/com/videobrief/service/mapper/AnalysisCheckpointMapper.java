package com.videobrief.service.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.videobrief.model.entity.AnalysisCheckpoint;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Select;

@Mapper
public interface AnalysisCheckpointMapper extends BaseMapper<AnalysisCheckpoint> {
    @Select("""
            SELECT * FROM analysis_checkpoint
            WHERE scope_type = #{scopeType} AND scope_id = #{scopeId}
              AND stage_key = #{stageKey} AND item_key = #{itemKey}
              AND input_hash = #{inputHash} AND status = 'SUCCESS'
            ORDER BY version DESC LIMIT 1
            """)
    AnalysisCheckpoint selectSuccessful(String scopeType, Long scopeId, String stageKey,
                                        String itemKey, String inputHash);
}
