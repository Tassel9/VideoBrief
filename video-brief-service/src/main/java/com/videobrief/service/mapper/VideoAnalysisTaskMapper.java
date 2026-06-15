package com.videobrief.service.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.videobrief.model.entity.VideoAnalysisTask;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Select;
import org.apache.ibatis.annotations.Update;

/**
 * 视频解析任务 Mapper
 */
@Mapper
public interface VideoAnalysisTaskMapper extends BaseMapper<VideoAnalysisTask> {

    @Select("""
            SELECT id, file_id, user_video_id, status, current_step, progress, retry_count, error_msg, gmt_create, gmt_modified
            FROM video_analysis_task
            WHERE file_id = #{fileId}
            """)
    VideoAnalysisTask selectByFileId(Long fileId);

    @Update("""
            UPDATE video_analysis_task
            SET status = 'PROCESSING', current_step = 'EXTRACT_AUDIO', gmt_modified = NOW()
            WHERE id = #{id} AND status = 'WAITING'
            """)
    int markProcessingIfWaiting(Long id);

    @Update("""
            UPDATE video_analysis_task
            SET status = #{status}, error_msg = #{errorMsg}, gmt_modified = NOW()
            WHERE id = #{id}
            """)
    int updateStatus(Long id, String status, String errorMsg);
}
