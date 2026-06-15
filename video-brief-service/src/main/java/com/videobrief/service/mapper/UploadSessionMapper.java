package com.videobrief.service.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.videobrief.model.entity.UploadSession;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Select;
import org.apache.ibatis.annotations.Update;

import java.util.List;

/**
 * 上传会话 Mapper
 */
@Mapper
public interface UploadSessionMapper extends BaseMapper<UploadSession> {

    @Select("""
            SELECT id, upload_id, user_id, file_md5, file_name, file_size, chunk_size, total_chunks,
                   status, error_msg, gmt_create, gmt_modified
            FROM upload_session
            WHERE upload_id = #{uploadId}
            """)
    UploadSession selectByUploadId(String uploadId);

    @Update("""
            UPDATE upload_session
            SET status = #{status}, error_msg = #{errorMsg}, gmt_modified = NOW()
            WHERE upload_id = #{uploadId}
            """)
    int updateStatus(String uploadId, String status, String errorMsg);

    @Select("""
            SELECT id, upload_id, user_id, file_md5, file_name, file_size, chunk_size, total_chunks,
                   status, error_msg, gmt_create, gmt_modified
            FROM upload_session
            WHERE status IN ('UPLOADING', 'FAILED')
            AND gmt_modified < DATE_SUB(NOW(), INTERVAL 24 HOUR)
            ORDER BY gmt_modified ASC
            LIMIT #{limit}
            """)
    List<UploadSession> selectExpiredSessions(int limit);
}
