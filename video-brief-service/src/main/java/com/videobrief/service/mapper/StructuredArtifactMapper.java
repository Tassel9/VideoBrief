package com.videobrief.service.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.videobrief.model.entity.StructuredArtifact;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Select;

@Mapper
public interface StructuredArtifactMapper extends BaseMapper<StructuredArtifact> {
    @Select("SELECT * FROM structured_artifact WHERE run_id = #{runId} ORDER BY id DESC LIMIT 1")
    StructuredArtifact selectLatestByRunId(Long runId);

    @Select("SELECT * FROM structured_artifact WHERE run_id = #{runId} AND artifact_type = #{artifactType} LIMIT 1")
    StructuredArtifact selectByRunAndType(Long runId, String artifactType);
}
