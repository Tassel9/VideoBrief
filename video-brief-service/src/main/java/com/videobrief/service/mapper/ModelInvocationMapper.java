package com.videobrief.service.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.videobrief.model.entity.ModelInvocation;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Select;

@Mapper
public interface ModelInvocationMapper extends BaseMapper<ModelInvocation> {
    @Select("""
            SELECT * FROM model_invocation
            WHERE idempotency_key = #{idempotencyKey} AND status = 'SUCCESS'
            ORDER BY id DESC LIMIT 1
            """)
    ModelInvocation selectSuccessful(String idempotencyKey);

    @Select("SELECT COUNT(*) FROM model_invocation WHERE run_id = #{runId} AND status = 'SUCCESS' AND checkpoint_reused = FALSE")
    int countCalls(Long runId);

    @Select("SELECT COUNT(*) FROM model_invocation WHERE run_id = #{runId} AND checkpoint_reused = TRUE")
    int countReused(Long runId);
}
