package com.videobrief.service.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.videobrief.model.entity.VideoSummary;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Select;

/**
 * 视频摘要 Mapper
 */
@Mapper
public interface VideoSummaryMapper extends BaseMapper<VideoSummary> {

    @Select("""
            SELECT id, file_id, summary, keywords, chapters, prompt_version, model_name, gmt_create, gmt_modified
            FROM video_summary
            WHERE file_id = #{fileId}
            ORDER BY gmt_create DESC
            LIMIT 1
            """)
    VideoSummary selectLatestByFileId(Long fileId);
}
