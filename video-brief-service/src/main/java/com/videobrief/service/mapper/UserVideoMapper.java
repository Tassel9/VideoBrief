package com.videobrief.service.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.baomidou.mybatisplus.core.metadata.IPage;
import com.baomidou.mybatisplus.extension.plugins.pagination.Page;
import com.videobrief.model.entity.UserVideo;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Select;

/**
 * 用户视频 Mapper
 */
@Mapper
public interface UserVideoMapper extends BaseMapper<UserVideo> {

    @Select("""
            SELECT id, user_id, file_id, video_title, gmt_create, gmt_modified
            FROM user_video
            WHERE id = #{id} AND user_id = #{userId}
            """)
    UserVideo selectOwnedById(Long id, Long userId);

    @Select("SELECT user_id FROM user_video WHERE id = #{id}")
    Long selectOwnerId(Long id);

    @Select("""
            SELECT id, user_id, file_id, video_title, gmt_create, gmt_modified
            FROM user_video
            WHERE user_id = #{userId}
            AND file_id = #{fileId}
            """)
    UserVideo selectByUserIdAndFileId(Long userId, Long fileId);

    @Select("""
            <script>
            SELECT uv.id, uv.user_id, uv.file_id, uv.video_title, uv.gmt_create, uv.gmt_modified
            FROM user_video uv
            JOIN file_object fo ON uv.file_id = fo.id
            WHERE uv.user_id = #{userId}
            <if test="keyword != null and keyword != ''">
                AND (fo.file_name LIKE CONCAT('%', #{keyword}, '%')
                     OR uv.video_title LIKE CONCAT('%', #{keyword}, '%'))
            </if>
            ORDER BY uv.gmt_create DESC
            </script>
            """)
    IPage<UserVideo> selectPageByUserId(Page<UserVideo> page, Long userId, String keyword);
}
