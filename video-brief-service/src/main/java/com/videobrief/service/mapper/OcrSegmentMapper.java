package com.videobrief.service.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.videobrief.model.entity.OcrSegment;
import org.apache.ibatis.annotations.Delete;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Select;

import java.util.List;

@Mapper
public interface OcrSegmentMapper extends BaseMapper<OcrSegment> {
    @Select("""
            SELECT id, file_id, frame_index, timestamp_ms, frame_object_key, content, confidence, gmt_create
            FROM ocr_segment WHERE file_id = #{fileId} ORDER BY timestamp_ms, frame_index
            """)
    List<OcrSegment> selectByFileId(Long fileId);

    @Delete("DELETE FROM ocr_segment WHERE file_id = #{fileId}")
    int deleteByFileId(Long fileId);
}
