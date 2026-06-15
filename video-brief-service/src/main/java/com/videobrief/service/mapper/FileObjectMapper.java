package com.videobrief.service.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.videobrief.model.entity.FileObject;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Select;

/**
 * 文件对象 Mapper
 */
@Mapper
public interface FileObjectMapper extends BaseMapper<FileObject> {

    @Select("""
            SELECT id, file_md5, file_name, file_size, content_type, object_key, bucket, gmt_create, gmt_modified
            FROM file_object
            WHERE file_md5 = #{fileMd5}
            """)
    FileObject selectByMd5(String fileMd5);
}
