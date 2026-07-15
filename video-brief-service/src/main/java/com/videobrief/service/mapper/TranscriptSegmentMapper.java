package com.videobrief.service.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.videobrief.model.entity.TranscriptSegment;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Delete;
import org.apache.ibatis.annotations.Select;

import java.util.List;

/**
 * 字幕片段 Mapper
 */
@Mapper
public interface TranscriptSegmentMapper extends BaseMapper<TranscriptSegment> {

    @Delete("DELETE FROM transcript_segment WHERE file_id = #{fileId}")
    int deleteByFileId(Long fileId);

    @Select("""
            SELECT id, file_id, segment_index, start_time, end_time, content, gmt_create
            FROM transcript_segment
            WHERE file_id = #{fileId}
            ORDER BY segment_index ASC
            """)
    List<TranscriptSegment> selectByFileId(Long fileId);

    @Select("""
            <script>
            SELECT id, file_id, segment_index, start_time, end_time, content, gmt_create
            FROM transcript_segment
            WHERE file_id = #{fileId}
            AND content LIKE CONCAT('%', #{keywordEscaped}, '%') ESCAPE '\\'
            ORDER BY segment_index ASC
            LIMIT #{limit}
            </script>
            """)
    List<TranscriptSegment> searchByKeyword(Long fileId, String keywordEscaped, int limit);
}
