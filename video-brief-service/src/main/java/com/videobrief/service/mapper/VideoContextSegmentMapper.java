package com.videobrief.service.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.videobrief.model.entity.VideoContextSegment;
import org.apache.ibatis.annotations.Delete;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Select;

import java.util.List;

@Mapper
public interface VideoContextSegmentMapper extends BaseMapper<VideoContextSegment> {
    @Select("""
            SELECT id, file_id, segment_index, start_ms, end_ms, transcript, ocr_text,
                   evidence_ids, context_hash, gmt_create, gmt_modified
            FROM video_context_segment
            WHERE file_id = #{fileId} AND end_ms >= #{startMs} AND start_ms <= #{endMs}
            ORDER BY segment_index
            """)
    List<VideoContextSegment> selectRange(Long fileId, Long startMs, Long endMs);

    @Select("""
            SELECT id, file_id, segment_index, start_ms, end_ms, transcript, ocr_text,
                   evidence_ids, context_hash, gmt_create, gmt_modified
            FROM video_context_segment WHERE file_id = #{fileId} ORDER BY segment_index
            """)
    List<VideoContextSegment> selectByFileId(Long fileId);

    @Delete("DELETE FROM video_context_segment WHERE file_id = #{fileId}")
    int deleteByFileId(Long fileId);
}
